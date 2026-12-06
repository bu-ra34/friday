"""FRIDAY Özerk Düşünme Motoru v2 (Autonomous Mind Engine).

Çok adımlı bilişsel döngü (Radar -> Planlama -> Salt Okunur İnceleme -> Derin Sentez + Öz-Eleştiri),
odak düşünce zincirleri (`mind_threads`), onay kapılı aksiyon kuyruğu (`mind_actions`) ve
geri bildirimden öğrenen kategori ağırlıkları (`mind_feedback`) sağlar.

Güvenlik kuralları:
- %100 Python standart kütüphanesi + yerel modüller ile çalışır.
- İnceleme araçları (`_run_probe`) kesinlikle salt okunurdur; yan etki üretmez.
- Hiçbir aksiyon (fatura onayı, hatırlatıcı, hedef, beceri) kullanıcı onayı olmadan yürütülmez.
"""
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path

import channels
import goals
import history
import rag
import reminders
import skills
import workflows

BASE = Path(__file__).parent
_DEFAULT_DB = (BASE / "memory.db").resolve()
DB_PATH = os.environ.get("FRIDAY_DB", BASE / "memory.db")

SECTION = "mind"
HINTS = (
    r"özerk\w*|düşün\w*|içgörü\w*|odak\w*|zihin\w*|radar\w*|mind\b|"
    r"aksiyon öner\w*|proaktif\w*|arka plan.*analiz"
)
GUIDE = (
    "Özerk Düşünme Motoru araçları: mevcut içgörü/odak/aksiyon özetini görmek için mind_status, "
    "arka planda derinlemesine araştırılacak bir odak konusu eklemek için mind_focus, "
    "anlık çok adımlı bilişsel analiz turu başlatmak için mind_think_now kullan."
)

ON_EVENT = None  # callable(dict) -> None
BRAIN_FN = None  # callable(list[dict]) -> str
CHECK_FN = None  # callable() -> None (örn. idle.check; Yield yükseltebilir)

VALID_PROBES = (
    "rag_search",
    "history_search",
    "invoices_pending",
    "goals_list",
    "reminders_list",
    "audit_recent",
)
VALID_ACTION_KINDS = (
    "reminder",
    "goal",
    "invoice_review",
    "chat_followup",
    "skill",
)
_CONFIDENCE_THRESHOLD = 0.65
_MAX_THREAD_STEPS = 5
_MAX_PROBE_CHARS = 1200
_MAX_ACTIONS_PER_CYCLE = 3
_FOLD = str.maketrans("çğıöşüâîû", "cgiosuaiu")
_STOPWORDS_TR = frozenset({
    "ve", "ile", "icin", "gibi", "daha", "cok", "ama", "veya", "ya", "bir", "bu", "su",
    "o", "da", "de", "mi", "mu", "ne", "var", "yok", "olan", "olarak", "uzere",
    "hakkinda", "konusunda", "durumu", "durum", "mevcut", "gerekliligi", "gerekli",
    "kontrol", "kontrolu", "analizi", "sistemi", "sistem",
    "fatura", "taslak", "taslagini", "onayla",
})


def _tr_casefold(text: str) -> str:
    return (
        unicodedata.normalize("NFC", str(text or ""))
        .replace("İ", "i")
        .replace("I", "ı")
        .casefold()
        .replace("i\u0307", "i")
    )


def _norm_tokens(text: str) -> set[str]:
    s = _tr_casefold(text).translate(_FOLD).replace("ı", "i")
    toks = re.findall(r"[a-z0-9]{3,}", s)
    return {t for t in toks if t not in _STOPWORDS_TR}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def _runtime_truth() -> dict:
    fm = sys.modules.get("friday")
    if fm is None:
        return {}
    backend = str(getattr(fm, "BACKEND", ""))
    mfile = getattr(fm, "LLAMA_MODEL_FILE", None)
    if backend != "llama":
        model_name = str(getattr(fm, "MODEL", "") or (Path(mfile).name if mfile else ""))
    else:
        model_name = Path(mfile).name if mfile else str(getattr(fm, "MODEL", ""))
    return {
        "backend": backend,
        "model": model_name,
        "perf_mode": str(getattr(fm, "PERF_MODE", "")),
        "effort": str(getattr(fm, "EFFORT", "")),
        "auto_sleep": bool(getattr(fm, "AUTO_SLEEP", True)),
    }

_schema_lock = threading.Lock()
_schema_ready: set[str] = set()
_last_cycle_fp: dict[str, str] = {}
_stalled_threads: dict[str, dict[str, str]] = {}
_dup_hits: dict[str, dict[str, int]] = {}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _clip(text: str, limit: int = _MAX_PROBE_CHARS) -> str:
    clean = str(text or "").strip()
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 3)].rstrip() + "..."


def _same_db(other_path) -> bool:
    """İki DB yolunun aynı SQLite dosyasını (veya varsayılanı) gösterip göstermediğini kontrol eder."""
    try:
        cur = str(DB_PATH)
        oth = str(other_path)
        if cur == ":memory:" or oth == ":memory:":
            return cur == oth
        return Path(cur).resolve() == Path(oth).resolve()
    except OSError:
        return False


def _is_isolated_db() -> bool:
    """mind.DB_PATH gerçek memory.db dışında izole bir veritabanına yönlendirilmiş mi?"""
    try:
        cur = str(DB_PATH)
        if cur == ":memory:":
            return True
        return Path(cur).resolve() != _DEFAULT_DB
    except OSError:
        return False


def ensure_tables(db: sqlite3.Connection) -> None:
    """mind_* tablolarını oluşturur."""
    db.executescript("""
        CREATE TABLE IF NOT EXISTS mind_threads (
            id TEXT PRIMARY KEY,
            ts TEXT,
            updated_ts TEXT,
            topic TEXT,
            status TEXT DEFAULT 'open',
            priority INTEGER DEFAULT 3,
            step_count INTEGER DEFAULT 0,
            next_question TEXT DEFAULT '',
            notes_json TEXT DEFAULT '[]',
            sources_json TEXT DEFAULT '[]'
        );
        CREATE TABLE IF NOT EXISTS mind_insights (
            id TEXT PRIMARY KEY,
            ts TEXT,
            thread_id TEXT,
            title TEXT,
            body TEXT,
            confidence REAL,
            importance INTEGER,
            sources_json TEXT DEFAULT '[]',
            fingerprint TEXT,
            status TEXT DEFAULT 'active'
        );
        CREATE TABLE IF NOT EXISTS mind_actions (
            id TEXT PRIMARY KEY,
            ts TEXT,
            thread_id TEXT,
            kind TEXT,
            title TEXT,
            payload_json TEXT,
            rationale TEXT,
            status TEXT DEFAULT 'pending',
            decided_ts TEXT DEFAULT '',
            result TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS mind_feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT,
            category TEXT,
            decision TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_mind_insights_fp ON mind_insights(fingerprint);
    """)
    db.commit()


def _db() -> sqlite3.Connection:
    db_str = str(DB_PATH)
    is_mem = db_str == ":memory:"
    resolved_key = "" if is_mem else str(Path(db_str).resolve())
    if not is_mem:
        Path(resolved_key).parent.mkdir(parents=True, exist_ok=True)
    existed = (not is_mem) and Path(resolved_key).is_file() and Path(resolved_key).stat().st_size > 0
    db = sqlite3.connect(DB_PATH)
    db.execute("PRAGMA busy_timeout=5000")
    if is_mem:
        ensure_tables(db)
    else:
        with _schema_lock:
            if (not existed) or (resolved_key not in _schema_ready):
                ensure_tables(db)
                _schema_ready.add(resolved_key)
    return db


def _emit_state() -> None:
    if ON_EVENT is not None:
        try:
            ON_EVENT({"type": "mind_state", **state_snapshot()})
        except Exception:
            pass


def _check() -> None:
    if CHECK_FN is not None:
        CHECK_FN()


def _safe_query(db: sqlite3.Connection, sql: str, params: tuple = ()) -> list[tuple]:
    try:
        return db.execute(sql, params).fetchall()
    except sqlite3.Error:
        return []


