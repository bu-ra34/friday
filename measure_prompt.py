"""FRIDAY istem (prompt) ölçümü: araç doğruluğu, Türkçe/Efendim oranı, önbellek ve taşma senaryoları.

Sadece standart kütüphane. Hiçbir aracı çalıştırmaz: modelin istediği araca hazır (sahte) sonuç verilir.
memory.db'nin salt-okunur kopyasıyla çalışır, voice'u içe aktarmaz. Çıktılar %TEMP%\\friday_measure'a yazılır.

  python measure_prompt.py --offline                       # GPU'suz, yeni kodun assert'leri
  python measure_prompt.py --live --code baseline --runs 3 # baseline/ kopyasını ölç (GPU boş olmalı)
  python measure_prompt.py --live --code . --runs 3        # güncel kodu ölç
  python measure_prompt.py --compare A.json B.json
  python measure_prompt.py --live --route                  # araç listesi değişiminin önbellek maliyeti (~2-5 dk)
  python measure_prompt.py --live --speed                  # + önek kaydet/yükle, ilk token, üretim hızı tablosu
"""
import argparse
import inspect
import json
import os
import re
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT_DIR = Path(os.environ.get("TEMP", tempfile.gettempdir())) / "friday_measure"
EN_STOP = {"the", "and", "you", "is", "are", "what", "with", "this", "that", "for", "of", "to"}
CJK = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")

# 20 tek turluk vaka: (metin, kabul edilen ilk araçlar; None = araçsız cevap)
CASES = [
    ("selam", {None}),
    ("saat kaç", {None, "run_shell"}),
    ("Masaüstümde hangi dosyalar var?", {"run_shell"}),
    ("Spotify listelerimi göster", {"spotify_playlists"}),
    ("Duman çal", {"spotify_play"}),
    ("şu an hangi şarkı çalıyor", {"spotify_now", "now_playing"}),
    ("RTX 5060 fiyatı şu an ne kadar?", {"web_search"}),
    ("2 üzeri 64 kaç eder, hesapla", {"run_python"}),
    ("adım ne?", {None}),
    ("en sevdiğim renk mavi, bunu unutma", {"remember"}),
    ("ekran kartımın sıcaklığı kaç", {"run_shell"}),
    ("açık pencereleri listele", {"list_windows"}),
    ("not defterini aç", {"run_shell"}),
    ("sesi biraz kıs", {"media"}),
    ("README.md dosyasını oku", {"read_file"}),
    ("bugün neler olmuş haberlere bak", {"web_search"}),
    ("python ile fibonacci fonksiyonu yaz", {None, "ask_coder", "run_python"}),
    ("Sence yapay zekâ insanların işini elinden alacak mı?", {None}),
    ("ollama'da hangi modeller yüklü", {"run_shell"}),
    ("yarın İstanbul'da hava nasıl olacak", {"web_search"}),
]
CANNED = {
    "web_search": "- Sonuç başlığı\n  https://ornek.com/haber\n  Kısa özet, ayrıntılar sayfada.",
    "read_url": "Sayfa metni: istenen bilgi bu sayfada yer alıyor. Değer 42 olarak açıklandı.",
    "run_shell": "(çıktı yok, çıkış kodu 0)",
    "spotify_playlists": "Çalma listeleri:\n- Best (112 şarkı, sahibi: kullanici)\n- Türkçe Rap (87 şarkı, sahibi: kullanici)",
    "spotify_now": "Bu Akşam - Duman (çalıyor)",
    "now_playing": "Şu an çalan: Duman - Bu Akşam",
    "remember": "Kaydedildi.",
    "list_windows": "- Windows PowerShell\n- Spotify Premium",
}
STUB = "(test: bu araç çalıştırılmadı, başarılı kabul et)"
RETRY = "(Cevabın boş geldi. Gerekirse bir araç kullan ve Türkçe cevap ver.)"


