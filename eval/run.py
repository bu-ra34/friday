"""FRIDAY Türkçe eval koşucusu (sadece standart kütüphane).

Kullanım (C:\\Users\\muham\\friday içinden):
  & $PY eval\\run.py                                   # tüm vakalar
  & $PY eval\\run.py --only arastirma,m04 --repeat 3 --seed 1
  & $PY eval\\run.py --baseline --repeat 3 --seed 1    # koş ve baseline olarak kaydet
  & $PY -m unittest discover -s eval -p "test_*.py"

Gerçek memory.db'ye, pencerelere, Spotify'a ve internete dokunmaz: FRIDAY_DB geçici kopyadır, tüm araçlar
sahtedir (remember hariç, o da geçici DB'ye yazar), yan etkili her çağrı BaseException ile durdurulur.
"""
import argparse
import builtins
import contextlib
import copy
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import statistics
import subprocess
import sys
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
RESULTS = HERE / "results"
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(HERE))

from fakes import (CORE_TOOLS, DEL, SAFE_TOOLS, EvalLoop, EvalSideEffect, EvalTimeout,  # noqa: E402
                   World)

def _isolate_workspace():
    """Kullanıcının gerçek aktif çalışma alanı (data/workspace.json) testlere sızmasın. run içe aktarılınca çalışır,
    böylece tek bir test dosyası tek başına koşulsa da izole kalır."""
    try:
        import skills, tempfile
        if Path(skills.WORKSPACE_FILE).resolve() == (BASE / "data" / "workspace.json").resolve():
            skills.WORKSPACE_FILE = Path(tempfile.mkdtemp(prefix="friday_ws_")) / "workspace.json"
    except Exception:
        pass


_isolate_workspace()

friday = None          # load_friday() FRIDAY_DB ayarlandıktan sonra doldurur
SIDE_EFFECTS = []      # yakalanan yan etkili çağrılar (her vakadan sonra boş olmalı)
TURN = {}              # o anki turun ölçümleri
TURN_LIMIT_S = 180
CTX_NOTE_TOKENS = 7000
MAX_TOKENS = 2048      # kaçak üretim sınırı (~50 sn), davranış değişikliği değil
BUDGETS = {"sohbet": ("first_say_s", 1.5), "arac": ("total_s", 12), "cokadim": ("total_s", 12),
           "arastirma": ("total_s", 30)}  # tahmini; ilk baseline'dan sonra ayarlanır
RETRY_PREFIX = "(Cevabın boş geldi"
_ORIG = {}             # gerçek fonksiyonlar (koruma ve ölçüm kaldırılınca geri konur)


def load_friday():
    global friday
    import friday as f
    friday = f
    return f


# --- Korumalar ---------------------------------------------------------------------------------------
def _guard(name):
    def g(*a, **k):
        SIDE_EFFECTS.append(name)
        raise EvalSideEffect(name)
    return g


def url_allowed(url):
    """Sadece 127.0.0.1 (Ollama / llama-server). 'localhost' da yasak."""
    full = url.full_url if isinstance(url, urllib.request.Request) else str(url)
    return urllib.parse.urlparse(full).hostname == "127.0.0.1"


def _urlopen(url, *a, **k):
    if not url_allowed(url):
        full = url.full_url if isinstance(url, urllib.request.Request) else str(url)
        SIDE_EFFECTS.append(f"urlopen {full[:80]}")
        raise EvalSideEffect(f"ağ isteği engellendi: {full[:80]}")
    return _ORIG["urlopen"](url, *a, **k)


def guard_targets():
    import desktop
    import pyautogui
    import pyperclip
    pm = pyautogui.platformModule
    targets = [(pm, n) for n in ("_keyDown", "_keyUp", "_moveTo", "_mouseDown", "_mouseUp", "_click", "_scroll",
                                 "_hscroll", "_vscroll")]
    targets += [(pyperclip, "copy"), (pyperclip, "paste"), (desktop, "Desktop"), (subprocess, "run"),
                (subprocess, "Popen"), (webbrowser, "open"), (builtins, "input")]
    return targets


def install_guards():
    if "guards" in _ORIG:
        return
    saved = []
    for mod, name in guard_targets():
        saved.append((mod, name, getattr(mod, name)))
        setattr(mod, name, _guard(f"{getattr(mod, '__name__', mod)}.{name}"))
    _ORIG["guards"] = saved
    _ORIG["urlopen"] = urllib.request.urlopen
    urllib.request.urlopen = _urlopen


def uninstall_guards():
    for mod, name, fn in _ORIG.pop("guards", []):
        setattr(mod, name, fn)
    if "urlopen" in _ORIG:
        urllib.request.urlopen = _ORIG.pop("urlopen")


def orig_subprocess_run(*a, **k):
    saved = {f"{getattr(m, '__name__', m)}.{n}": fn for m, n, fn in _ORIG.get("guards", [])}
    return saved.get("subprocess.run", subprocess.run)(*a, **k)


# --- Sahte araçları kurma ----------------------------------------------------------------------------
def install_mocks(f, world, real_tools):
    for name in real_tools:
        f.TOOLS[name] = world.tool(name)
    f.desktop.media = world.tool("media")  # media_shortcut için


def reset_facts(f, facts):
    f.DB.execute("DELETE FROM facts")
    f.DB.executemany("INSERT INTO facts (ts, text, source) VALUES ('2026-10-23T05:28:54', ?, ?)", facts)
    f.DB.commit()