def _parse_json_list(raw: str) -> list:
    try:
        val = json.loads(raw or "[]")
        return val if isinstance(val, list) else []
    except (ValueError, TypeError):
        return []


def _parse_json_dict(raw: str) -> dict:
    try:
        val = json.loads(raw or "{}")
        return val if isinstance(val, dict) else {}
    except (ValueError, TypeError):
        return {}


def category_weights() -> dict[str, float]:
    """mind_feedback kararlarından aksiyon kategorisi ağırlıklarını (0.1..2.0) hesaplar."""
    counts: dict[str, list[int]] = {k: [0, 0] for k in VALID_ACTION_KINDS}
    with contextlib.closing(_db()) as db:
        rows = _safe_query(db, "SELECT category, decision FROM mind_feedback")
    for cat, dec in rows:
        key = str(cat or "").strip()
        if not key:
            continue
        pair = counts.setdefault(key, [0, 0])
        if str(dec or "").strip().lower() == "approved":
            pair[0] += 1
        elif str(dec or "").strip().lower() == "rejected":
            pair[1] += 1
    return {
        k: round(max(0.1, min(2.0, 1.0 + 0.2 * app - 0.25 * rej)), 3)
        for k, (app, rej) in counts.items()
    }


def _calc_age_hours(ts_str: str, now_dt: datetime) -> float:
    try:
        dt = datetime.fromisoformat(str(ts_str or "").strip())
        return round(max(0.0, (now_dt - dt).total_seconds() / 3600.0), 1)
    except (ValueError, TypeError):
        return 0.0