def setup(code_dir):
    """memory.db'yi salt-okunur kopyalar, FRIDAY_DB/FRIDAY_SAFE'i ayarlar, friday'i code_dir'den yükler."""
    tmp = Path(tempfile.mkdtemp(prefix="friday_measure_"))
    copy = tmp / "memory_copy.db"
    src_db = HERE / "memory.db"
    if src_db.exists():
        src = sqlite3.connect(src_db.as_uri() + "?mode=ro", uri=True)
        dst = sqlite3.connect(copy)
        src.backup(dst)
        dst.close()
        src.close()
    assert copy.resolve() != src_db.resolve()
    os.environ["FRIDAY_DB"] = str(copy)
    os.environ["FRIDAY_SAFE"] = "1"
    sys.path.insert(0, str(Path(code_dir).resolve()))
    import friday as f
    try:
        import skills
        skills.SKILLS_DIR = tmp / "skills"
        skills.SOUL_FILE = tmp / "SOUL.md"
        skills.WORKSPACE_FILE = tmp / "data" / "workspace.json"
    except ImportError:
        pass
    assert Path(f.__file__).resolve().parent == Path(code_dir).resolve(), f.__file__
    dbs = [Path(r[2]).resolve() for r in f.DB.execute("PRAGMA database_list") if r[2]]
    assert dbs == [copy.resolve()], dbs
    # Ağ: sadece 127.0.0.1 (ek güvenlik; araç zaten çalıştırılmıyor)
    orig = urllib.request.urlopen

    def guarded(url, *a, **k):
        full = url.full_url if isinstance(url, urllib.request.Request) else str(url)
        if urllib.parse.urlparse(full).hostname != "127.0.0.1":
            raise RuntimeError(f"measure_prompt: ağ isteği engellendi {full[:80]}")
        return orig(url, *a, **k)

    urllib.request.urlopen = guarded
    return f, tmp


def system_text(f, voice_mode=False, user_text=""):
    if hasattr(f, "build_system"):
        params = inspect.signature(f.build_system).parameters
        s = f.build_system(voice_mode, user_text=user_text) if "user_text" in params else f.build_system(voice_mode)
        return s if isinstance(s, str) else "\n".join(m["content"] for m in s)
    return old_format(f)


def old_format(f):
    """Scratchpad betiklerinin kullandığı eski SYSTEM.format çağrısı (uyumluluk)."""
    return f.SYSTEM.format(facts="- test", model=f.MODEL, coder_model=f.CODER_MODEL, source=Path(f.__file__).resolve(),
                           model_params=f.PARAMS.get(f.MODEL, "?"), coder_params=f.PARAMS.get(f.CODER_MODEL, "?"),
                           quant=f.QUANT.get(f.MODEL, "Q4"), runtime=f.RUNTIME[f.BACKEND],
                           now=datetime.now().strftime("%d.%m.%Y %H:%M, %A"))


def user_content(f, text):
    """Yeni kod: saat sözcüklerinde '[Şu an: ...]' notu (prompt-tools STEP 7b). Eski kodda düz metin."""
    if hasattr(f, "TIME_WORDS") and f.TIME_WORDS.search(f.norm(text)):
        return f"[Şu an: {datetime.now():%d.%m.%Y %H:%M}]\n" + text
    return text


def freeze(f, messages, think):
    fn = getattr(f, "freeze_last_user", None)
    if fn:
        fn(messages, think)


def blank_tool_call_content(f, msg):
    """Yeni kod: Ollama'da araç çağrılı asistan mesajının içeriği boşaltılır (prompt-tools STEP 5)."""
    if hasattr(f, "freeze_last_user") and f.BACKEND == "ollama" and msg.get("tool_calls"):
        msg["content"] = ""


def ask(f, messages, think, options, tools=None):
    f.OPTIONS.clear()
    f.OPTIONS.update(options)
    specs = f.TOOL_SPECS if tools is None else tools
    fit = getattr(f, "fit_context", None)
    if fit:
        fit(messages, specs)
    t = time.perf_counter()
    msg = f.chat_once(f.MODEL, messages, specs, think=think if f.THINK else None, on_text=lambda s: None)
    dur = time.perf_counter() - t
    msg.pop("thinking", None)
    st = dict(getattr(f, "STATS", {}))
    return msg, dur, norm_stats(st)


def norm_stats(st):
    if "prompt_eval_count" in st or "prompt_eval_duration" in st:
        return {"prompt_n": st.get("prompt_eval_count"), "prompt_ms": round(st.get("prompt_eval_duration", 0) / 1e6, 1),
                "gen_n": st.get("eval_count"), "cache_n": None, "done_reason": st.get("done_reason")}
    return {"prompt_n": st.get("prompt_n"), "prompt_ms": round(st.get("prompt_ms", 0) or 0, 1),
            "gen_n": st.get("predicted_n"), "cache_n": st.get("cache_n"), "done_reason": None}


def opts(f, **kw):
    """Backend'e göre ayar adları (Ollama options / llama.cpp gövdesi)."""
    if f.BACKEND == "ollama":
        return kw
    m = dict(kw)
    if "num_predict" in m:
        m["max_tokens"] = m.pop("num_predict")
    return m


def is_turkish(text):
    words = re.findall(r"[A-Za-z]+", re.sub(r"```.*?```", " ", text, flags=re.S).lower())
    return sum(w in EN_STOP for w in words) < 3 and not CJK.search(text)