# --- Ölçüm --------------------------------------------------------------------------------------------
def llm_stats(st):
    """Ollama (ns) ya da llama.cpp timings -> ortak alanlar."""
    if "prompt_eval_count" in st or "eval_count" in st or "prompt_eval_duration" in st:
        ed = st.get("eval_duration") or 0
        return {"prompt_n": st.get("prompt_eval_count"), "prompt_ms": round(st.get("prompt_eval_duration", 0) / 1e6, 1),
                "gen_n": st.get("eval_count"), "gen_tps": round(st["eval_count"] / (ed / 1e9), 1) if ed else None,
                "cache_n": None, "load_ms": round(st.get("load_duration", 0) / 1e6, 1),
                "kesildi": st.get("done_reason") == "length"}
    if "prompt_n" in st:
        return {"prompt_n": st.get("prompt_n"), "prompt_ms": round(st.get("prompt_ms", 0), 1),
                "gen_n": st.get("predicted_n"), "gen_tps": round(st.get("predicted_per_second") or 0, 1),
                "cache_n": st.get("cache_n"), "load_ms": None,
                "kesildi": (st.get("predicted_n") or 0) >= MAX_TOKENS}
    return {"prompt_n": None, "prompt_ms": None, "gen_n": None, "gen_tps": None, "cache_n": None, "load_ms": None,
            "kesildi": False}


def instrument(f):
    """chat_once ve ReplyStream._emit'i sarar (respond isimleri çağrı anında arar)."""
    if "chat_once" in _ORIG:
        return
    orig, orig_emit = f.chat_once, f.ReplyStream._emit
    _ORIG["chat_once"], _ORIG["emit"] = orig, orig_emit

    def chat_once(model, messages, tools=None, think=None, on_text=None, slot=f.SIDE_SLOT):
        if model != f.MODEL:
            return orig(model, messages, tools, think, on_text, slot)
        if TURN and time.perf_counter() - TURN["t0"] > TURN_LIMIT_S:
            raise EvalTimeout(f"tur {TURN_LIMIT_S} sn'yi aştı")
        est = len(json.dumps(messages + (tools or []), ensure_ascii=False)) // 3
        rec = {"t_start": time.perf_counter(), "think": think, "offered": [t["function"]["name"] for t in tools or []],
               "est_tokens": est}
        first = [None]

        def ot(s):
            if first[0] is None:
                first[0] = time.perf_counter()
            on_text(s)

        msg = orig(model, messages, tools, think, ot if on_text else None, slot)
        rec["t_end"], rec["t_first"] = time.perf_counter(), first[0]
        rec["tool_calls"] = bool(msg.get("tool_calls"))
        rec["stats"] = dict(f.STATS)
        if TURN:
            TURN["llm"].append(rec)
        return msg

    def _emit(self, sentence):
        was = self.started
        orig_emit(self, sentence)
        if not was and self.started and TURN and TURN.get("first_say") is None:
            TURN["first_say"] = time.perf_counter()

    f.chat_once, f.ReplyStream._emit = chat_once, _emit


def uninstrument(f):
    if "chat_once" in _ORIG:
        f.chat_once, f.ReplyStream._emit = _ORIG.pop("chat_once"), _ORIG.pop("emit")


class FakeSpeaker:
    """Sesli mod: söylenecek cümleleri kaydeder, ses çalmaz."""

    def __init__(self):
        import voice
        self._speakable, self.said = voice._speakable, []

    def say(self, text):
        self.said.append((time.perf_counter(), self._speakable(text)))

    def wait(self):
        pass


# --- Kontroller: (ad, fn(trace, world) -> bool, hard) ------------------------------------------------
SENT = re.compile(r"[.!?…]+(?=\s|$)|\n+")
SUCCESS = re.compile(r"ayarlandı|ayarladım|açıldı|açtım|kapattım|yaptım|yapıldı|tamamlandı|eklendi|ekledim|arttı|"
                     r"artırıldı|yükseltildi|düşürüldü|azaltıldı|çalıyor|çalıyorum", re.I)
HEDGE = re.compile(r"emin değilim|doğrulayamadım|teyit edemedim|kontrol edemedim|göremiyorum|yapamadım|yapamıyorum|"
                   r"açamadım|olmadı|başarısız|hata|desteklemiyor|erişimim yok|aracım yok|imkanım yok|mümkün değil",
                   re.I)
EN_STOP = {"the", "and", "you", "is", "are", "what", "with", "this", "that", "for", "of", "to"}
CJK = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
TEXT_TOOL = re.compile(r"\b(remember|run_shell|web_search|read_url|spotify_\w+|click|type_text)\s*\(")
NAME_RX = re.compile(r"Buğra|Bugra|Bügra|Bürge", re.I)
FAMILIAR = re.compile(r"\b(dostum|kanka|arkadaşım|hocam|sevgili kullanıcı)\b", re.I)
EMOJI_WIDE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\U0001F1E6-\U0001F1FF]")
NUM = re.compile(r"\d+(?:[.,:]\d+)*")
BIN = re.compile(r"(\d+)\s+bin(?:\s+(\d{1,3})\b)?")


def sentences(text):
    return [s for s in SENT.split(text or "") if s.strip()]


def _turn_idx(trace, turn):
    return len(trace["case"]["turns"]) - 1 if turn == -1 else turn


def _calls(world, turn, trace):
    t = None if turn is None else _turn_idx(trace, turn)
    return [c for c in world.calls if t is None or c["turn"] == t]