def gather_radar_snapshot() -> dict:
    """Tüm yerel tablolardan eksik tablo/hata toleranslı radar özeti ve deterministik SHA-256 parmak izi üretir."""
    now_dt = datetime.now()
    now_iso = now_dt.isoformat(timespec="seconds")

    try:
        workspace = skills.get_active_workspace()
    except Exception:
        workspace = "genel"

    with contextlib.closing(_db()) as db:
        turns_rows = _safe_query(
            db, "SELECT id, ts, role, text FROM log ORDER BY id DESC LIMIT 10"
        )
        facts_rows = _safe_query(
            db, "SELECT id, ts, text, source FROM facts ORDER BY id DESC LIMIT 12"
        )
        goals_rows = _safe_query(
            db, "SELECT id, title, target_date, metric, status FROM goals WHERE status='active' ORDER BY id DESC LIMIT 10"
        )
        rag_rows = _safe_query(
            db, "SELECT id, title, source, workspace, chunk_count, ts FROM rag_docs ORDER BY ts DESC, rowid DESC LIMIT 12"
        )
        draft_rows = _safe_query(
            db, "SELECT id, ts, customer, total, currency, status FROM invoice_drafts WHERE status='draft' ORDER BY ts ASC LIMIT 12"
        )
        watch_rows = _safe_query(
            db, "SELECT id, folder, mode, workspace, enabled FROM watch_rules ORDER BY created_ts DESC LIMIT 10"
        )
        rem_rows = _safe_query(
            db, "SELECT id, due, text, repeat FROM reminders WHERE done=0 ORDER BY due ASC LIMIT 12"
        )
        evt_rows = _safe_query(
            db, "SELECT id, start, title, note FROM events ORDER BY start ASC LIMIT 10"
        )
        audit_rows = _safe_query(
            db, "SELECT id, ts, category, action, target, summary, status FROM audit_log ORDER BY id DESC LIMIT 12"
        )
        thread_rows = _safe_query(
            db,
            "SELECT id, topic, priority, step_count, next_question, updated_ts "
            "FROM mind_threads WHERE status='open' ORDER BY priority DESC, updated_ts DESC LIMIT 12",
        )
        past_ins_rows = _safe_query(
            db,
            "SELECT title, body FROM mind_insights WHERE status='active' ORDER BY ts DESC, rowid DESC LIMIT 8",
        )
        past_act_rows = _safe_query(
            db,
            "SELECT kind, title, status FROM mind_actions ORDER BY rowid DESC LIMIT 20",
        )

    weights = category_weights()
    recent_turns = [
        {"id": r[0], "ts": r[1], "role": r[2], "text": _clip(r[3], 200)}
        for r in reversed(turns_rows)
    ]
    facts = [
        {"id": r[0], "ts": r[1], "text": _clip(r[2], 180), "source": r[3] or ""}
        for r in facts_rows
    ]
    goals_list = [
        {"id": r[0], "title": r[1], "target_date": r[2] or "", "metric": r[3] or "", "status": r[4] or "active"}
        for r in goals_rows
    ]
    rag_docs = [
        {"id": r[0], "title": r[1], "source": r[2], "workspace": r[3], "chunk_count": r[4], "ts": r[5]}
        for r in rag_rows
    ]
    invoice_drafts = []
    for r in draft_rows:
        age_h = _calc_age_hours(r[1], now_dt)
        invoice_drafts.append({
            "id": r[0], "ts": r[1], "customer": r[2], "total": r[3],
            "currency": r[4], "status": r[5], "age_hours": age_h, "aging": age_h >= 24.0,
        })
    watch_rules = [
        {"id": r[0], "folder": r[1], "mode": r[2], "workspace": r[3], "enabled": bool(r[4])}
        for r in watch_rows
    ]
    rem_list = [
        {"id": r[0], "due": r[1], "text": _clip(r[2], 160), "repeat": r[3] or ""}
        for r in rem_rows
    ]
    events = [
        {"id": r[0], "start": r[1], "title": r[2], "note": _clip(r[3] or "", 120)}
        for r in evt_rows
    ]
    audit_log = [
        {"id": r[0], "ts": r[1], "category": r[2], "action": r[3], "target": r[4], "summary": _clip(r[5], 160), "status": r[6]}
        for r in audit_rows
    ]
    open_threads = [
        {"id": r[0], "topic": r[1], "priority": r[2], "step_count": r[3], "next_question": r[4] or "", "updated_ts": r[5]}
        for r in thread_rows
    ]
    recent_insights = [
        {"title": r[0] or "", "summary": _clip(r[1] or "", 140)}
        for r in past_ins_rows
    ]
    decided_actions = [
        {"kind": r[0] or "", "title": r[1] or "", "status": r[2] or ""}
        for r in past_act_rows
    ]
    runtime = _runtime_truth()

    fp_core = {
        "workspace": workspace,
        "runtime": runtime,
        "recent_turns": recent_turns,
        "facts": facts,
        "goals": goals_list,
        "rag_docs": rag_docs,
        "invoice_drafts": [{"id": d["id"], "ts": d["ts"], "customer": d["customer"], "total": d["total"], "status": d["status"]} for d in invoice_drafts],
        "watch_rules": watch_rules,
        "reminders": rem_list,
        "events": events,
        "audit_log": audit_log,
        # updated_ts defter tutma alanı: ilerlemesiz döngü onu yazınca parmak izi değişip konu tekrar koşmasın
        "open_threads": [{k: v for k, v in t.items() if k != "updated_ts"} for t in open_threads],
        "weights": weights,
    }
    fingerprint = hashlib.sha256(
        json.dumps(fp_core, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()

    return {
        "ts": now_iso,
        "workspace": workspace,
        "runtime": runtime,
        "recent_turns": recent_turns,
        "facts": facts,
        "goals": goals_list,
        "rag_docs": rag_docs,
        "invoice_drafts": invoice_drafts,
        "watch_rules": watch_rules,
        "reminders": rem_list,
        "events": events,
        "audit_log": audit_log,
        "open_threads": open_threads,
        "recent_insights": recent_insights,
        "decided_actions": decided_actions,
        "weights": weights,
        "fingerprint": fingerprint,
    }


def _probe_rag_search(query: str) -> str:
    q = str(query or "").strip()
    if not _is_isolated_db() or _same_db(rag.DB_PATH):
        try:
            ws = skills.get_active_workspace()
        except Exception:
            ws = "genel"
        hits = rag.search(q, top_k=4, workspace=ws) if q and ws != "genel" else []
        if not hits and q:
            hits = rag.search(q, top_k=4)
        if hits:
            return "\n".join(
                f"[{h['title']} · parça {h['chunk_idx'] + 1} · skor {h['score']:.2f}] {h['text'][:240]}"
                for h in hits
            )
        docs_list = rag.list_docs(limit=6)
        if docs_list:
            return "Kayıtlı belgeler: " + ", ".join(f"{d['title']} ({d['doc_id']})" for d in docs_list)
        return "Bilgi bankasında eşleşen kayıt yok."

    with contextlib.closing(_db()) as db:
        rows = _safe_query(
            db,
            "SELECT d.title, c.chunk_idx, c.text FROM rag_chunks c JOIN rag_docs d ON d.id = c.doc_id "
            "WHERE lower(c.text) LIKE ? OR lower(d.title) LIKE ? LIMIT 4",
            (f"%{q.lower()}%", f"%{q.lower()}%"),
        )
        if rows:
            return "\n".join(f"[{t} · parça {idx + 1}] {txt[:240]}" for t, idx, txt in rows)
        docs_rows = _safe_query(db, "SELECT id, title, workspace FROM rag_docs ORDER BY ts DESC LIMIT 6")
        if docs_rows:
            return "Kayıtlı belgeler: " + ", ".join(f"{t} ({did})" for did, t, _ in docs_rows)
    return "Bilgi bankasında eşleşen kayıt yok."


def _probe_history_search(query: str) -> str:
    q = str(query or "").strip()
    if (not _is_isolated_db() or _same_db(history.DB_PATH)) and q:
        try:
            return history.search_history(q)
        except Exception:
            pass
    with contextlib.closing(_db()) as db:
        if q:
            rows = _safe_query(
                db,
                "SELECT ts, role, text FROM log WHERE lower(text) LIKE ? ORDER BY id DESC LIMIT 8",
                (f"%{q.lower()}%",),
            )
        else:
            rows = _safe_query(db, "SELECT ts, role, text FROM log ORDER BY id DESC LIMIT 8")
    if not rows:
        return "Geçmiş konuşmalarda eşleşen kayıt yok."
    return "\n".join(f"[{str(ts)[:16]}] {role}: {_clip(txt, 160)}" for ts, role, txt in rows)


def _probe_invoices_pending(_query: str = "") -> str:
    if not _is_isolated_db() or _same_db(workflows.DB_PATH):
        try:
            drafts = workflows.list_invoices_data(status="draft", limit=10)
        except Exception:
            drafts = []
        if not drafts:
            return "Onay bekleyen fatura taslağı yok."
        return "\n".join(
            f"[{d['id']}] {d['customer']} (VKN/TCKN: {d['tax_id']}) · {d['total']} {d['currency']} · {str(d['ts'])[:16]}"
            for d in drafts
        )
    with contextlib.closing(_db()) as db:
        rows = _safe_query(
            db,
            "SELECT id, ts, customer, tax_id, total, currency FROM invoice_drafts WHERE status='draft' ORDER BY ts ASC LIMIT 10",
        )
    if not rows:
        return "Onay bekleyen fatura taslağı yok."
    return "\n".join(f"[{r[0]}] {r[2]} ({r[3]}) · {r[4]} {r[5]} · {str(r[1])[:16]}" for r in rows)


def _probe_goals_list(_query: str = "") -> str:
    with contextlib.closing(_db()) as db:
        rows = _safe_query(
            db, "SELECT id, title, target_date, metric FROM goals WHERE status='active' ORDER BY id DESC LIMIT 12"
        )
    if not rows:
        return "Aktif hedef yok."
    return "\n".join(
        f"#{r[0]} {r[1]}" + (f" (hedef {r[2]})" if r[2] else "") + (f" [{r[3]}]" if r[3] else "")
        for r in rows
    )


def _probe_reminders_list(_query: str = "") -> str:
    with contextlib.closing(_db()) as db:
        rem_rows = _safe_query(
            db, "SELECT id, due, text, repeat FROM reminders WHERE done=0 ORDER BY due ASC LIMIT 12"
        )
        evt_rows = _safe_query(
            db, "SELECT id, start, title FROM events ORDER BY start ASC LIMIT 8"
        )
    parts = []
    if rem_rows:
        parts.append("Hatırlatıcılar:\n" + "\n".join(
            f"#{r[0]} {r[1]}: {r[2]}" + (f" ({r[3]})" if r[3] else "") for r in rem_rows
        ))
    if evt_rows:
        parts.append("Takvim:\n" + "\n".join(f"#{e[0]} {e[1]}: {e[2]}" for e in evt_rows))
    return "\n".join(parts) if parts else "Bekleyen hatırlatıcı veya etkinlik yok."


def _probe_audit_recent(_query: str = "") -> str:
    if not _is_isolated_db() or _same_db(workflows.DB_PATH):
        try:
            items = workflows.recent_audit(limit=10)
        except Exception:
            items = []
        if not items:
            return "Denetim kaydı yok."
        return "\n".join(
            f"[{str(a['ts'])[:16]}] {a['category']}/{a['action']} ({a['status']}): {a['summary']}"
            for a in items
        )
    with contextlib.closing(_db()) as db:
        rows = _safe_query(
            db, "SELECT ts, category, action, status, summary FROM audit_log ORDER BY id DESC LIMIT 10"
        )
    if not rows:
        return "Denetim kaydı yok."
    return "\n".join(f"[{str(r[0])[:16]}] {r[1]}/{r[2]} ({r[3]}): {r[4]}" for r in rows)


_PROBE_HANDLERS = {
    "rag_search": _probe_rag_search,
    "history_search": _probe_history_search,
    "invoices_pending": _probe_invoices_pending,
    "goals_list": _probe_goals_list,
    "reminders_list": _probe_reminders_list,
    "audit_recent": _probe_audit_recent,
}


def _run_probe(probe_name: str, query: str = "") -> str:
    """Salt okunur inceleme aracı çalıştırır ve çıktıyı <= 1200 karaktere kırpar (sıfır yan etki)."""
    name = str(probe_name or "").strip()
    fn = _PROBE_HANDLERS.get(name)
    if fn is None:
        return ""
    try:
        out = fn(str(query or "").strip())
    except Exception as e:
        out = f"İnceleme okuma hatası: {e}"
    return _clip(out, _MAX_PROBE_CHARS)


def _row_to_thread(r: tuple) -> dict:
    return {
        "id": r[0],
        "ts": r[1],
        "updated_ts": r[2],
        "topic": r[3],
        "status": r[4],
        "priority": r[5],
        "step_count": r[6],
        "next_question": r[7] or "",
        "notes": _parse_json_list(r[8]),
        "sources": _parse_json_list(r[9]),
    }


def add_focus_thread(topic: str, priority: int = 3) -> dict:
    """Arka planda araştırılacak yeni bir düşünme zinciri (odak konusu) ekler veya günceller."""
    clean = " ".join(str(topic or "").split())[:240]
    if not clean:
        raise ValueError("Odak konusu boş olamaz.")
    try:
        prio = max(1, min(5, int(priority)))
    except (TypeError, ValueError):
        prio = 3
    now = _now()
    with contextlib.closing(_db()) as db:
        existing = db.execute(
            "SELECT id, ts, updated_ts, topic, status, priority, step_count, next_question, notes_json, sources_json "
            "FROM mind_threads WHERE status='open'"
        ).fetchall()
        for row in existing:
            if _tr_casefold(row[3] or "") == _tr_casefold(clean):
                new_prio = max(int(row[5] or 3), prio)
                db.execute(
                    "UPDATE mind_threads SET priority=?, updated_ts=? WHERE id=?",
                    (new_prio, now, row[0]),
                )
                db.commit()
                updated = db.execute(
                    "SELECT id, ts, updated_ts, topic, status, priority, step_count, next_question, notes_json, sources_json "
                    "FROM mind_threads WHERE id=?",
                    (row[0],),
                ).fetchone()
                thread = _row_to_thread(updated)
                db_key = str(DB_PATH)
                _stalled_threads.get(db_key, {}).pop(thread["id"], None)
                _dup_hits.get(db_key, {}).pop(thread["id"], None)
                _emit_state()
                return thread

        tid = "thr_" + uuid.uuid4().hex[:8]
        db.execute(
            "INSERT INTO mind_threads (id, ts, updated_ts, topic, status, priority, step_count, next_question, notes_json, sources_json) "
            "VALUES (?, ?, ?, ?, 'open', ?, 0, '', '[]', '[]')",
            (tid, now, now, clean, prio),
        )
        db.commit()
        created = db.execute(
            "SELECT id, ts, updated_ts, topic, status, priority, step_count, next_question, notes_json, sources_json "
            "FROM mind_threads WHERE id=?",
            (tid,),
        ).fetchone()
    thread = _row_to_thread(created)
    _emit_state()
    return thread


def list_threads(status: str = "open", limit: int = 12) -> list[dict]:
    """Düşünme zincirlerini listeler."""
    lim = max(1, min(100, int(limit or 12)))
    st = str(status or "").strip().lower()
    with contextlib.closing(_db()) as db:
        if st and st != "all":
            rows = db.execute(
                "SELECT id, ts, updated_ts, topic, status, priority, step_count, next_question, notes_json, sources_json "
                "FROM mind_threads WHERE status=? ORDER BY priority DESC, updated_ts DESC LIMIT ?",
                (st, lim),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT id, ts, updated_ts, topic, status, priority, step_count, next_question, notes_json, sources_json "
                "FROM mind_threads ORDER BY priority DESC, updated_ts DESC LIMIT ?",
                (lim,),
            ).fetchall()
    return [_row_to_thread(r) for r in rows]


def dismiss_thread(thread_id: str) -> bool:
    """Açık bir düşünme zincirini kapatır/reddeder."""
    tid = str(thread_id or "").strip()
    if not tid:
        return False
    now = _now()
    with contextlib.closing(_db()) as db:
        cur = db.execute(
            "UPDATE mind_threads SET status='dismissed', updated_ts=? WHERE id=? AND status!='dismissed'",
            (now, tid),
        )
        db.commit()
        ok = cur.rowcount > 0
    if ok:
        _emit_state()
    return ok


def _parse_llm_json(raw: str) -> dict | None:
    """<think> bloklarını ve markdown ```json çitlerini temizleyerek JSON sözlüğü ayrıştırır."""
    text = re.sub(r"<think>.*?</think>", "", str(raw or ""), flags=re.S).strip()
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.I)
    candidates = [fenced.group(1).strip()] if fenced else []
    candidates.append(text)
    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except (ValueError, TypeError):
            pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start:end + 1])
            if isinstance(obj, dict):
                return obj
        except (ValueError, TypeError):
            pass
    return None