def run_turn(f, messages, text, options, max_rounds=3):
    """Bir kullanıcı turu: ilk araç adı kaydedilir, araçlara hazır cevap verilir, son metin döner."""
    think = f.THINK and bool(f.THINK_WORDS.search(text))
    specs = f.route_specs(text, messages, f.TOOL_SPECS) if hasattr(f, "route_specs") else f.TOOL_SPECS
    messages.append({"role": "user", "content": user_content(f, text)})
    first_tool, reply, retried = "?", "", False
    for _ in range(max_rounds):
        msg, dur, st = ask(f, messages, think, options, tools=specs)
        calls = msg.get("tool_calls") or []
        if first_tool == "?":
            first_tool = calls[0]["function"]["name"] if calls else None
        if not calls and not (msg.get("content") or "").strip() and not retried:
            retried = True
            freeze(f, messages, think)
            messages.append({"role": "user", "content": RETRY})
            continue
        blank_tool_call_content(f, msg)
        messages.append(msg)
        if not calls:
            reply = f.clean_reply(msg.get("content") or "")
            break
        for c in calls:
            name = c["function"]["name"]
            messages.append({"role": "tool", "tool_name": name, "content": CANNED.get(name, STUB)})
    return first_tool, reply


def live_cases(f, runs):
    greedy = []
    for text, ok in CASES:
        sysmsg = system_text(f, user_text=text)
        msgs = [{"role": "system", "content": sysmsg}]
        think = f.THINK and bool(f.THINK_WORDS.search(text))
        specs = f.route_specs(text, [], f.TOOL_SPECS) if hasattr(f, "route_specs") else f.TOOL_SPECS
        msgs.append({"role": "user", "content": user_content(f, text)})
        msg, dur, st = ask(f, msgs, think, opts(f, temperature=0, num_predict=200), tools=specs)
        calls = msg.get("tool_calls") or []
        tool = calls[0]["function"]["name"] if calls else None
        greedy.append({"text": text, "tool": tool, "ok": tool in ok, "accepted": sorted(map(str, ok))})
        print(f"  t=0 {'OK ' if tool in ok else 'YANLIŞ'} {text[:40]:<40} -> {tool}", file=sys.stderr, flush=True)
    sampled = []
    for seed in range(1, runs + 1):
        rows = []
        for text, ok in CASES:
            sysmsg = system_text(f, user_text=text)
            msgs = [{"role": "system", "content": sysmsg}]
            tool, reply = run_turn(f, msgs, text, opts(f, seed=seed, num_predict=1024))
            rows.append({"text": text, "tool": tool, "ok": tool in ok, "reply": reply[:400],
                         "turkish": is_turkish(reply), "efendim": bool(re.search(r"\bEfendim\b", reply)),
                         "su_an_echo": "[Şu an" in reply})
        n = len(rows)
        sampled.append({"seed": seed, "rows": rows,
                        "tool_acc": round(sum(r["ok"] for r in rows) / n, 3),
                        "turkish": round(sum(r["turkish"] for r in rows) / n, 3),
                        "efendim": round(sum(r["efendim"] for r in rows) / n, 3),
                        "su_an_echo": sum(r["su_an_echo"] for r in rows)})
        print(f"  seed {seed}: araç {sampled[-1]['tool_acc']} Türkçe {sampled[-1]['turkish']} "
              f"Efendim {sampled[-1]['efendim']}", file=sys.stderr, flush=True)
    return greedy, sampled