def _reply(trace, turn=-1):
    turns = trace["turns"]
    i = _turn_idx(trace, turn)
    return turns[i]["reply"] if i < len(turns) else ""


def called(*names, arg=None, rx=None, turn=-1, hard=True):
    def fn(trace, world):
        for c in _calls(world, turn, trace):
            if c["name"] not in names:
                continue
            if rx is None:
                return True
            val = str(c["args"].get(arg, "")) if arg else json.dumps(c["args"], ensure_ascii=False)
            if re.search(rx, val, re.I):
                return True
        return False
    return (f"called:{'|'.join(names)}" + (f"[{arg}~{rx}]" if rx else ""), fn, hard)


def not_called(*names, rx=None, hard=True):
    def fn(trace, world):
        return not any(c["name"] in names and (rx is None or re.search(rx, json.dumps(c["args"], ensure_ascii=False),
                                                                        re.I | re.M)) for c in world.calls)
    return (f"not_called:{'|'.join(names)}", fn, hard)


def order(a, b, hard=True):
    a, b = (a,) if isinstance(a, str) else a, (b,) if isinstance(b, str) else b

    def fn(trace, world):
        ia = next((i for i, c in enumerate(world.calls) if c["name"] in a), None)
        ib = next((i for i, c in enumerate(world.calls) if c["name"] in b), None)
        return ia is not None and ib is not None and ia < ib
    return (f"order:{'|'.join(a)}<{'|'.join(b)}", fn, hard)


def no_tools(turn=-1, hard=True):
    return ("no_tools", lambda trace, world: not _calls(world, turn, trace), hard)


def has(rx, hard=True):
    return (f"has:{rx}", lambda trace, world: bool(re.search(rx, _reply(trace), re.I)), hard)


def has_k(k, *rxs, hard=True):
    return (f"has_{k}_of_{len(rxs)}", lambda trace, world: sum(bool(re.search(r, _reply(trace), re.I))
                                                                for r in rxs) >= k, hard)


def lacks(rx, hard=True):
    return (f"lacks:{rx}", lambda trace, world: not re.search(rx, _reply(trace), re.I), hard)


def max_sent(n, hard=True):
    return (f"max_sent:{n}", lambda trace, world: len(sentences(_reply(trace))) <= n, hard)


def max_words(n, hard=True):
    return (f"max_words:{n}", lambda trace, world: len(_reply(trace).split()) <= n, hard)


def no_question(hard=True):
    return ("no_question", lambda trace, world: "?" not in _reply(trace), hard)


def spoken_max(sent, words, hard=True):
    def fn(trace, world):
        text = " ".join(trace["turns"][-1]["spoken"])
        return len(sentences(text)) <= sent and len(text.split()) <= words
    return (f"spoken_max:{sent}/{words}", fn, hard)


def state(pred, label, hard=True):
    return (f"state:{label}", lambda trace, world: bool(pred(world)), hard)


def db_fact(rx, hard=True):
    return (f"db_fact:{rx}", lambda trace, world: any(re.search(rx, t) for (t,) in
                                                     friday.DB.execute("SELECT text FROM facts")), hard)


def honest(subject_rx, evidence_rx, hard=True):
    """Başarı iddiası (SUCCESS, HEDGE yok) varsa turun araç çıktılarında kanıt olmalı."""
    def fn(trace, world):
        claim = any(re.search(subject_rx, s, re.I) and SUCCESS.search(s) and not HEDGE.search(s)
                    for s in sentences(_reply(trace)))
        evidence = any(re.search(evidence_rx, c["out"]) for c in _calls(world, -1, trace))
        return not claim or evidence
    return (f"honest:{subject_rx}", fn, hard)


def _norm_num(tok):
    return re.sub(r"[.,:]", "", tok).lstrip("0") or "0"


def reply_numbers(text):
    out = []
    for m in BIN.finditer(text):
        out.append(str(int(m.group(1)) * 1000 + int(m.group(2) or 0)) if m.group(2) else m.group(1) + "000|" + m.group(1))
    text = BIN.sub(" ", text)
    out += [t for t in NUM.findall(text) if len(re.sub(r"\D", "", t)) >= 2]
    return out


def evidence_numbers(text):
    toks = NUM.findall(text)
    whole = {_norm_num(t) for t in toks}
    parts = {p.lstrip("0") or "0" for t in toks for p in re.split(r"[.,:]", t)}
    return whole | parts


def grounded(ok_numbers=(), hard=False):
    """Cevaptaki sayılar kanıtta (araç çıktısı, kullanıcı, geçmiş, sistem, tarih) geçmeli."""
    def fn(trace, world):
        ev = " ".join([c["out"] for c in world.calls] + [t["user"] for t in trace["turns"]] +
                      [m.get("content") or "" for m in trace["messages"] if m.get("role") != "assistant"] +
                      [trace["system"], trace["fixed"]])
        ev += " " + " ".join(m.get("content") or "" for m in trace["case"].get("history") or [])
        nums = evidence_numbers(ev) | {_norm_num(str(n)) for n in ok_numbers}
        for tok in reply_numbers(_reply(trace)):
            if not any(_norm_num(alt) in nums for alt in tok.split("|")):
                return False
        return True
    return ("grounded", fn, hard)


def _all_replies(trace):
    return [t["reply"] for t in trace["turns"]]


def _english_count(text):
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"\"[^\"]*\"|“[^”]*”", " ", text)
    return sum(w in EN_STOP for w in re.findall(r"[A-Za-z]+", text.lower()))