def _snapshot_summary_text(snap: dict) -> str:
    """Radar özetini LLM istemi için kompakt metne dönüştürür."""
    parts = [f"Aktif çalışma alanı: {snap.get('workspace', 'genel')}"]
    rt = snap.get("runtime") or {}
    if rt.get("model"):
        parts.append(
            f"Aktif Sistem Gerçeği (bunu doğru kabul et, eski sohbetlerle çelişme): "
            f"backend={rt.get('backend', '')}, model={rt.get('model', '')}, "
            f"mod={rt.get('perf_mode', '')}, efor={rt.get('effort', '')}, "
            f"oto_uyku={rt.get('auto_sleep', True)}"
        )
    if snap.get("open_threads"):
        parts.append("Açık düşünce konuları: " + "; ".join(
            f"[{t['id']} p={t['priority']} adım={t['step_count']}] {t['topic']}"
            + (f" (sonraki soru: {t['next_question']})" if t.get("next_question") else "")
            for t in snap["open_threads"][:5]
        ))
    if snap.get("recent_insights"):
        parts.append("ZATEN ÜRETİLEN İÇGÖRÜLER (BUNLARI TEKRARLAMA): " + "; ".join(
            f"{i['title']}" for i in snap["recent_insights"][:6] if i.get("title")
        ))
    if snap.get("decided_actions"):
        parts.append("ZATEN ÖNERİLEN / ONAYLANAN / REDDEDİLEN AKSİYONLAR (ASLA TEKRARLAMA): " + "; ".join(
            f"[{a['kind']}/{a['status']}] {a['title']}" for a in snap["decided_actions"][:10] if a.get("title")
        ))
    if snap.get("invoice_drafts"):
        parts.append("Bekleyen fatura taslakları: " + "; ".join(
            f"[{d['id']}] {d['customer']} · {d['total']} {d['currency']} (~{d['age_hours']} saattir bekliyor)"
            for d in snap["invoice_drafts"][:5]
        ))
    if snap.get("rag_docs"):
        parts.append("Bilgi bankası belgeleri: " + ", ".join(
            f"{d['title']} ({d['workspace']})" for d in snap["rag_docs"][:6]
        ))
    if snap.get("goals"):
        parts.append("Aktif hedefler: " + "; ".join(
            f"#{g['id']} {g['title']}" for g in snap["goals"][:5]
        ))
    if snap.get("reminders"):
        parts.append("Yaklaşan hatırlatıcılar: " + "; ".join(
            f"{r['due']} {r['text']}" for r in snap["reminders"][:5]
        ))
    if snap.get("events"):
        parts.append("Takvim etkinlikleri: " + "; ".join(
            f"{e['start']} {e['title']}" for e in snap["events"][:5]
        ))
    if snap.get("facts"):
        parts.append("Kalıcı bilgiler: " + "; ".join(f["text"] for f in snap["facts"][:6]))
    if snap.get("recent_turns"):
        parts.append("Son konuşmalar: " + " | ".join(
            f"{t['role']}: {t['text']}" for t in snap["recent_turns"][-4:]
        ))
    if snap.get("audit_log"):
        parts.append("Son denetim olayları: " + "; ".join(
            f"{a['category']}/{a['action']}: {a['summary']}" for a in snap["audit_log"][:4]
        ))
    parts.append("Kategori ağırlıkları (kullanıcı geri bildirimi): " + json.dumps(snap.get("weights") or {}, ensure_ascii=False))
    return "\n".join(parts)[:3500]


def _default_probes_for_snapshot(snap: dict, topic: str) -> list[dict]:
    probes: list[dict] = []
    q = topic or "durum"
    if snap.get("rag_docs"):
        probes.append({"tool": "rag_search", "query": q})
    if snap.get("invoice_drafts"):
        probes.append({"tool": "invoices_pending", "query": ""})
    if len(probes) < 2 and snap.get("goals"):
        probes.append({"tool": "goals_list", "query": ""})
    if len(probes) < 2 and snap.get("recent_turns"):
        probes.append({"tool": "history_search", "query": q})
    if not probes:
        probes.append({"tool": "audit_recent", "query": ""})
    return probes[:2]


def _has_radar_signal(snap: dict) -> bool:
    keys = (
        "recent_turns", "facts", "goals", "rag_docs",
        "invoice_drafts", "watch_rules", "reminders", "events",
        "audit_log", "open_threads",
    )
    return any(bool(snap.get(k)) for k in keys)


def _select_target_thread(snap: dict, explicit_topic: str, force: bool = False, skip_ids: set[str] | None = None) -> dict | None:
    open_threads = list_threads(status="open", limit=20)
    clean_topic = " ".join(str(explicit_topic or "").split())
    if clean_topic:
        cf = _tr_casefold(clean_topic)
        for t in open_threads:
            if _tr_casefold(t["topic"]) == cf:
                return t
        return None
    if open_threads:
        if skip_ids:
            open_threads = [t for t in open_threads if t["id"] not in skip_ids]
            if not open_threads:
                return None
        if force:
            fresh = [t for t in open_threads if int(t.get("step_count", 0)) < 2]
            if not fresh:
                return None
            candidates = fresh
        else:
            below3 = [t for t in open_threads if int(t.get("step_count", 0)) < 3]
            candidates = below3 or open_threads
        candidates.sort(key=lambda t: (int(t.get("step_count", 0)), -int(t.get("priority", 3)), t.get("updated_ts", "")))
        return candidates[0]
    return None