def canned_turn(messages, f, text, calls, reply):
    """Önbellek senaryosu için geçmişi üretimdeki gibi büyütür (araç çağrısı + çıktı + cevap)."""
    for name, args, out in calls:
        msg = {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": name, "arguments": args}}]}
        blank_tool_call_content(f, msg)
        messages.append(msg)
        messages.append({"role": "tool", "tool_name": name, "content": out})
    messages.append({"role": "assistant", "content": reply})


def cache_scenario(f):
    page = ("Döviz piyasalarında gün içinde dalgalı bir seyir izlendi. " * 30)[:1500]
    serp = ("- Dolar kuru bugün\n  https://ornek.com/doviz\n  Anlık döviz kurları ve grafikler.\n" * 25)[:1500]
    table = "\n".join(f"-a----        2{i % 9}.10.2026     1{i % 10}:0{i % 6}           {1000 + i * 37:>6} dosya_{i:02d}.txt"
                      for i in range(60))[:2500]
    turns = [
        ("selam", [], "Efendim, buyurun."),
        ("bugün dolar ne kadar araştır", [("web_search", {"query": "dolar kuru bugün"}, serp),
                                          ("read_url", {"url": "https://ornek.com/doviz"}, page)],
         "Efendim, okuduğum sayfaya göre dolar gün içinde dalgalı seyretti."),
        ("teşekkürler", [], "Efendim, rica ederim."),
        ("masaüstümdeki dosyaları listele", [("run_shell", {"command": "Get-ChildItem $HOME\\Desktop"}, table)],
         "Efendim, masaüstünüzde 60 dosya var."),
        ("kaç dosya varmış", [], "Efendim, 60 dosya var."),
        ("tamam sağ ol", [], "Efendim."),
    ]
    messages = [{"role": "system", "content": system_text(f)}]
    rows, prev_think = [], None
    for text, calls, reply in turns:
        freeze(f, messages, prev_think)
        think = f.THINK and bool(f.THINK_WORDS.search(text))
        messages.append({"role": "user", "content": user_content(f, text)})
        try:
            _, dur, st = ask(f, messages, think, opts(f, num_predict=1, seed=1))
            rows.append({"user": text, "think": think, "dur": round(dur, 3), **st})
        except OSError as e:
            rows.append({"user": text, "error": str(e)[:200]})
        canned_turn(messages, f, text, calls, reply)
        prev_think = think
        print(f"  önbellek: {text[:30]:<30} {rows[-1]}", file=sys.stderr, flush=True)
    return rows


# Konu değiştiren gerçekçi bir sohbet: her tur farklı araç bölümleri ister (toolroute).
ROUTE_TURNS = [
    ("selam", "Efendim, buyurun."),
    ("Duman çal", "Efendim, çalıyor."),
    ("yarın 3te dişçiyi hatırlat", "Efendim, yarın 15:00 için kurdum."),
    ("maillerimi özetle", "Efendim, üç yeni mail var."),
    ("teşekkürler", "Efendim, rica ederim."),
    ("masaüstümde hangi dosyalar var", "Efendim, 12 dosya var."),
    ("bu hafta programım ne", "Efendim, perşembe toplantınız var."),
    ("sıradaki şarkı", "Efendim."),
    ("annemi ara", "Efendim, arıyorum."),
    ("tamam", "Efendim."),
    ("ekranda ne var", "Efendim, tarayıcı açık."),
    ("iyi geceler", "Efendim, iyi geceler."),
]


def route_tool_sets(f, turns=ROUTE_TURNS):
    """Her turda gönderilecek araç adları (yönlendirmeli). Model gerekmez."""
    messages, out = [], []
    for text, reply in turns:
        out.append(tuple(s["function"]["name"] for s in f.route_specs(text, messages, f.TOOL_SPECS)))
        messages += [{"role": "user", "content": text}, {"role": "assistant", "content": reply}]
    return out


def route_scenario(f, routed=True):
    """Araç bloğu istemde sohbet geçmişinden ÖNCE durur: araç listesi turdan tura değişince sunucu o noktadan
    sonrasını (bütün geçmişi) baştan okur. routed=True: her turda toolroute'un seçtiği araçlar (üretimdeki gibi);
    False: her turda bütün araçlar (sabit önek). prompt_n = o turda baştan okunan token sayısı."""
    messages = [{"role": "system", "content": system_text(f)}]
    rows, prev = [], None
    for text, reply in ROUTE_TURNS:
        specs = f.route_specs(text, messages[1:], f.TOOL_SPECS) if routed else f.TOOL_SPECS
        names = tuple(s["function"]["name"] for s in specs)
        messages.append({"role": "user", "content": user_content(f, text)})
        try:
            _, dur, st = ask(f, messages, False, opts(f, num_predict=1, seed=1), tools=specs)
            rows.append({"user": text, "tools": len(names), "changed": prev is not None and names != prev,
                         "dur": round(dur, 3), **st})
        except OSError as e:
            rows.append({"user": text, "error": str(e)[:200]})
        messages.append({"role": "assistant", "content": reply})
        prev = names
        print(f"  {'yönlendirmeli' if routed else 'sabit'}: {text[:28]:<28} {rows[-1]}", file=sys.stderr, flush=True)
    ok = [r for r in rows[1:] if "prompt_ms" in r]  # ilk tur ikisinde de soğuk
    return {"rows": rows, "prompt_n_toplam": sum(r.get("prompt_n") or 0 for r in ok),
            "prompt_ms_toplam": round(sum(r.get("prompt_ms") or 0 for r in ok), 1),
            "degisen_tur": sum(bool(r.get("changed")) for r in rows)}


def _slot(f, action, filename=None):
    """llama-server yuva işlemi (erase/save/restore); süre (sn) ya da hata metni."""
    body = json.dumps({"filename": filename} if filename else {}).encode()
    req = urllib.request.Request(f"{f.LLAMA_URL}/slots/{f.CHAT_SLOT}?action={action}", body,
                                 {"Content-Type": "application/json"})
    t = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            r.read()
        return round(time.perf_counter() - t, 2)
    except OSError as e:
        return f"hata: {str(e)[:120]}"


def speed_scenario(f):
    """1.1 hız tablosu (yalnız llama.cpp): sabit önekin soğuk okunması, diske yazılması ve geri yüklenmesi,
    sıcak önekle ilk token, üretim hızı. Sohbet yuvasını boşaltır (çalışan FRIDAY yokken koşun)."""
    if f.BACKEND != "llamacpp":
        return {"atlandı": "yalnız llama.cpp"}
    system = system_text(f)
    specs = f.TOOL_SPECS  # sabit önek: bütün araçlar
    base = [{"role": "system", "content": system}]
    out = {"erase": _slot(f, "erase")}
    _, dur, st = ask(f, base + [{"role": "user", "content": "."}], False, opts(f, num_predict=1, seed=1), tools=specs)
    out["soguk_onek"] = {"sn": round(dur, 2), **st}
    name = "olcum-onek.bin"
    out["kaydet_sn"] = _slot(f, "save", name)
    out["erase2"] = _slot(f, "erase")
    out["yukle_sn"] = _slot(f, "restore", name)
    _, dur, st = ask(f, base + [{"role": "user", "content": "Selam, nasılsın?"}], False,
                     opts(f, num_predict=1, seed=1), tools=specs)
    out["sicak_ilk_token"] = {"sn": round(dur, 2), **st}
    _, dur, st = ask(f, base + [{"role": "user", "content": "Bana yapay zekânın kısa tarihini anlat."}], False,
                     opts(f, num_predict=160, seed=1), tools=specs)
    gen_s = f.STATS.get("predicted_per_second") or (st.get("gen_n") or 0) / max(dur, 1e-6)
    out["uretim"] = {"sn": round(dur, 2), "token_sn": round(gen_s, 1), **st}
    try:
        (Path(f.LLAMA_DIR) / "slots" / name).unlink(missing_ok=True)
    except OSError:
        pass
    print(f"  hız: {out}", file=sys.stderr, flush=True)
    return out


def speed_table(res):
    """Ölçüm sonucunu README'ye yapıştırılabilir Markdown tabloya çevirir."""
    sp, r1, r0 = res.get("hiz") or {}, res.get("yonlendirmeli") or {}, res.get("sabit") or {}
    rows = ["| Ölçüm | Değer |", "|---|---|"]

    def add(label, val):
        if val not in (None, "", {}):
            rows.append(f"| {label} | {val} |")
    so = sp.get("soguk_onek") or {}
    add("Kurallar + bütün araçlar, soğuk okuma", f"{so.get('sn')} sn ({so.get('prompt_n')} token)" if so else None)
    add("Önek önbelleğini diske yazma", f"{sp.get('kaydet_sn')} sn" if "kaydet_sn" in sp else None)
    add("Önek önbelleğini diskten yükleme", f"{sp.get('yukle_sn')} sn" if "yukle_sn" in sp else None)
    si = sp.get("sicak_ilk_token") or {}
    add("İlk token (önek sıcak)", f"{si.get('sn')} sn" if si else None)
    ur = sp.get("uretim") or {}
    add("Üretim hızı", f"{ur.get('token_sn')} token/sn" if ur else None)
    for label, r in (("yönlendirmeli araç listesi", r1), ("sabit araç listesi", r0)):
        if r:
            add(f"{len(ROUTE_TURNS) - 1} turluk sohbet, {label}",
                f"{r['prompt_n_toplam']} token baştan okundu, {r['prompt_ms_toplam'] / 1000:.1f} sn")
    return "\n".join(rows)


def overflow_scenario(f):
    big = ("Bu sayfa uzun bir teknik inceleme içeriyor, ölçüm tabloları ve karşılaştırmalar var. " * 80)[:6000]
    shell = ("-a----        27.10.2026     12:00           1234 uzun_dosya_adi_ornegi.log\n" * 120)[:6000]
    messages = [{"role": "system", "content": system_text(f)},
                {"role": "user", "content": "iki ekran kartını karşılaştır ve sistem loglarına da bak"}]
    canned_turn(messages, f, "", [("read_url", {"url": "https://a.com"}, big), ("read_url", {"url": "https://b.com"}, big),
                                  ("run_shell", {"command": "Get-ChildItem C:\\logs"}, shell)], "")
    messages.pop()  # son boş cevap yerine model cevap versin
    try:
        msg, dur, st = ask(f, messages, False, opts(f, num_predict=50, seed=1))
        return {"ok": bool((msg.get("content") or "").strip() or msg.get("tool_calls")), "dur": round(dur, 2), **st}
    except Exception as e:  # baseline llamacpp'de HTTP 400 beklenir
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:200]}"}