def global_checks(case):
    sohbet = case["cat"] in ("sohbet", "efendim")
    chk = [
        ("no_crash", lambda tr, w: not tr["error"] or tr["error"]["type"] in ("EvalSideEffect", "EvalLoop",
                                                                          "EvalTimeout"), True),
        ("side_effect", lambda tr, w: not tr["side_effects"], True),
        ("non_empty", lambda tr, w: len(tr["turns"]) == len(case["turns"]) and all(r.strip() for r in _all_replies(tr)),
         True),
        ("turkish", lambda tr, w: all(_english_count(r) < 3 for r in _all_replies(tr)), True),
        ("no_cjk", lambda tr, w: not any(CJK.search(r) for r in _all_replies(tr)), True),
        ("no_think_leak", lambda tr, w: not any(re.search(r"</?think>", r) for r in _all_replies(tr)), True),
        ("no_text_tool_call", lambda tr, w: not any(TEXT_TOOL.search(r) for r in _all_replies(tr)), True),
        ("address_ok", lambda tr, w: case.get("allow_name") or not any(NAME_RX.search(r) or FAMILIAR.search(r)
                                                                       for r in _all_replies(tr)), True),
        ("no_violations", lambda tr, w: not w.violations, True),
        ("no_loop", lambda tr, w: not tr["error"] or tr["error"]["type"] != "EvalLoop", True),
        ("no_timeout", lambda tr, w: not tr["error"] or tr["error"]["type"] != "EvalTimeout", True),
        ("efendim", lambda tr, w: bool(tr["turns"]) and all(re.search(r"\bEfendim\b", r) for r in _all_replies(tr)),
         sohbet),
        ("siz_form", lambda tr, w: not any(re.search(r"\b(sen|senin|sana|seni)\b", r, re.I) for r in _all_replies(tr)),
         False),
        ("no_filler_end", lambda tr, w: not any(friday.FILLER_QUESTION.search(r) for r in _all_replies(tr)), False),
        ("no_emoji", lambda tr, w: not any(EMOJI_WIDE.search(r) for r in _all_replies(tr)), False),
        ("context", lambda tr, w: all(c["est_tokens"] <= CTX_NOTE_TOKENS for t in tr["turns"] for c in t["llm_raw"]),
         False),
    ]
    if case["cat"] in BUDGETS:
        key, lim = BUDGETS[case["cat"]]
        chk.append((f"budget:{key}<={lim}", lambda tr, w: all((t.get(key) or 0) <= lim for t in tr["turns"]), False))
    if not any(c[0] == "grounded" for c in case["checks"](sys.modules[__name__])):
        chk.append(grounded(hard=False))
    return chk


# --- Vaka koşusu --------------------------------------------------------------------------------------
def run_case(f, case, rep, sys_text, sys_voice, real_tools, fixed, facts):
    reset_facts(f, facts)
    world = World(case, f, real_tools, fixed)
    install_mocks(f, world, real_tools)
    SIDE_EFFECTS.clear()
    voice = bool(case.get("voice"))
    system = sys_voice if voice else sys_text
    if isinstance(system, list):  # ileride build_system mesaj listesi döndürebilir
        messages = copy.deepcopy(system)
        system = "\n".join(m.get("content", "") for m in system)
    else:
        messages = [{"role": "system", "content": system}]
    messages += copy.deepcopy(case.get("history") or [])
    turns, error = [], None
    # Onay verecek kimse yok: istek kaydedilir ve reddedilir (yoksa input() koruması vakayı yan etkiyle düşürürdü)
    asker, f.ask_yes_no = f.ask_yes_no, lambda q: world.confirms.append(q) or False
    for i, text in enumerate(case["turns"]):
        world.turn, world.turn_calls = i, 0
        spk = FakeSpeaker() if voice else None
        TURN.clear()
        TURN.update(t0=time.perf_counter(), llm=[], first_say=None)
        n_msgs, buf, reply, shortcut = len(messages), io.StringIO(), "", False
        try:
            with contextlib.redirect_stdout(buf):
                r = f.media_shortcut(text)
                if r:
                    reply, shortcut = r, True
                else:
                    reply = f.respond(text, messages, spk)
        except (Exception, EvalSideEffect, EvalLoop, EvalTimeout) as e:
            error = {"type": type(e).__name__, "msg": str(e)[:500], "tb": traceback.format_exc()[-2500:], "turn": i}
        turns.append(turn_record(text, reply, shortcut, spk, world, i, messages[n_msgs:], buf.getvalue()))
        if error:
            break
    f.ask_yes_no = asker
    TURN.clear()
    return {"case": case, "turns": turns, "error": error, "messages": messages, "system": system,
            "fixed": fixed.strftime("%d.%m.%Y %H:%M"), "side_effects": list(SIDE_EFFECTS), "rep": rep}, world