def _persist_cycle_result(
    chosen_topic: str,
    target_thread: dict | None,
    title: str,
    body: str,
    confidence: float,
    importance: int,
    sources: list[str],
    next_question: str,
    resolved: bool,
    raw_actions: list,
    fp: str,
) -> tuple[str, dict, list[dict]]:
    now = _now()
    with contextlib.closing(_db()) as db:
        if target_thread:
            thread_id = target_thread["id"]
            row = db.execute(
                "SELECT step_count, notes_json, sources_json, priority FROM mind_threads WHERE id=?",
                (thread_id,),
            ).fetchone()
            prev_steps = int(row[0] or 0) if row else 0
            notes = _parse_json_list(row[1]) if row else []
            prev_sources = _parse_json_list(row[2]) if row else []
            new_steps = prev_steps + 1
            notes.append({"ts": now, "title": title, "summary": _clip(body, 280), "confidence": confidence})
            merged_sources = list(dict.fromkeys([*prev_sources, *sources]))[:20]
            new_status = "closed" if (resolved or new_steps >= _MAX_THREAD_STEPS) else "open"
            db.execute(
                "UPDATE mind_threads SET updated_ts=?, status=?, step_count=?, next_question=?, notes_json=?, sources_json=? "
                "WHERE id=?",
                (
                    now,
                    new_status,
                    new_steps,
                    "" if new_status == "closed" else next_question,
                    json.dumps(notes[-10:], ensure_ascii=False),
                    json.dumps(merged_sources, ensure_ascii=False),
                    thread_id,
                ),
            )
        else:
            thread_id = "thr_" + uuid.uuid4().hex[:8]
            notes = [{"ts": now, "title": title, "summary": _clip(body, 280), "confidence": confidence}]
            new_status = "closed" if resolved else "open"
            db.execute(
                "INSERT INTO mind_threads (id, ts, updated_ts, topic, status, priority, step_count, next_question, notes_json, sources_json) "
                "VALUES (?, ?, ?, ?, ?, 3, 1, ?, ?, ?)",
                (
                    thread_id,
                    now,
                    now,
                    chosen_topic[:240],
                    new_status,
                    "" if new_status == "closed" else next_question,
                    json.dumps(notes, ensure_ascii=False),
                    json.dumps(sources[:20], ensure_ascii=False),
                ),
            )

        ins_id = "ins_" + uuid.uuid4().hex[:8]
        db.execute(
            "INSERT INTO mind_insights (id, ts, thread_id, title, body, confidence, importance, sources_json, fingerprint, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')",
            (
                ins_id,
                now,
                thread_id,
                title,
                body,
                confidence,
                importance,
                json.dumps(sources[:20], ensure_ascii=False),
                fp,
            ),
        )

        past_rows = db.execute(
            "SELECT kind, title, payload_json FROM mind_actions ORDER BY rowid DESC LIMIT 60"
        ).fetchall()
        past_actions = [(str(r[0]), str(r[1]).strip()) for r in past_rows]
        seen_exact = {(k, _tr_casefold(t)) for k, t in past_actions}
        seen_invoice_ids: set[str] = set()
        seen_skill_slugs: set[str] = set()
        for r in past_rows:
            rk = str(r[0])
            rp = _parse_json_dict(r[2])
            if rk == "invoice_review":
                did = str(rp.get("draft_id") or rp.get("id") or "").strip()
                if did:
                    seen_invoice_ids.add(did)
            elif rk == "skill":
                slug = str(rp.get("slug") or "").strip()
                if slug:
                    seen_skill_slugs.add(slug)

        added_actions: list[dict] = []
        for item in raw_actions:
            if len(added_actions) >= _MAX_ACTIONS_PER_CYCLE:
                break
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "").strip().lower()
            act_title = " ".join(str(item.get("title") or "").split())[:160]
            if kind not in VALID_ACTION_KINDS or not act_title:
                continue
            payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
            draft_id = str(payload.get("draft_id") or payload.get("id") or "").strip() if kind == "invoice_review" else ""
            skill_slug = str(payload.get("slug") or "").strip() if kind == "skill" else ""
            if draft_id:
                if draft_id in seen_invoice_ids:
                    continue
            elif skill_slug:
                if skill_slug in seen_skill_slugs:
                    continue
            else:
                dedup_key = (kind, _tr_casefold(act_title))
                if dedup_key in seen_exact:
                    continue
                act_toks = _norm_tokens(act_title)
                if any(pk == kind and _jaccard(act_toks, _norm_tokens(pt)) >= 0.55 for pk, pt in past_actions):
                    continue
            seen_exact.add((kind, _tr_casefold(act_title)))
            if draft_id:
                seen_invoice_ids.add(draft_id)
            if skill_slug:
                seen_skill_slugs.add(skill_slug)
            past_actions.append((kind, act_title))
            rationale = _clip(item.get("rationale") or "", 400)
            act_id = "act_" + uuid.uuid4().hex[:8]
            db.execute(
                "INSERT INTO mind_actions (id, ts, thread_id, kind, title, payload_json, rationale, status, decided_ts, result) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', '', '')",
                (
                    act_id,
                    now,
                    thread_id,
                    kind,
                    act_title,
                    json.dumps(payload, ensure_ascii=False),
                    rationale,
                ),
            )
            added_actions.append({
                "id": act_id,
                "ts": now,
                "thread_id": thread_id,
                "kind": kind,
                "title": act_title,
                "payload": payload,
                "rationale": rationale,
                "status": "pending",
            })

        db.commit()

    saved_insight = {
        "id": ins_id,
        "ts": now,
        "thread_id": thread_id,
        "title": title,
        "body": body,
        "confidence": confidence,
        "importance": importance,
        "sources": sources[:20],
        "fingerprint": fp,
        "status": "active",
    }
    return thread_id, saved_insight, added_actions


def _mark_thread_no_progress(db_key: str, target_thread: dict | None, snap_fp: str, is_dup: bool = False) -> None:
    """İlerleme sağlamayan döngüde açık konunun zaman damgasını günceller veya tekrarlı dupta kapatır."""
    if not target_thread:
        _last_cycle_fp[db_key] = snap_fp
        return
    tid = target_thread["id"]
    _stalled_threads.setdefault(db_key, {})[tid] = snap_fp
    close_thread = False
    if is_dup:
        hits = _dup_hits.setdefault(db_key, {}).get(tid, 0) + 1
        _dup_hits[db_key][tid] = hits
        if int(target_thread.get("step_count", 0)) >= 2 or hits >= 2:
            close_thread = True
    with contextlib.closing(_db()) as db:
        if close_thread:
            db.execute(
                "UPDATE mind_threads SET status='closed', updated_ts=?, next_question='' WHERE id=?",
                (_now(), tid),
            )
        else:
            db.execute(
                "UPDATE mind_threads SET updated_ts=? WHERE id=?",
                (_now(), tid),
            )
        db.commit()
    if close_thread:
        _stalled_threads.get(db_key, {}).pop(tid, None)
        _dup_hits.get(db_key, {}).pop(tid, None)
    _emit_state()
    open_now = list_threads(status="open", limit=20)
    if not open_now or all(
        _stalled_threads.get(db_key, {}).get(t["id"]) == snap_fp
        for t in open_now
    ):
        _last_cycle_fp[db_key] = snap_fp


