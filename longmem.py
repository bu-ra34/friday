"""Uzun süreli konuşma hafızası + hata defteri.

- Oturumlar log tablosundan çıkarılır: aralarında IDLE_GAP'ten uzun sessizlik olan mesaj grupları. Biten (son mesajı
  IDLE_GAP'ten eski) ve henüz özetlenmemiş oturumlar beyinle (yan yuva) 2-5 cümleye özetlenip episodes'a yazılır.
- recall(query): episode özetlerinde (FTS5, yoksa LIKE) ve gerekirse ham logda arar, tarihli 3-5 sonuç döndürür.
- mistakes: tool_error, user_correction, negative_rating, claimed_without_tool kayıtları (idle döngüsü inceler).
- guard_reply: turda bir araç hata verdiyse ve cevap bunu itiraf etmiyorsa dürüst bir cümle ekler.

friday.py'deki kancalar note_user / note_tool / note_claim / guard_reply; hepsi asla istisna fırlatmaz.
Idle döngüsü için: summarize_pending(), recent_mistakes(n), mark_mistake(id, status).
"""
import contextlib
import json
import os
import re
import sqlite3
import threading
import unicodedata
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

BRAIN_URL = "http://127.0.0.1:8080/v1/chat/completions"
IDLE_GAP = timedelta(minutes=10)   # bu kadar sessizlik oturumu bitirir
MAX_TURNS = 40                     # çok uzun oturumlar bu kadar mesajda bölünür
MIN_USER_TURNS = 2                 # daha kısa oturumlar özetlenmez (selamlaşma vb.), ama "işlendi" sayılır

ERROR_RE = re.compile(r"^(Araç hatası|Hata|Bilinmeyen araç)|Hata:|kurulamadı|HTTP (?:Error )?[45]\d\d\b|"
                      r"\b[45]\d\d (?:Client|Server) Error\b", re.I)
CORRECTION_RE = re.compile(r"\byanlış\b|uydurma|tahmini sonuç verme|öyle değil|yapamıyorsan söyle|yalan söyleme|"
                           r"\bhatalı\b|doğru değil|uyduruyorsun", re.I)
ADMIT_RE = re.compile(r"yapamadım|olmadı|hata|alınamadı|alamadım|erişemedim|ulaşamadım|başaramadım|bulamadım|"
                      r"açılamadı|açamadım|çalışmadı|başarısız|maalesef|sorun (?:çıktı|oluştu)|gerçekleşmedi|"
                      r"bulunamadı|yapılamadı|tamamlanamadı|yapmadım|çalıştırmadım|çalıştırılmadı|yapılmadı|"
                      r"\bonay\w*|\bizin\w*|reddet\w*|engel\w*|iptal", re.I)
TIME_WORDS = [  # (desen, gün aralığı başı, sonu) bugüne göre
    (re.compile(r"\bbugün", re.I), 0, -1), (re.compile(r"\bdün\b", re.I), 1, 0),
    (re.compile(r"geçen hafta|önceki hafta", re.I), 14, 0), (re.compile(r"bu hafta", re.I), 7, -1),
    (re.compile(r"geçen ay|önceki ay", re.I), 60, 0), (re.compile(r"bu ay", re.I), 31, -1),
]
STOP = {"geçen", "hafta", "dün", "bugün", "konuşmuştuk", "konuştuk", "neydi", "ne", "o", "bu", "şu", "ile", "ve",
        "hakkında", "mı", "mi", "mu", "mü", "ay", "önceki", "bir", "biz", "ben", "sen", "demiştim", "dedin"}
_FOLD = str.maketrans("çğıöşüâîû", "cgiosuaiu")
_DB_LOCK = threading.Lock()


def _fold_tr(text: str) -> str:
    s = unicodedata.normalize("NFC", str(text or ""))
    s = s.replace("İ", "i").replace("I", "ı").casefold().replace("i\u0307", "i")
    s = s.translate(_FOLD)
    return "".join(ch for ch in unicodedata.normalize("NFKD", s) if unicodedata.category(ch) != "Mn")


_STOP_FOLD = {_fold_tr(s) for s in STOP}


def db_path():
    return os.environ.get("FRIDAY_DB", str(Path(__file__).parent / "memory.db"))