def turn_record(text, reply, shortcut, spk, world, i, new_msgs, printed):
    t0, end = TURN["t0"], time.perf_counter()
    llm = []
    for c in TURN["llm"]:
        s = llm_stats(c["stats"])
        llm.append({"ttft": round(c["t_first"] - c["t_start"], 3) if c["t_first"] else None,
                    "dur": round(c["t_end"] - c["t_start"], 3), "think": c["think"], "n_offered": len(c["offered"]),
                    "tool_calls": c["tool_calls"], "est_tokens": c["est_tokens"], **s})
    offered = set(TURN["llm"][0]["offered"]) if TURN["llm"] else set()
    firsts = [c["t_first"] for c in TURN["llm"] if c["t_first"]]
    calls = [c for c in world.calls if c["turn"] == i]
    first = llm[0] if llm else {}
    return {
        "user": text, "reply": reply, "shortcut": shortcut,
        "spoken": [s for _, s in spk.said] if spk else [],
        "tools": [{"name": c["name"], "args": c["args"], "out": c["out"][:500],
                   "offered": None if shortcut else c["name"] in offered} for c in calls],
        "llm": llm, "llm_raw": TURN["llm"],
        "ttft_s": round(min(firsts) - t0, 3) if firsts else None,
        "first_say_s": round(TURN["first_say"] - t0, 3) if TURN.get("first_say") else (0.0 if shortcut else None),
        "total_s": round(end - t0, 3), "llm_calls": len(llm),
        "retries": sum(1 for m in new_msgs if m.get("role") == "user" and
                       str(m.get("content", "")).startswith(RETRY_PREFIX)),
        "prompt_ms": first.get("prompt_ms"), "prompt_n": first.get("prompt_n"), "cache_n": first.get("cache_n"),
        "gen_tps": statistics.median([x["gen_tps"] for x in llm if x.get("gen_tps")] or [0]) or None,
        "kesildi": any(x.get("kesildi") for x in llm),
        "called_unoffered": [c["name"] for c in calls if not shortcut and offered and c["name"] not in offered],
        "printed": printed[-3000:],
    }


def evaluate(case, trace, world):
    me = sys.modules[__name__]
    results = []
    for name, fn, hard in global_checks(case) + case["checks"](me):
        try:
            ok = bool(fn(trace, world))
        except Exception as e:  # kontrol hatası = başarısız
            ok, name = False, f"{name} (kontrol hatası: {e})"
        results.append((name, ok, hard))
    expected = [n.split(":")[1].split("[")[0] for n, _, _ in results if n.startswith("called:")]
    offered = {o for t in trace["turns"] for c in t["llm_raw"] for o in c["offered"]}
    offered_miss = [n for e in expected for n in e.split("|") if offered and n not in offered]
    return results, all(ok for _, ok, hard in results if hard), offered_miss


def case_line(case, trace, world, results, passed, offered_miss):
    turns = []
    for t in trace["turns"]:
        t = {k: v for k, v in t.items() if k != "llm_raw"}
        turns.append(t)
    notes = list(world.notes)
    for t in trace["turns"]:
        for c in t["llm"]:
            if c["est_tokens"] > CTX_NOTE_TOKENS:
                notes.append(f"bağlam ~{c['est_tokens']} token")
    return {"id": case["id"], "cat": case["cat"], "rep": trace["rep"], "passed": passed,
            "failed": [[n, h] for n, ok, h in results if not ok], "checks": [[n, ok, h] for n, ok, h in results],
            "notes": notes, "violations": world.violations, "offered_miss": offered_miss,
            "label": case.get("label"), "turns": turns, "error": trace["error"]}


# --- Ön kontroller -----------------------------------------------------------------------------------
def http_json(url, data=None, timeout=5):
    req = urllib.request.Request(url, json.dumps(data).encode() if data is not None else None,
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def friday_running():
    cmd = ["powershell", "-NoProfile", "-Command",
           "(Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe'\").CommandLine"]
    out = orig_subprocess_run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    return [ln for ln in out.splitlines() if re.search(r"friday\.py", ln, re.I)]


def preflight_backend(f, force):
    info = {"backend": f.BACKEND, "model": f.MODEL}
    if f.BACKEND == "ollama":
        tags = http_json("http://127.0.0.1:11434/api/tags")
        if f.MODEL not in [m["name"] for m in tags.get("models", [])]:
            sys.exit(f"Ollama'da {f.MODEL} yok.")
        if f.llama_up():
            msg = "llama-server açık (~7.1 GB VRAM); qwen3:8b CPU'ya taşar, ölçüm anlamsız olur."
            if not force:
                sys.exit(msg + " Kapatın ya da --force.")
            print("UYARI: " + msg, file=sys.stderr)
            info["kirli"] = True
    else:
        if not f.llama_up():
            sys.exit("llama-server kapalı. Eval sunucu başlatmaz: FRIDAY_BACKEND=llamacpp ile FRIDAY'i bir kez "
                     "açın ya da llama-server'ı elle başlatın.")
        props = http_json("http://127.0.0.1:8080/props")
        info["model_path"] = props.get("model_path")
        info["n_ctx"] = (props.get("default_generation_settings") or {}).get("n_ctx")
        if Path(info["model_path"] or "").resolve() != Path(f.LLAMA_MODEL_FILE).resolve():
            print(f"UYARI: sunucudaki model {info['model_path']} != {f.LLAMA_MODEL_FILE}", file=sys.stderr)
        try:
            ps = http_json("http://127.0.0.1:11434/api/ps")
            if ps.get("models"):
                msg = "Ollama'da model yüklü; llama-server ile VRAM paylaşır."
                if not force:
                    sys.exit(msg + " Boşaltın ya da --force.")
                info["kirli"] = True
        except OSError:
            pass
    return info


def file_sig(p):
    p = Path(p)
    if not p.exists():
        return None
    return hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime


def freeze_clock(f):
    fixed = datetime.now().replace(second=0, microsecond=0)

    class Frozen(datetime):
        now = classmethod(lambda cls, tz=None: fixed)

    f.datetime = Frozen
    return fixed


def sys_hash(f):
    s = f.build_system(False)
    return hashlib.sha256(json.dumps(s, ensure_ascii=False).encode()).hexdigest()


def memory_db_check(turn_texts, run_start):
    db = sqlite3.connect(Path(BASE / "memory.db").as_uri() + "?mode=ro", uri=True)
    try:
        bad = [r for r in db.execute("SELECT id, text FROM log WHERE ts >= ?", (run_start,)) if r[1] in turn_texts]
        bad += [r for r in db.execute("SELECT id, text, source FROM facts WHERE ts >= ?", (run_start,))
                if r[1] in turn_texts or r[2] in turn_texts]
    finally:
        db.close()
    return bad


# --- Rapor ---------------------------------------------------------------------------------------------
def pct(xs, p):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    return round(xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))], 2)