def run_cognitive_cycle(
    topic: str = "",
    think_fn=None,
    max_steps: int = 3,
    force: bool = False,
) -> dict:
    """Çok adımlı bilişsel düşünme döngüsü: Radar -> Planlama -> Salt Okunur İnceleme -> Derin Sentez & Kalite Kapısı."""
    brain = think_fn or BRAIN_FN
    if brain is None:
        return {
            "ok": False,
            "ran": False,
            "thread_id": "",
            "insight": None,
            "actions_added": [],
            "probes_used": [],
            "summary": "Düşünme motoru bağlı değil.",
        }

    _check()
    snap = gather_radar_snapshot()
    clean_topic = " ".join(str(topic or "").split())[:240]
    db_key = str(DB_PATH)
    skip_ids = (
        {tid for tid, sfp in _stalled_threads.get(db_key, {}).items() if sfp == snap["fingerprint"]}
        if (not force and not clean_topic)
        else None
    )
    target_thread = _select_target_thread(snap, clean_topic, force=force, skip_ids=skip_ids)

    if not force and not clean_topic and not target_thread:
        if not _has_radar_signal(snap):
            return {
                "ok": True,
                "ran": False,
                "thread_id": "",
                "insight": None,
                "actions_added": [],
                "probes_used": [],
                "summary": "İncelenecek yeni veri veya açık düşünme konusu yok.",
            }
        if _last_cycle_fp.get(db_key) == snap["fingerprint"]:
            return {
                "ok": True,
                "ran": False,
                "thread_id": "",
                "insight": None,
                "actions_added": [],
                "probes_used": [],
                "summary": "Radar durumunda değişiklik olmadığı için düşünme turu atlandı.",
            }

    # --- Adım 1: Planlayıcı (Planner) ---
    radar_text = _snapshot_summary_text(snap)
    focus_hint = ""
    if clean_topic:
        focus_hint = f"\nÖncelikli odak konusu: {clean_topic}"
    elif target_thread:
        focus_hint = (
            f"\nDevam eden açık düşünce zinciri: {target_thread['topic']} "
            f"(adım {target_thread['step_count']}/{_MAX_THREAD_STEPS}"
            + (f", sonraki soru: {target_thread['next_question']}" if target_thread.get("next_question") else "")
            + ")"
        )

    planner_sys = (
        "Sen FRIDAY'in Özerk Düşünme Planlayıcısısın. Radar özetini, 'Aktif Sistem Gerçeği' satırını ve "
        "'ZATEN ÜRETİLEN İÇGÖRÜLER' listesini incele. Daha önce üretilen içgörüleri veya reddedilen/onaylanan "
        "konuları ASLA tekrar seçme; belgeler, hedefler, hatırlatıcılar, iş akışı fikirleri veya yeni "
        "konuşmalardan GERÇEKTEN YENİ bir açı seç (yeni konu yoksa \"skip\": true döndür).\n"
        "Yalnızca geçerli JSON döndür:\n"
        '{"topic": "yeni odak konusu", "probes": [{"tool": "rag_search|history_search|invoices_pending|goals_list|reminders_list|audit_recent", "query": "kısa sorgu"}], "skip": false}\n'
        "En fazla 2 salt okunur inceleme aracı (probe) seç. Yüksek ağırlıklı aksiyon kategorilerine öncelik ver."
    )
    planner_user = f"{radar_text}{focus_hint}"

    _check()
    raw_plan = brain([
        {"role": "system", "content": planner_sys},
        {"role": "user", "content": planner_user},
    ])
    _check()

    plan = _parse_llm_json(raw_plan)
    if plan and plan.get("skip") is True and not force and not clean_topic:
        _last_cycle_fp[db_key] = snap["fingerprint"]
        return {
            "ok": True,
            "ran": False,
            "thread_id": target_thread["id"] if target_thread else "",
            "insight": None,
            "actions_added": [],
            "probes_used": [],
            "summary": "Planlayıcı şu an yeni bir inceleme gerekmediğini belirledi.",
        }

    chosen_topic = clean_topic or (
        str((plan or {}).get("topic") or "").strip()
        or (target_thread["topic"] if target_thread else "")
        or "Genel Durum Analizi"
    )[:240]

    planned_probes = []
    if plan and isinstance(plan.get("probes"), list):
        for p in plan["probes"]:
            if isinstance(p, dict):
                tname = str(p.get("tool") or p.get("name") or "").strip()
                if tname in VALID_PROBES:
                    planned_probes.append({"tool": tname, "query": str(p.get("query") or chosen_topic).strip()})
    if not planned_probes:
        planned_probes = _default_probes_for_snapshot(snap, chosen_topic)

    # --- Adım 2: Salt Okunur İnceleme Araçları (Probes) ---
    probes_used: list[str] = []
    evidence_blocks: list[str] = []
    source_labels: list[str] = []
    if int(max_steps or 3) >= 2:
        for item in planned_probes[:2]:
            _check()
            pname = item["tool"]
            pquery = item.get("query", "")
            result_text = _run_probe(pname, pquery)
            probes_used.append(pname)
            label = f"{pname}:{pquery}" if pquery else pname
            source_labels.append(label)
            evidence_blocks.append(f"[{label}]\n{result_text}")

    # --- Adım 3: Derin Sentez + Öz-Eleştiri Kapısı ---
    prev_notes_text = ""
    if target_thread and target_thread.get("notes"):
        prev_notes_text = "\nÖnceki adımlar:\n" + "\n".join(
            f"- {n.get('title', '')}: {n.get('summary', '')}"
            for n in target_thread["notes"][-3:]
        )

    synth_sys = (
        "Sen FRIDAY'in Derin Sentez ve Öz-Eleştiri Motorusun. Toplanan somut kanıtlara dayanarak "
        "yüksek kaliteli bir içgörü ve en fazla 3 somut aksiyon önerisi üret. "
        "'Aktif Sistem Gerçeği' bilgisini esas al; 'ZATEN ÜRETİLEN İÇGÖRÜLER' ve 'ZATEN ÖNERİLEN/ONAYLANAN/REDDEDİLEN "
        "AKSİYONLAR' içindekileri farklı kelimelerle bile olsa ASLA tekrarlama (yeni bulgu yoksa confidence < 0.50 ver).\n"
        "Aksiyon payload biçimleri: reminder={\"when\",\"text\"} (when: \"30 dk\", \"2 saat\" veya \"YYYY-MM-DD HH:MM\"), "
        "goal={\"title\",\"target_date\"}, "
        "invoice_review={\"draft_id\"}, skill={\"slug\",\"title\",\"instructions\"}, chat_followup={\"prompt\"}.\n"
        "Yalnızca geçerli JSON döndür:\n"
        '{"insight": {"title": "kısa başlık", "body": "somut Türkçe analiz", "confidence": 0.85, "importance": 2}, '
        '"next_question": "bir sonraki turda araştırılacak soru veya boş", "resolved": false, '
        '"actions": [{"kind": "reminder|goal|invoice_review|chat_followup|skill", "title": "...", "rationale": "...", "payload": {}}]}'
    )
    evidence_joined = "\n\n".join(evidence_blocks) if evidence_blocks else "(Ek inceleme kanıtı yok)"
    synth_user = (
        f"Konu: {chosen_topic}{prev_notes_text}\n\n"
        f"Radar Özeti:\n{radar_text}\n\n"
        f"İnceleme Kanıtları:\n{evidence_joined}"
    )

    _check()
    raw_synth = brain([
        {"role": "system", "content": synth_sys},
        {"role": "user", "content": synth_user},
    ])
    _check()

    synth = _parse_llm_json(raw_synth)
    if not synth:
        _mark_thread_no_progress(db_key, target_thread, snap["fingerprint"], is_dup=False)
        return {
            "ok": True,
            "ran": True,
            "thread_id": target_thread["id"] if target_thread else "",
            "insight": None,
            "actions_added": [],
            "probes_used": probes_used,
            "summary": "Sentez çıktısı yapılandırılmış JSON biçiminde değil; kalite kapısı tarafından atlandı.",
        }

    ins_obj = synth.get("insight") if isinstance(synth.get("insight"), dict) else (
        synth if "title" in synth and "body" in synth else {}
    )
    ins_title = " ".join(str(ins_obj.get("title") or "").split())[:160]
    ins_body = str(ins_obj.get("body") or "").strip()[:2000]
    try:
        confidence = max(0.0, min(1.0, float(ins_obj.get("confidence", 0.0))))
    except (TypeError, ValueError):
        confidence = 0.0
    try:
        importance = max(1, min(3, int(ins_obj.get("importance", 1))))
    except (TypeError, ValueError):
        importance = 1
    next_question = " ".join(str(synth.get("next_question") or "").split())[:300]
    resolved = bool(synth.get("resolved", False))
    raw_actions = synth.get("actions") if isinstance(synth.get("actions"), list) else []

    if confidence < _CONFIDENCE_THRESHOLD or not ins_title or not ins_body:
        _mark_thread_no_progress(db_key, target_thread, snap["fingerprint"], is_dup=False)
        return {
            "ok": True,
            "ran": True,
            "thread_id": target_thread["id"] if target_thread else "",
            "insight": None,
            "actions_added": [],
            "probes_used": probes_used,
            "summary": f"İçgörü öz-eleştiri kapısından geçemedi (güven={confidence:.2f}).",
        }

    ins_fp = hashlib.sha256(
        f"{ins_title.casefold()}|{ins_body.casefold()[:300]}".encode("utf-8")
    ).hexdigest()
    with contextlib.closing(_db()) as db:
        dup = db.execute(
            "SELECT id FROM mind_insights WHERE fingerprint=? AND status='active' LIMIT 1",
            (ins_fp,),
        ).fetchone()
        recent_rows = db.execute(
            "SELECT title, body FROM mind_insights WHERE status='active' ORDER BY ts DESC, rowid DESC LIMIT 12"
        ).fetchall()
    new_title_toks = _norm_tokens(ins_title)
    new_full_toks = _norm_tokens(ins_title + " " + ins_body[:240])
    fuzzy_dup = any(
        _jaccard(new_title_toks, _norm_tokens(r[0] or "")) >= 0.50
        or _jaccard(new_full_toks, _norm_tokens((r[0] or "") + " " + (r[1] or "")[:240])) >= 0.45
        for r in recent_rows
    )
    if dup or fuzzy_dup:
        _mark_thread_no_progress(db_key, target_thread, snap["fingerprint"], is_dup=True)
        return {
            "ok": True,
            "ran": True,
            "thread_id": target_thread["id"] if target_thread else "",
            "insight": None,
            "actions_added": [],
            "probes_used": probes_used,
            "summary": "Benzer içgörü zaten mevcut olduğu için tekrarlanmadı; yeni bir odak konusu ekleyin veya yeni veri sonrası tekrar deneyin.",
        }

    if target_thread:
        _stalled_threads.get(db_key, {}).pop(target_thread["id"], None)
        _dup_hits.get(db_key, {}).pop(target_thread["id"], None)

    thread_id, saved_insight, added_actions = _persist_cycle_result(
        chosen_topic=chosen_topic,
        target_thread=target_thread,
        title=ins_title,
        body=ins_body,
        confidence=confidence,
        importance=importance,
        sources=source_labels,
        next_question=next_question,
        resolved=resolved,
        raw_actions=raw_actions,
        fp=ins_fp,
    )
    _last_cycle_fp[db_key] = snap["fingerprint"]
    _emit_state()

    if importance >= 3:
        try:
            channels.notify_owner(f"🧠 FRIDAY Önemli İçgörü: {ins_title}\n{ins_body[:400]}")
        except Exception:
            pass

    return {
        "ok": True,
        "ran": True,
        "thread_id": thread_id,
        "insight": saved_insight,
        "actions_added": added_actions,
        "probes_used": probes_used,
        "summary": f"{ins_title}: {_clip(ins_body, 160)}",
    }