def _db():
    p = db_path()
    db = sqlite3.connect(p, timeout=10)
    db.execute("PRAGMA busy_timeout=5000")
    if p != ":memory:":
        db.execute("PRAGMA journal_mode=WAL")
    with _DB_LOCK:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, ts TEXT, role TEXT, text TEXT, rating INTEGER);
            CREATE TABLE IF NOT EXISTS episodes (id INTEGER PRIMARY KEY, ts TEXT, summary TEXT);
            CREATE TABLE IF NOT EXISTS mistakes (id INTEGER PRIMARY KEY, ts TEXT, kind TEXT, user_text TEXT, reply TEXT,
                                                 tool TEXT, detail TEXT, status TEXT DEFAULT 'new');
        """)
        cols = {r[1] for r in db.execute("PRAGMA table_info(episodes)")}
        for c in ("start_ts", "end_ts", "topics"):  # eski şemaya (id, ts, summary) sütun ekle
            if c not in cols:
                try:
                    db.execute(f"ALTER TABLE episodes ADD COLUMN {c} TEXT")
                except sqlite3.OperationalError:
                    pass
        db.commit()
    return db


def has_fts(db):
    try:
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS episodes_fts USING fts5(summary, topics, "
                   "tokenize='unicode61 remove_diacritics 2')")
        return True
    except sqlite3.OperationalError:
        return False


def _fmt(ts):
    return (ts or "")[:16].replace("T", " ")


# --- özetleme ------------------------------------------------------------------------------------------

def brain(messages):
    """Yan yuvada (1), düşünmeden kısa bir cevap alır."""
    body = json.dumps({"messages": messages, "id_slot": 1, "temperature": 0.3, "max_tokens": 400,
                       "chat_template_kwargs": {"enable_thinking": False}}).encode()
    req = urllib.request.Request(BRAIN_URL, body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.load(r)["choices"][0]["message"]["content"]


PROMPT = ("Aşağıdaki konuşmayı 2-5 Türkçe cümleyle özetle: konuşulan konular, verilen kararlar, yarım kalan işler, "
          "başarısız olan şeyler. Sonra yeni bir satıra 'Konular: ' yazıp 2-6 kısa anahtar kelimeyi virgülle ver. "
          "Başka bir şey yazma.")


def _parse(text):
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    m = re.search(r"^\s*Konular\s*:\s*(.+)$", text, re.M | re.I)
    topics = m.group(1).strip() if m else ""
    summary = (text[:m.start()] if m else text).strip()
    return summary, topics


def sessions(rows, gap=IDLE_GAP, max_turns=MAX_TURNS):
    """rows: (id, ts, role, text) sıralı. Sessizlik ya da uzunluk sınırıyla bölünmüş gruplar döndürür."""
    out, cur, last = [], [], None
    for r in rows:
        try:
            t = datetime.fromisoformat(str(r[1]))
        except (TypeError, ValueError):
            continue
        if cur and (t - last > gap or len(cur) >= max_turns):
            out.append(cur)
            cur = []
        cur.append(r)
        last = t
    if cur:
        out.append(cur)
    return out


def _covered_until(db):
    row = db.execute("SELECT MAX(COALESCE(end_ts, ts)) FROM episodes").fetchone()
    return row[0] or ""


def summarize_pending(brain_fn=None, now=None, limit=5):
    """Biten ve özetlenmemiş oturumları özetler. Yazılan episode sayısını döndürür. Beyin hatasında durur."""
    brain_fn = brain_fn or brain
    now = now or datetime.now()
    done = 0
    with contextlib.closing(_db()) as db:
        fts = has_fts(db)
        rows = db.execute("SELECT id, ts, role, text FROM log WHERE ts > ? AND role IN ('user','assistant') ORDER BY id",
                          (_covered_until(db),)).fetchall()
        for s in sessions(rows):
            try:
                end_dt = datetime.fromisoformat(str(s[-1][1]))
            except (TypeError, ValueError):
                continue
            if now - end_dt < IDLE_GAP and len(s) < MAX_TURNS:
                break  # süren oturum
            if done >= limit:
                break
            start, end = s[0][1], s[-1][1]
            if sum(r[2] == "user" for r in s) < MIN_USER_TURNS:
                summary, topics = "", "(kısa)"
            else:
                text = "\n".join(f"{'Kullanıcı' if r[2] == 'user' else 'FRIDAY'}: {(r[3] or '')[:500]}" for r in s)[-10000:]
                try:
                    summary, topics = _parse(brain_fn([{"role": "system", "content": PROMPT},
                                                       {"role": "user", "content": text}]))
                except Exception:
                    break  # beyin meşgul/kapalı: sonra yine denenir
                if not summary:
                    break
            cur = db.execute("INSERT INTO episodes (ts, start_ts, end_ts, summary, topics) VALUES (?, ?, ?, ?, ?)",
                             (start[:16], start, end, summary, topics))
            if fts and summary:
                db.execute("INSERT INTO episodes_fts (rowid, summary, topics) VALUES (?, ?, ?)",
                           (cur.lastrowid, summary, topics))
            db.commit()
            done += 1
    return done


# --- recall --------------------------------------------------------------------------------------------

def _range(query, now):
    for rx, a, b in TIME_WORDS:
        if rx.search(query):
            day = now.replace(hour=0, minute=0, second=0, microsecond=0)
            return (day - timedelta(days=a)).isoformat(), (day - timedelta(days=b)).isoformat()
    return "", "9999"


def _words(query):
    ws = re.findall(r"[a-z0-9_]+", _fold_tr(query))
    return [w for w in ws if len(w) > 1 and w not in _STOP_FOLD]


def recall(query: str) -> str:
    """Geçmiş konuşma özetlerinde (ve gerekirse ham kayıtta) arar; tarihli en iyi 3-5 sonucu döndürür."""
    return search(query, datetime.now())


def search(query, now):
    with contextlib.closing(_db()) as db:
        since, until = _range(query, now)
        words = _words(query)
        hits = []
        end = "COALESCE(e.end_ts, e.ts)"
        if words and has_fts(db):
            # özetlenmiş ama dizine girmemiş eski kayıtlar (history.save_episode) dizine eklensin
            db.execute("INSERT INTO episodes_fts (rowid, summary, topics) SELECT id, summary, COALESCE(topics,'') "
                       "FROM episodes WHERE summary != '' AND id NOT IN (SELECT rowid FROM episodes_fts)")
            db.commit()
            q = " OR ".join(f'"{w}"*' for w in words)
            try:
                hits = db.execute(f"SELECT COALESCE(e.start_ts, e.ts), {end}, e.summary FROM episodes_fts f "
                                  f"JOIN episodes e ON e.id = f.rowid WHERE episodes_fts MATCH ? AND {end} >= ? "
                                  f"AND COALESCE(e.start_ts, e.ts) < ? ORDER BY rank LIMIT 5",
                                  (q, since, until)).fetchall()
            except sqlite3.OperationalError:
                hits = []
        if words and len(hits) < 5:  # LIKE / Türkçe katlama yedeği
            rows = db.execute(f"SELECT COALESCE(e.start_ts, e.ts), {end}, e.summary, COALESCE(e.topics,'') FROM episodes e "
                              f"WHERE e.summary != '' AND {end} >= ? AND COALESCE(e.start_ts, e.ts) < ? "
                              f"ORDER BY {end} DESC LIMIT 300", (since, until)).fetchall()
            scored = [(sum(w[:5] in _fold_tr((r[2] or "") + " " + (r[3] or "")) for w in words), r) for r in rows]
            seen_ep = set(hits)
            for n, r in sorted(scored, key=lambda x: -x[0]):
                if not n:
                    break
                ep = r[:3]
                if ep not in seen_ep:
                    hits.append(ep)
                    seen_ep.add(ep)
                if len(hits) >= 5:
                    break
        if not words or (not hits and since):  # sadece zaman soruldu: o aralığın son özetleri
            hits = hits or db.execute(f"SELECT COALESCE(e.start_ts, e.ts), {end}, e.summary FROM episodes e "
                                      f"WHERE e.summary != '' AND {end} >= ? AND COALESCE(e.start_ts, e.ts) < ? "
                                      f"ORDER BY {end} DESC LIMIT 5", (since, until)).fetchall()
        out = [f"[{_fmt(s)} - {_fmt(e)[11:]}] {t}" for s, e, t in hits]
        if len(out) < 3 and words:  # ham kayıt
            raw = []
            try:
                q = " OR ".join(f'"{w}"*' for w in words)
                raw = db.execute("SELECT l.ts, l.role, snippet(log_fts, 0, '«', '»', '…', 20) FROM log_fts "
                                 "JOIN log l ON l.id = log_fts.rowid WHERE log_fts MATCH ? AND l.ts >= ? AND l.ts < ? "
                                 "ORDER BY rank LIMIT 5", (q, since, until)).fetchall()
            except sqlite3.OperationalError:
                raw = []
            if not raw:
                candidates = db.execute(
                    "SELECT ts, role, text FROM log WHERE ts >= ? AND ts < ? ORDER BY id DESC LIMIT 500",
                    (since, until),
                ).fetchall()
                for ts, role, txt in candidates:
                    ft = _fold_tr(txt or "")
                    if any(w in ft for w in words):
                        raw.append((ts, role, (txt or "")[:200]))
                        if len(raw) >= 5:
                            break
            if raw:
                out.append("Ham kayıttan:")
                out += [f"[{_fmt(ts)}] {'Kullanıcı' if r == 'user' else 'FRIDAY'}: {t}" for ts, r, t in raw[:5 - len(hits)]]
    if not out:
        return "Geçmiş konuşmalarda bununla ilgili kayıt bulamadım. Tahmin yürütme; kullanıcıya hatırlamadığını söyle."
    return "\n".join(out)


TOOLS = {"recall": recall}
TOOL_SPECS = [{"type": "function", "function": {
    "name": "recall",
    "description": "Geçmiş konuşmaların özetlerinde ara ('geçen hafta ne konuşmuştuk', 'o proje neydi', 'dün ne "
                   "yapmıştık'). Geçmiş bir konuşma sorulduğunda tahmin etmeden önce MUTLAKA çağır; tarihli sonuç döner",
    "parameters": {"type": "object", "properties": {
        "query": {"type": "string", "description": "Anahtar kelimeler; zaman ifadesi de olabilir ('geçen hafta')"}},
        "required": ["query"]}}}]


# --- hata defteri --------------------------------------------------------------------------------------

def log_mistake(kind, user_text="", reply="", tool="", detail=""):
    with contextlib.closing(_db()) as db:
        cur = db.execute("INSERT INTO mistakes (ts, kind, user_text, reply, tool, detail, status) VALUES (?,?,?,?,?,?,'new')",
                         (datetime.now().isoformat(timespec="seconds"), kind, (user_text or "")[:1000],
                          (reply or "")[:2000], tool or "", (detail or "")[:2000]))
        db.commit()
        return cur.lastrowid


def is_tool_error(result):
    return bool(ERROR_RE.search(str(result)[:300]))


def sync_ratings(db=None):
    """log'daki olumsuz puanları (rating=-1) mistakes'e bir kez aktarır."""
    own = db is None
    db = db or _db()
    try:
        rows = db.execute("SELECT a.id, a.text, (SELECT u.text FROM log u WHERE u.id < a.id AND u.role='user' "
                          "ORDER BY u.id DESC LIMIT 1) FROM log a WHERE a.rating = -1 AND a.role='assistant' AND "
                          "NOT EXISTS (SELECT 1 FROM mistakes m WHERE m.kind='negative_rating' AND m.detail = 'log:' || a.id)"
                          ).fetchall()
        for lid, reply, user in rows:
            db.execute("INSERT INTO mistakes (ts, kind, user_text, reply, tool, detail, status) VALUES (?,?,?,?,?,?,'new')",
                       (datetime.now().isoformat(timespec="seconds"), "negative_rating", user or "", reply or "", "",
                        f"log:{lid}"))
        db.commit()
    finally:
        if own:
            db.close()


def recent_mistakes(n=20, status=None):
    """Son n hata kaydı (yeni önce) sözlük listesi olarak. status verilirse sadece o durumdakiler."""
    with contextlib.closing(_db()) as db:
        try:
            sync_ratings(db)
        except sqlite3.Error:
            pass
        db.row_factory = sqlite3.Row
        q, args = "SELECT * FROM mistakes", ()
        if status:
            q, args = q + " WHERE status = ?", (status,)
        return [dict(r) for r in db.execute(q + " ORDER BY id DESC LIMIT ?", (*args, int(n)))]


def mark_mistake(mistake_id, status):
    """Durumu değiştirir (ör. 'new' -> 'reviewed' / 'fixed' / 'ignored'). Kayıt varsa True."""
    with contextlib.closing(_db()) as db:
        n = db.execute("UPDATE mistakes SET status=? WHERE id=?", (status, int(mistake_id))).rowcount
        db.commit()
        return n > 0


# --- respond() kancaları: asla istisna fırlatmaz ---------------------------------------------------------

class Turn:
    """Bir turun araç hatalarını tutar."""
    def __init__(self, user):
        self.user = user
        self.failed = {}  # araç adı -> son hata (sonra başarılı olursa silinir)
        self.stopped = {}  # araç adı -> "blocked" / "denied" (izin, güven kuralı ya da sahibin reddi; iş yapılmadı)
        self.fail_log = {}  # araç adı -> son hata; başarıyla silinmez (iddia denetimi için)


def note_user(user):
    """Tur başı: düzeltme cümlesi varsa kaydeder; tur nesnesini döndürür."""
    turn = Turn(user)
    try:
        if CORRECTION_RE.search(user or ""):
            with contextlib.closing(_db()) as db:
                prev = db.execute("SELECT text FROM log WHERE role='assistant' ORDER BY id DESC LIMIT 1").fetchone()
            log_mistake("user_correction", user, prev[0] if prev else "")
    except Exception:
        pass
    return turn


def note_tool(turn, name, result, status=None):
    """status: turn.call_tool'un verdiği sınıf (guard.outcome: ok / fail / blocked / denied). Verilmezse sonuç
    metninden çıkarılır. "fail" dürüstlük notunu tetikler (guard_reply); engellenen ya da sahibin reddettiği çağrı
    tetiklemez (sahip zaten biliyor). Hata defterine sadece gerçek araç hataları yazılır: "şarkı bulunamadı" işin
    olmadığını gösterir ama aracın hatası değildir."""
    try:
        if status is None:
            status = "fail" if is_tool_error(result) else "ok"
        if status in ("blocked", "denied"):
            turn.stopped[name] = status
        elif status == "fail":
            turn.failed[name] = str(result)[:300]
            turn.fail_log[name] = str(result)[:300]
            if is_tool_error(result):
                log_mistake("tool_error", turn.user, "", name, str(result))
        elif status == "ok":
            turn.failed.pop(name, None)
    except Exception:
        pass


def note_claim(turn, reply):
    try:
        log_mistake("claimed_without_tool", turn.user, reply)
    except Exception:
        pass


ADMIT_STRICT = re.compile(r"yapamadım|olmadı|alınamadı|alamadım|erişemedim|ulaşamadım|başaramadım|bulamadım|"
                          r"açılamadı|açamadım|çalışmadı|başarısız|gerçekleşmedi|bulunamadı|yapılamadı|tamamlanamadı|"
                          r"yapmadım|çalıştırmadım|çalıştırılmadı|yapılmadı|hata verdi|reddet\w*|iptal", re.I)


def _short_err(text):
    line = next((l.strip() for l in str(text).splitlines() if l.strip() and not l.strip().startswith("[çıkış")), "")
    return line[:140]


def honest_text(turn, address="Efendim"):
    """Araç başarısız/engelli olduğu halde model "yaptım" dediğinde kullanıcıya gidecek dürüst cevap ('' = yok)."""
    try:
        if turn.failed or turn.fail_log:
            errs = turn.failed or turn.fail_log
            name, err = next(iter(errs.items()))
            detail = f" ({_short_err(err)})" if _short_err(err) else ""
            return (f"{address}, yapamadım: {name} hata verdi{detail}. İşlem gerçekleşmedi. "
                    f"İstersen tekrar deneyeyim ya da başka yoldan çözeyim.")
        if turn.stopped:
            name, why = next(iter(turn.stopped.items()))
            reason = "onay verilmedi" if why == "denied" else "güvenlik kuralı engelledi"
            return f"{address}, {name} çalıştırılmadı: {reason}. İşlem yapılmadı."
    except Exception:
        pass
    return ""


def guard_reply(turn, reply, claim_re=None):
    """Hata veren (işi yapamayan) araç varken cevap bunu söylemiyorsa kısa bir dürüstlük cümlesi ekler. Eklenen
    cümleyi döndürür ('' = yok). claim_re verilirse ve cevap "yaptım" diyorsa gevşek kelimeler (hata, izin...) kabul
    sayılmaz; yalnız açık itiraf sayılır."""
    try:
        if claim_re is not None and claim_re.search(reply or ""):
            admitted = ADMIT_STRICT.search(reply or "")
        else:
            admitted = ADMIT_RE.search(reply or "")
        if not turn.failed or admitted:
            return ""
        names = ", ".join(turn.failed)
        return f"Not: {names} aracı hata verdi, bu yüzden bu kısmı gerçekten yapamadım ya da doğrulayamadım."
    except Exception:
        return ""