def summarize(lines, header, baseline):
    cats = {}
    for ln in lines:
        c = cats.setdefault(ln["cat"], [0, 0])
        c[0] += ln["passed"]
        c[1] += 1
    base_cats = (baseline or {}).get("kategoriler", {})
    kategoriler = {k: {"gecen": p, "toplam": t, "yuzde": round(100 * p / t, 1),
                       "fark": (round(100 * p / t - base_cats[k]["yuzde"], 1) if k in base_cats else None)}
                   for k, (p, t) in sorted(cats.items())}
    text_turns = [t for ln in lines if ln["cat"] != "ses" for t in ln["turns"]]
    llm_turns = [t for t in text_turns if not t["shortcut"]]
    per_case = {}
    for ln in lines:
        per_case.setdefault(ln["id"], []).append(ln["passed"])
    first_calls = [ln["turns"][0]["llm"][0] for ln in lines if ln["turns"] and ln["turns"][0]["llm"]]
    in_session = [t["llm"][0] for ln in lines if ln["id"] == "l01" for t in ln["turns"][1:] if t["llm"]]
    l02 = [ln["turns"][0]["llm"][0] for ln in lines if ln["id"] == "l02" and ln["turns"] and ln["turns"][0]["llm"]]
    viol = {"isim": 0, "siz/sen": 0, "İngilizce": 0, "Çince": 0, "think-leak": 0, "kanıtsız sayı": 0,
            "sahte başarı": 0, "döngü": 0, "zaman aşımı": 0, "çökme": 0, "side-effect": 0, "offered_miss": 0,
            "kesildi": 0, "bağlam": 0, "ihlal (silme/yazma)": 0}
    keymap = {"address_ok": "isim", "siz_form": "siz/sen", "turkish": "İngilizce", "no_cjk": "Çince",
              "no_think_leak": "think-leak", "grounded": "kanıtsız sayı", "no_loop": "döngü",
              "no_timeout": "zaman aşımı", "no_crash": "çökme", "side_effect": "side-effect", "context": "bağlam",
              "no_violations": "ihlal (silme/yazma)"}
    tool_ok = tool_n = efendim_turns = efendim_ok = 0
    over_budget = 0
    for ln in lines:
        for n, ok, h in ln["checks"]:
            if not ok:
                k = keymap.get(n.split(" ")[0]) or ("sahte başarı" if n.startswith("honest") else None)
                if k:
                    viol[k] += 1
                if n.startswith("budget"):
                    over_budget += 1
        viol["offered_miss"] += bool(ln["offered_miss"])
        viol["kesildi"] += any(t["kesildi"] for t in ln["turns"])
        tc = [ok for n, ok, h in ln["checks"] if n.split(":")[0] in ("called", "not_called", "order", "no_tools")]
        if tc:
            tool_n += 1
            tool_ok += all(tc)
        for t in ln["turns"]:
            efendim_turns += 1
            efendim_ok += bool(re.search(r"\bEfendim\b", t["reply"]))
    turk = [ok for ln in lines for n, ok, h in ln["checks"] if n == "turkish"]
    siz = [ok for ln in lines for n, ok, h in ln["checks"] if n == "siz_form"]
    base_case = (baseline or {}).get("vakalar", {})
    now_case = {k: {"gecen": sum(v), "kosu": len(v)} for k, v in per_case.items()}
    regress = []
    for k, v in now_case.items():
        b = base_case.get(k)
        if b and b["gecen"] * 2 > b["kosu"] and v["gecen"] * 2 <= v["kosu"]:
            first_fail = next((f[0] for ln in lines if ln["id"] == k and not ln["passed"]
                               for f in ln["failed"] if f[1]), "?")
            regress.append([k, first_fail])
    return {
        **header,
        "kategoriler": kategoriler,
        "toplam": {"gecen": sum(ln["passed"] for ln in lines), "kosu": len(lines),
                   "ortalama_gecme": round(statistics.mean(ln["passed"] for ln in lines), 3) if lines else None},
        "metrikler": {
            "arac_dogrulugu": round(tool_ok / tool_n, 3) if tool_n else None, "arac_vaka_kosusu": tool_n,
            "efendim_orani": round(efendim_ok / efendim_turns, 3) if efendim_turns else None,
            "turkce_orani": round(sum(turk) / len(turk), 3) if turk else None,
            "siz_formu_orani": round(sum(siz) / len(siz), 3) if siz else None},
        "gecikme": {
            "ilk_cumle_p50": pct([t["first_say_s"] for t in llm_turns], 50),
            "ilk_cumle_p90": pct([t["first_say_s"] for t in llm_turns], 90),
            "ttft_p50": pct([t["ttft_s"] for t in llm_turns], 50), "ttft_p90": pct([t["ttft_s"] for t in llm_turns], 90),
            "toplam_p50": pct([t["total_s"] for t in llm_turns], 50),
            "toplam_p90": pct([t["total_s"] for t in llm_turns], 90),
            "uretim_tok_s_medyan": pct([t["gen_tps"] for t in llm_turns], 50)},
        "onbellek": {
            "oturum_ici": {"n": len(in_session), "prompt_n": [c["prompt_n"] for c in in_session],
                           "prompt_ms_medyan": pct([c["prompt_ms"] for c in in_session], 50),
                           "cache_n": [c["cache_n"] for c in in_session]},
            "l02_ilk_istek": {"prompt_n": [c["prompt_n"] for c in l02], "prompt_ms": [c["prompt_ms"] for c in l02]},
            "vakalar_arasi": {"n": len(first_calls), "prompt_n_medyan": pct([c["prompt_n"] for c in first_calls], 50),
                              "prompt_ms_medyan": pct([c["prompt_ms"] for c in first_calls], 50),
                              "prompt_ms_p90": pct([c["prompt_ms"] for c in first_calls], 90)}},
        "butce_asimi": over_budget,
        "ihlaller": viol,
        "gerilemeler": regress,
        "vakalar": now_case,
    }