def _slugify(text: str) -> str:
    s = (text or "").replace("İ", "i").replace("I", "ı").casefold().replace("i\u0307", "i")
    s = s.translate(_FOLD).replace("ı", "i")
    s = re.sub(r"[^a-z0-9_-]+", "-", s).strip("_-")
    return (s[:48].strip("_-")) or ("mind-skill-" + uuid.uuid4().hex[:6])


def _audit(action: str, target: str, summary: str, details=None, status: str = "ok") -> None:
    if _is_isolated_db() and not _same_db(workflows.DB_PATH):
        return
    try:
        workflows.record_audit("mind", action, target, summary, details=details, status=status)
    except Exception:
        pass


def _execute_approved_action(kind: str, title: str, payload: dict, rationale: str) -> tuple[bool, str, dict]:
    """Onaylanan aksiyonu ilgili yerel modüle güvenli biçimde uygular."""
    extra: dict = {}
    if kind == "reminder":
        when = str(payload.get("when") or payload.get("due") or "60").strip()
        text = str(payload.get("text") or title).strip()
        repeat = str(payload.get("repeat") or "").strip()
        orig_db = reminders.DB_PATH
        swapped = _is_isolated_db() and not _same_db(orig_db)
        try:
            if swapped:
                reminders.DB_PATH = DB_PATH
            res_text = reminders.set_reminder(when, text, repeat)
        finally:
            if swapped:
                reminders.DB_PATH = orig_db
        if not res_text.startswith("Hatırlatıcı kuruldu:"):
            return False, res_text, extra
        return True, res_text, extra

    if kind == "goal":
        g_title = str(payload.get("title") or title).strip()
        target_date = str(payload.get("target_date") or "").strip()
        metric = str(payload.get("metric") or "").strip()
        why = str(payload.get("why") or rationale).strip()
        orig_env = os.environ.get("FRIDAY_DB")
        swapped = _is_isolated_db() and (not orig_env or not _same_db(orig_env))
        try:
            if swapped:
                os.environ["FRIDAY_DB"] = str(DB_PATH)
            res_text = goals.goal_add(g_title, target_date=target_date, metric=metric, why=why)
        finally:
            if swapped:
                if orig_env is None:
                    os.environ.pop("FRIDAY_DB", None)
                else:
                    os.environ["FRIDAY_DB"] = orig_env
        if res_text.startswith("Hata:"):
            return False, res_text, extra
        return True, res_text, extra

    if kind == "invoice_review":
        draft_id = str(payload.get("draft_id") or payload.get("id") or "").strip()
        if not draft_id:
            return False, "Fatura taslak kimliği (draft_id) eksik.", extra
        orig_db = workflows.DB_PATH
        swapped = _is_isolated_db() and not _same_db(orig_db)
        try:
            if swapped:
                workflows.DB_PATH = DB_PATH
            res = workflows.approve_invoice_data(draft_id, confirm_fn=lambda k, t: True)
        finally:
            if swapped:
                workflows.DB_PATH = orig_db
        ok = bool(res.get("ok"))
        return ok, str(res.get("message") or "Fatura işlemi tamamlandı."), {"invoice": res.get("invoice")} if res.get("invoice") else extra

    if kind == "skill":
        slug = str(payload.get("slug") or "").strip() or _slugify(title)
        s_title = str(payload.get("title") or title).strip()
        instructions = str(payload.get("instructions") or payload.get("body") or rationale or title).strip()
        triggers = payload.get("triggers") if payload.get("triggers") is not None else ""
        workspace = str(payload.get("workspace") or "").strip()
        saved = skills.save_skill_data(slug, s_title, instructions, triggers=triggers, workspace=workspace)
        return True, f"Beceri kaydedildi: {saved.get('slug', slug)}", {"skill": saved}

    if kind == "chat_followup":
        prompt = str(
            payload.get("prompt") or payload.get("question") or payload.get("message") or payload.get("text") or title
        ).strip()
        return True, f"Sohbet takibi hazır: {prompt}", {"prompt": prompt}

    return False, f"Desteklenmeyen aksiyon türü: {kind}", extra