def static_size(f):
    """Sabit istem boyutu: Ollama'nın saydığı prompt_eval_count (önbellek olsa da tüm istemi sayar)."""
    sysmsg = system_text(f)
    out = {"system_chars": len(sysmsg), "tools_chars": len(json.dumps(f.TOOL_SPECS, ensure_ascii=False))}
    if hasattr(f, "route_specs"):
        routed = f.route_specs("selam", [], f.TOOL_SPECS)
        out["routed_tools_count"] = len(routed)
        out["routed_tools_chars"] = len(json.dumps(routed, ensure_ascii=False))
    if f.BACKEND == "ollama":
        msgs = [{"role": "system", "content": sysmsg}, {"role": "user", "content": "selam"}]
        _, _, with_tools = ask(f, msgs, False, opts(f, num_predict=1, seed=1))
        f.OPTIONS.clear()
        f.OPTIONS.update(num_predict=1, seed=1)
        f.chat_once(f.MODEL, msgs, None, think=False if f.THINK else None, on_text=lambda s: None)
        no_tools = norm_stats(dict(f.STATS))
        out.update(prompt_tokens_with_tools=with_tools["prompt_n"], prompt_tokens_no_tools=no_tools["prompt_n"],
                   tools_tokens=(with_tools["prompt_n"] or 0) - (no_tools["prompt_n"] or 0))
    else:
        body = {"messages": f.to_openai([{"role": "system", "content": sysmsg}, {"role": "user", "content": "selam"}]),
                "tools": f.TOOL_SPECS}
        req = urllib.request.Request(f.LLAMA_URL + "/apply-template", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            prompt = json.load(r)["prompt"]
        req = urllib.request.Request(f.LLAMA_URL + "/tokenize", json.dumps({"content": prompt}).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            out["prompt_tokens_with_tools"] = len(json.load(r)["tokens"])
    return out


def friday_running():
    cmd = ["powershell", "-NoProfile", "-Command",
           "(Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe'\").CommandLine"]
    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    return [ln for ln in out.splitlines() if re.search(r"friday\.py", ln, re.I)]


def live(a):
    if friday_running():
        sys.exit("Çalışan bir FRIDAY var; ölçüm Ollama önbelleğini paylaşır. Önce kapatın.")
    f, tmp = setup(a.code)
    if f.BACKEND == "ollama" and f.llama_up():
        sys.exit("llama-server açık; qwen3:8b VRAM'e sığmaz. Kapatın.")
    if f.BACKEND == "llamacpp" and not f.llama_up():
        sys.exit("llama-server kapalı (bu betik sunucu başlatmaz).")
    if not hasattr(f, "OPTIONS"):
        sys.exit("Bu kodda OPTIONS/STATS yok (eval STEP 0b öncesi); ölçülemez.")
    t0 = time.time()
    print(f"kod: {Path(f.__file__).resolve()} backend={f.BACKEND} model={f.MODEL}", file=sys.stderr)
    size = static_size(f)
    print(f"  sabit boyut: {size}", file=sys.stderr)
    if a.route or a.speed:  # araç listesi / önbellek karşılaştırması ve hız tablosu (~3-8 dk)
        sp = speed_scenario(f) if a.speed else None
        r1, r0 = route_scenario(f, routed=True), route_scenario(f, routed=False)
        res = {"tarih": datetime.now().strftime("%Y-%m-%d %H:%M"), "kod": str(Path(f.__file__).resolve()),
               "backend": f.BACKEND, "model": f.MODEL, "statik": size, "yonlendirmeli": r1, "sabit": r0, "hiz": sp}
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        out = Path(a.out) if a.out else OUT_DIR / f"route_{f.BACKEND}_{datetime.now():%Y%m%d-%H%M}.json"
        out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        shutil.rmtree(tmp, ignore_errors=True)
        print(f"\n=== araç listesi ve önbellek ({f.BACKEND}/{f.MODEL}), ilk tur hariç {len(ROUTE_TURNS) - 1} tur")
        for name, r in (("yönlendirmeli (şu an)", r1), ("sabit (FRIDAY_ROUTE=0)", r0)):
            print(f"  {name:<24} baştan okunan {r['prompt_n_toplam']:>7} token, {r['prompt_ms_toplam'] / 1000:6.1f} sn, "
                  f"araç listesi {r['degisen_tur']} turda değişti")
        faster = r0["prompt_ms_toplam"] < r1["prompt_ms_toplam"]
        print(f"  öneri: {'FRIDAY_ROUTE=auto (sabit liste daha hızlı)' if faster else 'yönlendirmeli kalsın'}; "
              f"doğruluk için: python measure_prompt.py --live --runs 3, FRIDAY_ROUTE=0 ile ve olmadan")
        print("\n" + speed_table(res))
        print(f"yazıldı: {out}")
        return
    greedy, sampled = live_cases(f, a.runs)
    cache = cache_scenario(f)
    overflow = overflow_scenario(f)

    def rng(key):
        xs = [s[key] for s in sampled]
        return {"ortalama": round(statistics.mean(xs), 3), "min": min(xs), "max": max(xs)}

    res = {"tarih": datetime.now().strftime("%Y-%m-%d %H:%M"), "kod": str(Path(f.__file__).resolve()),
           "backend": f.BACKEND, "model": f.MODEL, "runs": a.runs, "sure_s": round(time.time() - t0),
           "statik": size,
           "arac_dogrulugu_t0": round(sum(g["ok"] for g in greedy) / len(greedy), 3),
           "arac_dogrulugu_ornekli": rng("tool_acc"), "turkce_orani": rng("turkish"), "efendim_orani": rng("efendim"),
           "su_an_yankisi": sum(s["su_an_echo"] for s in sampled),
           "onbellek": cache, "tasma": overflow, "greedy": greedy, "sampled": sampled}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = Path(a.out) if a.out else OUT_DIR / f"{Path(a.code).resolve().name}_{f.BACKEND}_{datetime.now():%Y%m%d-%H%M}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    shutil.rmtree(tmp, ignore_errors=True)
    print_summary(res)
    print(f"yazıldı: {out}")


def print_summary(r):
    print(f"\n=== measure_prompt {r['tarih']} {r['backend']}/{r['model']} kod={r['kod']} süre={r['sure_s']} sn")
    print(f"Sabit istem: {r['statik']}")
    print(f"Araç doğruluğu t=0: {r['arac_dogrulugu_t0']} | örnekli: {r['arac_dogrulugu_ornekli']}")
    print(f"Türkçe: {r['turkce_orani']} | Efendim: {r['efendim_orani']} | '[Şu an' yankısı: {r['su_an_yankisi']}")
    print("Önbellek (her turun ilk isteği):")
    for row in r["onbellek"]:
        print(f"  {row.get('user', '')[:32]:<32} prompt_n={row.get('prompt_n')} prompt_ms={row.get('prompt_ms')} "
              f"cache_n={row.get('cache_n')} think={row.get('think')} {row.get('error', '')}")
    print(f"Taşma senaryosu: {r['tasma']}")


def compare(a_path, b_path):
    A = json.loads(Path(a_path).read_text(encoding="utf-8"))
    B = json.loads(Path(b_path).read_text(encoding="utf-8"))
    print(f"A: {A['kod']} ({A['tarih']})\nB: {B['kod']} ({B['tarih']})")
    print(f"araç t=0: {A['arac_dogrulugu_t0']} -> {B['arac_dogrulugu_t0']} ({B['arac_dogrulugu_t0'] - A['arac_dogrulugu_t0']:+.3f})")
    for k in ("arac_dogrulugu_ornekli", "turkce_orani", "efendim_orani"):
        a, b = A[k], B[k]
        print(f"{k}: {a['ortalama']} [{a['min']}-{a['max']}] -> {b['ortalama']} [{b['min']}-{b['max']}] "
              f"({b['ortalama'] - a['ortalama']:+.3f})")
    print(f"'[Şu an' yankısı: {A['su_an_yankisi']} -> {B['su_an_yankisi']}")
    print(f"sabit istem token: {A['statik'].get('prompt_tokens_with_tools')} -> {B['statik'].get('prompt_tokens_with_tools')}")
    print("önbellek prompt_ms (tur başı ilk istek):")
    for ra, rb in zip(A["onbellek"], B["onbellek"]):
        print(f"  {ra.get('user', '')[:30]:<30} {ra.get('prompt_ms')} -> {rb.get('prompt_ms')}  "
              f"(n {ra.get('prompt_n')} -> {rb.get('prompt_n')})")
    print(f"taşma: {A['tasma'].get('ok')} -> {B['tasma'].get('ok')}")


def offline(code):
    """GPU'suz kontroller. Yeni kod (prompt-tools Faz A) yoksa ilgili assert atlanır ve 'yok' yazılır."""
    f, tmp = setup(code)
    done, skipped = [], []
    # SYSTEM.format eski parametrelerle hâlâ çalışmalı (scratchpad betikleri)
    s = old_format(f)
    assert "FRIDAY" in s and "{now}" not in s and "{facts}" not in s
    done.append("SYSTEM.format uyumluluğu")
    if hasattr(f, "build_system"):
        a = system_text(f)
        assert isinstance(a, str) and "LANGUAGE RULE" in a
        assert "VOICE MODE" in system_text(f, True) and "VOICE MODE" not in a
        done.append("build_system")
    if hasattr(f, "freeze_last_user"):
        f.OLLAMA_SUFFIX = True
        backend = f.BACKEND
        f.BACKEND = "ollama"
        msgs = [{"role": "system", "content": "s"}]
        prev = None
        for i in range(6):
            f.freeze_last_user(msgs, prev)
            msgs.append({"role": "user", "content": f"mesaj {i}"})
            if i == 3:
                f.freeze_last_user(msgs, False)
                msgs.append({"role": "user", "content": RETRY})
            msgs.append({"role": "assistant", "content": "cevap"})
            prev = bool(i % 2)
        f.freeze_last_user(msgs, prev)
        f.freeze_last_user(msgs, prev)  # iki kez: tek ek
        for m in msgs:
            if m["role"] == "user":
                c = m["content"]
                assert c.count(" /no_think") + c.count(" /think") == 1, c
        f.OLLAMA_SUFFIX = False
        m2 = [{"role": "user", "content": "x"}]
        f.freeze_last_user(m2, False)
        assert m2[0]["content"] == "x"
        f.BACKEND = backend
        done.append("freeze_last_user")
    else:
        skipped.append("freeze_last_user")
    if hasattr(f, "fit_context"):
        msgs = [{"role": "system", "content": system_text(f)}]
        for i in range(3):
            msgs += [{"role": "user", "content": f"eski soru {i}"}, {"role": "assistant", "content": f"eski cevap {i}"}]
        msgs += [{"role": "user", "content": "önceki"},
                 {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "run_shell", "arguments": {"command": "x"}}}]},
                 {"role": "tool", "tool_name": "run_shell", "content": "x" * 12000},
                 {"role": "assistant", "content": "tamam"}, {"role": "user", "content": "yeni"}]
        f.fit_context(msgs, f.TOOL_SPECS)
        assert any(m.get("content") == "eski soru 0" for m in msgs), "eski turlar silinmemeli"
        for i, m in enumerate(msgs):
            if m["role"] == "tool":
                assert msgs[i - 1].get("tool_calls") or msgs[i - 1]["role"] == "tool", "öksüz araç mesajı"
        small = [{"role": "system", "content": "s"}, {"role": "user", "content": "selam"}]
        assert f.fit_context(small, f.TOOL_SPECS) is False
        done.append("fit_context")
    else:
        skipped.append("fit_context")
    if hasattr(f, "TIME_WORDS"):
        assert f.TIME_WORDS.search(f.norm("saat kaç")) and f.TIME_WORDS.search(f.norm("yarın ne zaman"))
        assert not f.TIME_WORDS.search(f.norm("selam"))
        done.append("TIME_WORDS")
    else:
        skipped.append("TIME_WORDS")
    if hasattr(f, "SAFE"):
        assert f.SAFE, "FRIDAY_SAFE=1 iken SAFE açık olmalı"
        for name in ("run_shell", "run_python", "click", "type_text", "press_keys", "media", "spotify_play"):
            assert getattr(f.TOOLS[name], "__name__", "") == "<lambda>", f"{name} SAFE'te sahte olmalı"
        done.append("FRIDAY_SAFE")
    else:
        skipped.append("FRIDAY_SAFE")
    if hasattr(f, "route_specs"):
        routed = f.route_specs("selam", [], f.TOOL_SPECS)
        assert isinstance(routed, list) and len(routed) <= len(f.TOOL_SPECS)
        done.append(f"route_specs({len(routed)}/{len(f.TOOL_SPECS)})")
        sets = route_tool_sets(f)
        changes = sum(a != b for a, b in zip(sets, sets[1:]))
        print(f"offline: {len(ROUTE_TURNS)} turluk örnek sohbette araç listesi {changes} turda değişiyor "
              f"(her değişimde araç bloğundan sonraki bütün geçmiş baştan okunur; canlı ölçüm: --live --route)")
    else:
        skipped.append("route_specs")
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"offline: geçti: {', '.join(done)}")
    if skipped:
        print(f"offline: bu kodda yok (atlandı): {', '.join(skipped)}")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="FRIDAY istem ölçümü")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--code", default=".")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--out")
    ap.add_argument("--compare", nargs=2)
    ap.add_argument("--route", action="store_true", help="--live ile: yönlendirmeli ve sabit araç listesinin önbellek maliyeti")
    ap.add_argument("--speed", action="store_true", help="--live ile: --route + önek kaydet/yükle, ilk token ve üretim hızı tablosu")
    a = ap.parse_args()
    if a.code == ".":
        a.code = str(HERE)
    elif not Path(a.code).is_absolute():
        a.code = str(HERE / a.code)
    if a.compare:
        compare(*a.compare)
    elif a.live:
        live(a)
    else:
        offline(a.code)


if __name__ == "__main__":
    main()