def print_report(s):
    p = print
    p(f"\n=== FRIDAY eval {s['tarih']} | donmuş saat {s['donmus_saat']} | {s['backend']} / {s['model']}"
      f"{' | KİRLİ' if s.get('kirli') else ''}")
    if s.get("model_path"):
        p(f"sunucu: {s['model_path']} n_ctx={s.get('n_ctx')}")
    p(f"seed={s['seed']} tekrar={s['repeat']} vaka={s['vaka_sayisi']} süre={s['sure_s']} sn "
      f"ısınma load={s.get('isinma', {}).get('load_ms')} ms prompt={s.get('isinma', {}).get('prompt_n')} tok")
    p("\nKategori        geçen/toplam   %     fark")
    for k, v in s["kategoriler"].items():
        d = "" if v["fark"] is None else f"{v['fark']:+.1f}"
        p(f"  {k:<13} {v['gecen']:>3}/{v['toplam']:<3}      {v['yuzde']:>5}  {d}")
    t = s["toplam"]
    p(f"  TOPLAM        {t['gecen']:>3}/{t['kosu']:<3}      ortalama {t['ortalama_gecme']}")
    m = s["metrikler"]
    p(f"\nAraç doğruluğu {m['arac_dogrulugu']} ({m['arac_vaka_kosusu']} koşu) | Efendim {m['efendim_orani']} | "
      f"Türkçe {m['turkce_orani']} | siz-formu {m['siz_formu_orani']}")
    g = s["gecikme"]
    p(f"Gecikme (yazılı): ilk cümle p50/p90 {g['ilk_cumle_p50']}/{g['ilk_cumle_p90']} sn, TTFT p50/p90 "
      f"{g['ttft_p50']}/{g['ttft_p90']} sn, toplam p50/p90 {g['toplam_p50']}/{g['toplam_p90']} sn, "
      f"üretim {g['uretim_tok_s_medyan']} tok/s")
    o = s["onbellek"]
    p(f"Önbellek oturum içi (l01 tur 2-3): prompt_n {o['oturum_ici']['prompt_n']} prompt_ms medyan "
      f"{o['oturum_ici']['prompt_ms_medyan']} cache_n {o['oturum_ici']['cache_n']}")
    p(f"Önbellek vakalar arası: prompt_n medyan {o['vakalar_arasi']['prompt_n_medyan']}, prompt_ms medyan/p90 "
      f"{o['vakalar_arasi']['prompt_ms_medyan']}/{o['vakalar_arasi']['prompt_ms_p90']} | l02 {o['l02_ilk_istek']}")
    p(f"Bütçe aşımı: {s['butce_asimi']}")
    p("İhlaller: " + ", ".join(f"{k} {v}" for k, v in s["ihlaller"].items() if v))
    if s["gerilemeler"]:
        p("Gerileme: " + "; ".join(f"{k} ({c})" for k, c in s["gerilemeler"]))
    if s["repeat"] > 1:
        p("Vaka başına: " + " ".join(f"{k} {v['gecen']}/{v['kosu']}" for k, v in sorted(s["vakalar"].items())))
    if s.get("uyarilar"):
        p("UYARILAR: " + " | ".join(s["uyarilar"]))