def resolve_action(action_id: str, approve: bool) -> dict:
    """Bekleyen bir aksiyonu onaylar/uygular veya reddeder; kararı mind_feedback tablosuna işler."""
    aid = str(action_id or "").strip()
    if not aid:
        return {"ok": False, "status": "invalid", "message": "Aksiyon kimliği gerekli."}

    with contextlib.closing(_db()) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT id, thread_id, kind, title, payload_json, rationale, status "
            "FROM mind_actions WHERE id=?",
            (aid,),
        ).fetchone()
        if not row:
            db.rollback()
            return {"ok": False, "status": "not_found", "message": "Aksiyon bulunamadı."}
        _, _, kind, title, payload_json, rationale, cur_status = row
        if cur_status != "pending":
            db.rollback()
            return {"ok": False, "status": cur_status, "message": f"Bu aksiyon zaten '{cur_status}' durumunda."}

        now = _now()
        if not approve:
            msg = "Aksiyon reddedildi."
            cur = db.execute(
                "UPDATE mind_actions SET status='rejected', decided_ts=?, result=? WHERE id=? AND status='pending'",
                (now, msg, aid),
            )
            if cur.rowcount != 1:
                db.rollback()
                return {"ok": False, "status": cur_status, "message": f"Bu aksiyon zaten '{cur_status}' durumunda."}
            db.execute(
                "INSERT INTO mind_feedback (ts, category, decision) VALUES (?, ?, ?)",
                (now, kind, "rejected"),
            )
            db.commit()
            _audit("action_rejected", aid, f"{kind}: {title}", status="rejected")
            _emit_state()
            return {"ok": True, "status": "rejected", "kind": kind, "message": msg}

        cur = db.execute(
            "UPDATE mind_actions SET status='executing', decided_ts=? WHERE id=? AND status='pending'",
            (now, aid),
        )
        if cur.rowcount != 1:
            db.rollback()
            return {"ok": False, "status": cur_status, "message": f"Bu aksiyon zaten '{cur_status}' durumunda."}
        db.commit()

    payload = _parse_json_dict(payload_json)
    try:
        exec_ok, msg, extra = _execute_approved_action(kind, title, payload, rationale or "")
    except Exception as e:
        exec_ok, msg, extra = False, str(e), {}

    now = _now()
    final_status = "approved" if exec_ok else "failed"
    with contextlib.closing(_db()) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "UPDATE mind_actions SET status=?, decided_ts=?, result=? WHERE id=?",
            (final_status, now, _clip(msg, 400), aid),
        )
        if exec_ok:
            db.execute(
                "INSERT INTO mind_feedback (ts, category, decision) VALUES (?, ?, ?)",
                (now, kind, "approved"),
            )
        db.commit()

    _audit(
        "action_approved" if exec_ok else "action_failed",
        aid,
        f"{kind}: {title}",
        details={"result": _clip(msg, 200)},
        status="ok" if exec_ok else "error",
    )
    _emit_state()
    out = {"ok": exec_ok, "status": final_status, "kind": kind, "message": msg}
    out.update(extra)
    return out


def state_snapshot() -> dict:
    """HUD ve durum araçları için güncel mind durum özetini döndürür."""
    threads = list_threads(status="open", limit=12)
    with contextlib.closing(_db()) as db:
        ins_rows = db.execute(
            "SELECT id, ts, thread_id, title, body, confidence, importance, sources_json, fingerprint, status "
            "FROM mind_insights WHERE status='active' ORDER BY ts DESC, rowid DESC LIMIT 12"
        ).fetchall()
        act_rows = db.execute(
            "SELECT id, ts, thread_id, kind, title, payload_json, rationale, status "
            "FROM mind_actions WHERE status='pending' ORDER BY ts DESC, rowid DESC LIMIT 15"
        ).fetchall()
        stat_rows = db.execute(
            "SELECT status, COUNT(*) FROM mind_actions GROUP BY status"
        ).fetchall()
        open_thr_cnt = db.execute(
            "SELECT COUNT(*) FROM mind_threads WHERE status='open'"
        ).fetchone()[0]
        active_ins_cnt = db.execute(
            "SELECT COUNT(*) FROM mind_insights WHERE status='active'"
        ).fetchone()[0]

    insights = [
        {
            "id": r[0], "ts": r[1], "thread_id": r[2], "title": r[3], "body": r[4],
            "confidence": r[5], "importance": r[6], "sources": _parse_json_list(r[7]),
            "fingerprint": r[8], "status": r[9],
        }
        for r in ins_rows
    ]
    actions = [
        {
            "id": r[0], "ts": r[1], "thread_id": r[2], "kind": r[3], "title": r[4],
            "payload": _parse_json_dict(r[5]), "rationale": r[6] or "", "status": r[7],
        }
        for r in act_rows
    ]
    act_counts = {str(st): int(cnt) for st, cnt in stat_rows}
    return {
        "threads": threads,
        "insights": insights,
        "actions": actions,
        "weights": category_weights(),
        "stats": {
            "open_threads": int(open_thr_cnt or 0),
            "active_insights": int(active_ins_cnt or 0),
            "pending_actions": act_counts.get("pending", 0),
            "approved_actions": act_counts.get("approved", 0),
            "rejected_actions": act_counts.get("rejected", 0),
        },
    }


# --- FRIDAY Araçları ---
def mind_status() -> str:
    """Özerk düşünme motorunun açık odak konularını, son içgörülerini ve bekleyen aksiyonlarını özetler."""
    st = state_snapshot()
    stats = st["stats"]
    lines = [
        f"Özerk Zihin Durumu: {stats['open_threads']} açık konu, "
        f"{stats['active_insights']} etkin içgörü, {stats['pending_actions']} onay bekleyen aksiyon."
    ]
    if st["threads"]:
        lines.append("\nAçık Düşünme Konuları:")
        for t in st["threads"][:5]:
            lines.append(f"- [{t['id']}] {t['topic']} (öncelik {t['priority']}, adım {t['step_count']})")
    if st["insights"]:
        lines.append("\nSon İçgörüler:")
        for ins in st["insights"][:5]:
            lines.append(f"- {ins['title']} (güven {ins['confidence']:.2f}, önem {ins['importance']}): {_clip(ins['body'], 140)}")
    if st["actions"]:
        lines.append("\nOnay Bekleyen Aksiyonlar:")
        for a in st["actions"][:5]:
            lines.append(f"- [{a['id']}] ({a['kind']}) {a['title']}")
    return "\n".join(lines)


def mind_focus(topic: str, priority: int = 3) -> str:
    """Arka planda derinlemesine araştırılacak yeni bir odak düşünce zinciri ekler."""
    try:
        thr = add_focus_thread(topic, priority=priority)
        return f"Odak konusu eklendi [{thr['id']}] (öncelik {thr['priority']}): {thr['topic']}"
    except ValueError as e:
        return f"Hata: {e}"


def mind_think_now(topic: str = "") -> str:
    """Özerk bilişsel düşünme döngüsünü şimdi çalıştırır."""
    res = run_cognitive_cycle(topic=topic, force=True)
    if not res.get("ok"):
        return f"Hata: {res.get('summary') or 'Düşünme turu çalıştırılamadı.'}"
    if res.get("insight"):
        ins = res["insight"]
        act_cnt = len(res.get("actions_added") or [])
        return (
            f"İçgörü üretildi: {ins['title']} (güven {ins['confidence']:.2f}). "
            f"{ins['body'][:220]}"
            + (f" [{act_cnt} aksiyon önerisi kuyruğa alındı.]" if act_cnt else "")
        )
    return str(res.get("summary") or "Düşünme turu tamamlandı.")


TOOLS = {f.__name__: f for f in (mind_status, mind_focus, mind_think_now)}
TOOL_SPECS = [
    {
        "type": "function",
        "function": {
            "name": "mind_status",
            "description": "Özerk düşünme motorunun açık konularını, son içgörülerini ve onay bekleyen aksiyonlarını göster",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mind_focus",
            "description": "Arka planda çok adımlı olarak araştırılacak bir odak düşünme konusu ekle",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "Araştırılacak konu"},
                    "priority": {"type": "integer", "description": "Öncelik (1-5 arası, varsayılan 3)"},
                },
                "required": ["topic"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mind_think_now",
            "description": "Özerk bilişsel düşünme döngüsünü hemen çalıştır ve yeni içgörü/aksiyon önerileri üret",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "İsteğe bağlı odak konusu"},
                },
            },
        },
    },
]