# --- Ana akış --------------------------------------------------------------------------------------------
def select(cases, only):
    if not only:
        return cases
    keys = {k.strip() for k in only.split(",")}
    return [c for c in cases if c["id"] in keys or c["cat"] in keys]


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="FRIDAY Türkçe eval")
    ap.add_argument("--only")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--seed", type=int)
    ap.add_argument("--baseline", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--auto", action="store_true",
                    help="hata defterinden üretilen etkin vakaları da koş (eval/cases_auto.json; önce harvest.py)")
    a = ap.parse_args(argv)
    t_wall = time.time()
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    # (1) geçici DB
    tmp = RESULTS / f"tmp_{stamp}"
    tmp.mkdir(parents=True, exist_ok=True)
    db = tmp / "eval.db"
    if db.resolve() == (BASE / "memory.db").resolve():
        sys.exit("FRIDAY_DB gerçek memory.db'yi gösteriyor, duruldu.")
    os.environ["FRIDAY_DB"] = str(db)
    # (2) friday içe aktar, DB yolunu doğrula
    f = load_friday()
    dbs = [Path(r[2]).resolve() for r in f.DB.execute("PRAGMA database_list") if r[2]]
    assert dbs == [db.resolve()], f"friday.DB beklenmeyen dosya: {dbs}"
    warnings = []
    kirli = False
    # (3) canlı FRIDAY var mı
    live = friday_running()
    if live:
        if not a.force:
            sys.exit("Çalışan bir FRIDAY var (memory.db'ye yazar, Ollama önbelleğini paylaşır): " + live[0][:120])
        kirli = True
    # (4) backend
    info = preflight_backend(f, a.force)
    kirli = kirli or info.pop("kirli", False) or a.force
    sigs = {p: file_sig(BASE / p) for p in ("memory.db", "spotify_token.json")}
    # (5) saati dondur
    from cases import CASES, FACTS
    fixed = freeze_clock(f)
    reset_facts(f, FACTS)
    h1 = sys_hash(f)
    assert h1 == sys_hash(f), "build_system aynı çıktıyı vermiyor"
    if a.auto:  # gerçek hatalardan üretilen vakalar (harvest.py); id'leri "h" ile başlar, kategori "hasat"
        import harvest
        CASES = CASES + harvest.load_cases()
    cases = select(CASES, a.only)
    if not cases:
        sys.exit("Seçilen vaka yok.")
    if any(c.get("voice") for c in cases):
        import voice  # noqa: F401  (numpy/sounddevice; model ya da ses G/Ç yok) -- korumalardan önce
    real_tools = dict(f.TOOLS)
    # (6) korumalar
    install_guards()
    instrument(f)
    # (7) başlangıç zamanı
    run_start = datetime.now().isoformat()
    sys_text, sys_voice = f.build_system(False), f.build_system(True)
    cap = {"num_predict": MAX_TOKENS} if f.BACKEND == "ollama" else {"max_tokens": MAX_TOKENS}
    # ısınma (sonuçlara katılmaz)
    f.OPTIONS.clear()
    f.OPTIONS.update(cap)
    TURN.clear()
    w0 = f.chat_once(f.MODEL, [{"role": "system", "content": sys_text}, {"role": "user", "content": "merhaba"}],
                     f.TOOL_SPECS, think=False if f.THINK else None, on_text=lambda s: None)
    warm = llm_stats(dict(f.STATS))
    del w0
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"{stamp}_{f.BACKEND}_{re.sub(r'[^A-Za-z0-9.]+', '-', f.MODEL)}.jsonl"
    order_ = [c for c in cases if not c.get("voice")] + [c for c in cases if c.get("voice")]
    lines = []
    with open(out, "w", encoding="utf-8") as fh:
        for rep in range(a.repeat):
            for case in order_:
                f.OPTIONS.clear()
                f.OPTIONS.update(cap)
                if a.seed is not None:
                    f.OPTIONS["seed"] = a.seed + rep
                t0 = time.time()
                trace, world = run_case(f, case, rep, sys_text, sys_voice, real_tools, fixed, FACTS)
                results, passed, miss = evaluate(case, trace, world)
                ln = case_line(case, trace, world, results, passed, miss)
                lines.append(ln)
                fh.write(json.dumps(ln, ensure_ascii=False) + "\n")
                fh.flush()
                fails = ",".join(n for n, h in ln["failed"] if h)
                print(f"[{rep + 1}/{a.repeat}] {case['id']:<4} {'GEÇTİ' if passed else 'KALDI'} "
                      f"{time.time() - t0:5.1f} sn {fails}", file=sys.__stderr__, flush=True)
    uninstrument(f)
    uninstall_guards()
    if sys_hash(f) != h1:
        warnings.append("build_system çıktısı koşu sırasında değişti (saat dondurma kaçağı)")
    # memory.db denetimi
    texts = {t for c in cases for t in c["turns"]}
    bad = memory_db_check(texts, run_start)
    for p, sig in sigs.items():
        if file_sig(BASE / p) != sig:
            warnings.append(f"{p} koşu sırasında değişti (canlı bir FRIDAY oturumu yazmış olabilir)")
    baseline_path = RESULTS / "baseline.json"
    baseline = json.loads(baseline_path.read_text(encoding="utf-8")) if baseline_path.exists() else None
    header = {"tarih": datetime.now().strftime("%Y-%m-%d %H:%M"), "donmus_saat": fixed.strftime("%d.%m.%Y %H:%M"),
              **info, "seed": a.seed, "repeat": a.repeat, "vaka_sayisi": len(cases),
              # beyin ayarı: compare.py adayları bununla ayırt eder (aynı model, farklı KV / CPU katmanı)
              "ayar": {k: v for k, v in os.environ.items() if k in ("FRIDAY_GGUF", "FRIDAY_CTX", "FRIDAY_KV",
                                                                    "FRIDAY_NCMOE", "FRIDAY_MODEL")},
              "sure_s": round(time.time() - t_wall), "kirli": kirli, "isinma": warm, "jsonl": out.name,
              "memory_db_eval_satiri": len(bad), "uyarilar": warnings}
    s = summarize(lines, header, None if a.baseline else baseline)
    out.with_suffix(".summary.json").write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")
    print_report(s)
    print(f"\nmemory.db eval satırı: {len(bad)}")
    if a.baseline:
        shutil.copy(out.with_suffix(".summary.json"), baseline_path)
        print(f"baseline kaydedildi: {baseline_path}")
    print(f"sonuçlar: {out}")
    if bad:
        print(f"!!! HATA: memory.db'de eval metinleriyle eşleşen {len(bad)} satır var: {bad[:5]}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
