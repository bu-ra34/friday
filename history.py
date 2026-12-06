"""Konuşma hafızası ve rutinler.

- search_history: geçmiş konuşmaların tamamında (log tablosu) ve oturum özetlerinde tam metin arama (SQLite FTS5).
- Oturum özeti: FRIDAY kapanırken o oturum kısaca özetlenip episodes tablosuna yazılır.
- Rutinler: kullanıcının bir kez anlattığı adım dizileri ("sabah rutini"); run_routine adımları modele geri verir.
"""
import contextlib
import os
import sqlite3
import unicodedata
import uuid
from datetime import datetime, timedelta
from pathlib import Path

DB_PATH = os.environ.get("FRIDAY_DB", Path(__file__).parent / "memory.db")
LEGACY_GAP_SEC = 5400  # 90 dk üzeri boşluk eski log satırlarını ayrı sohbetlere böler
_FOLD = str.maketrans("çğıöşüâîû", "cgiosuaiu")


def _fold_tr(text: str) -> str:
    s = unicodedata.normalize("NFC", str(text or ""))
    s = s.replace("İ", "i").replace("I", "ı").casefold().replace("i\u0307", "i")
    s = s.translate(_FOLD)
    return "".join(ch for ch in unicodedata.normalize("NFKD", s) if unicodedata.category(ch) != "Mn")


def _db():
    raw_db = str(DB_PATH)
    db = sqlite3.connect(raw_db)
    db.execute("PRAGMA busy_timeout=5000")
    if raw_db != ":memory:":
        db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, ts TEXT, role TEXT, text TEXT, rating INTEGER);
        CREATE TABLE IF NOT EXISTS episodes (id INTEGER PRIMARY KEY, ts TEXT, summary TEXT);
        CREATE TABLE IF NOT EXISTS routines (name TEXT PRIMARY KEY, steps TEXT);
        CREATE TABLE IF NOT EXISTS chats (id TEXT PRIMARY KEY, title TEXT NOT NULL, created_ts TEXT NOT NULL, updated_ts TEXT NOT NULL);
        CREATE VIRTUAL TABLE IF NOT EXISTS log_fts USING fts5(text, content='log', content_rowid='id',
                                                              tokenize='unicode61 remove_diacritics 2');
        CREATE TRIGGER IF NOT EXISTS log_ai AFTER INSERT ON log BEGIN
            INSERT INTO log_fts(rowid, text) VALUES (new.id, new.text); END;
    """)
    cols = {row[1] for row in db.execute("PRAGMA table_info(log)").fetchall()}
    if "chat_id" not in cols:
        db.execute("ALTER TABLE log ADD COLUMN chat_id TEXT")
    db.execute("CREATE INDEX IF NOT EXISTS idx_log_chat_id ON log(chat_id, id)")
    _ensure_log_ad_trigger(db)
    # ilk kurulum: eski kayıtları dizine ekle (log_fts'ten okumak log'u okur; dizinin dolu olduğunu docsize söyler)
    if not db.execute("SELECT 1 FROM log_fts_docsize LIMIT 1").fetchone():
        db.execute("INSERT INTO log_fts(log_fts) VALUES ('rebuild')")
        db.commit()
    return db


def _i_variants(w: str) -> list[str]:
    idxs = [i for i, ch in enumerate(w) if ch in ("i", "ı")]
    if not idxs or len(idxs) > 4:
        return [w]
    out = [""]
    for ch in w:
        if ch in ("i", "ı"):
            out = [p + v for p in out for v in ("i", "ı")]
        else:
            out = [p + ch for p in out]
    return out


def _fts_query(text):
    words = [w for w in "".join(c if c.isalnum() else " " for c in _fold_tr(text)).split() if len(w) > 1]
    terms = []
    for w in words:
        for v in _i_variants(w):
            terms.append(f'"{v}"*')
    return " OR ".join(terms)


def search_history(query: str, days: str = "") -> str:
    """Geçmiş konuşmalarda arar. days: son kaç gün (boş = hepsi)."""
    since = (datetime.now() - timedelta(days=int(days))).isoformat() if str(days).strip().isdigit() else ""
    out = []
    q = _fts_query(query)
    words = [_fold_tr(w) for w in str(query or "").split() if len(w) > 2]
    all_words = [w for w in "".join(c if c.isalnum() else " " for c in _fold_tr(query)).split() if len(w) > 1]
    with contextlib.closing(_db()) as db:
        if q:
            rows = db.execute("SELECT l.ts, l.role, snippet(log_fts, 0, '«', '»', '…', 24) FROM log_fts "
                              "JOIN log l ON l.id = log_fts.rowid WHERE log_fts MATCH ? AND l.ts >= ? "
                              "ORDER BY rank LIMIT 12", (q, since)).fetchall()
            out += [f"[{ts[:16].replace('T', ' ')}] {'Kullanıcı' if role == 'user' else 'FRIDAY'}: {s}" for ts, role, s in rows]
        if not out and all_words:
            for ts, role, txt in db.execute(
                "SELECT ts, role, text FROM log WHERE ts >= ? ORDER BY id DESC LIMIT 500",
                (since,),
            ).fetchall():
                ft = _fold_tr(txt or "")
                if any(w in ft for w in all_words):
                    out.append(f"[{(ts or '')[:16].replace('T', ' ')}] {'Kullanıcı' if role == 'user' else 'FRIDAY'}: {(txt or '')[:200]}")
                    if len(out) >= 12:
                        break
        eps = [
            (ts, summary)
            for ts, summary in db.execute(
                "SELECT ts, summary FROM episodes WHERE ts >= ? ORDER BY ts DESC LIMIT 50",
                (since,),
            ).fetchall()
            if (summary is not None) and (not words or any(w[:5] in _fold_tr(summary) for w in words))
        ][:5]
    if eps:
        out.append("Oturum özetleri:")
        out += [f"[{(ts or '')[:16].replace('T', ' ')}] {s}" for ts, s in eps]
    return "\n".join(out) if out else "Geçmişte bununla ilgili bir şey bulamadım."


def save_episode(summary):
    with contextlib.closing(_db()) as db:
        db.execute("INSERT INTO episodes (ts, summary) VALUES (?, ?)", (datetime.now().isoformat(timespec="minutes"), summary))
        db.commit()


def save_routine(name: str, steps: str) -> str:
    with contextlib.closing(_db()) as db:
        db.execute("INSERT OR REPLACE INTO routines VALUES (?, ?)", (name.strip().lower(), steps.strip()))
        db.commit()
    return f"Rutin kaydedildi: {name}"


def list_routines() -> str:
    with contextlib.closing(_db()) as db:
        rows = db.execute("SELECT name, steps FROM routines ORDER BY name").fetchall()
    return "\n".join(f"- {n}: {s}" for n, s in rows) if rows else "Kayıtlı rutin yok."


def run_routine(name: str) -> str:
    n = name.strip().lower()
    with contextlib.closing(_db()) as db:
        row = db.execute("SELECT name, steps FROM routines WHERE name=?", (n,)).fetchone() or \
            db.execute("SELECT name, steps FROM routines WHERE name LIKE ?", (f"%{n}%",)).fetchone()
    if not row:
        return f"'{name}' adında rutin yok. Kayıtlı rutinler:\n{list_routines()}"
    return (f"Rutin '{row[0]}' adımları:\n{row[1]}\n"
            "Şimdi bu adımları sırayla, her biri için uygun aracı GERÇEKTEN çağırarak uygula; sonunda kısaca özetle.")


TOOLS = {f.__name__: f for f in (search_history, save_routine, list_routines, run_routine)}
TOOL_SPECS = [
    {"type": "function", "function": {"name": "search_history",
     "description": "Geçmiş konuşmalarda ara ('geçen hafta ne konuşmuştuk', 'sana X'i söylemiş miydim'). Hatırlamadığın "
                    "geçmiş bir konu sorulursa uydurmadan önce bunu çağır",
     "parameters": {"type": "object", "properties": {
         "query": {"type": "string", "description": "Anahtar kelimeler"},
         "days": {"type": "string", "description": "Son kaç gün (boş = hepsi)"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "save_routine",
     "description": "Kullanıcının tarif ettiği bir rutini kaydet (ör. 'sabah rutini': hava durumu, haberler, Spotify'da X listesi)",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"},
                                                    "steps": {"type": "string", "description": "Numaralı adımlar"}},
                    "required": ["name", "steps"]}}},
    {"type": "function", "function": {"name": "list_routines", "description": "Kayıtlı rutinleri listele",
     "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "run_routine", "description": "Kayıtlı bir rutini çalıştır ('sabah rutini')",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}},
]


# ── Kalıcı Konuşma Geçmişi (Sohbet Oturumları) ──

def _ensure_log_ad_trigger(db) -> None:
    """log_fts tablosu varsa DELETE tetikleyicisini oluşturur."""
    has_fts = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='log_fts'"
    ).fetchone()
    if has_fts:
        db.execute(
            "CREATE TRIGGER IF NOT EXISTS log_ad AFTER DELETE ON log BEGIN "
            "INSERT INTO log_fts(log_fts, rowid, text) VALUES ('delete', old.id, old.text); END"
        )


def _collapse_clip(text: str | None, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


def make_title(text: str, fallback_ts: str = "") -> str:
    """İlk kullanıcı mesajından kısa sohbet başlığı üretir."""
    clean = " ".join(str(text or "").split())
    if not clean:
        fb = str(fallback_ts or "").strip()
        return f"Sohbet {fb[:10]}" if fb else "Yeni Sohbet"
    if len(clean) <= 60:
        return clean
    return clean[:59].rstrip() + "…"


def ensure_chats(db) -> int:
    """chats tablosunu, log.chat_id sütununu, indeksi ve FTS silme tetikleyicisini hazırlar."""
    db.execute(
        "CREATE TABLE IF NOT EXISTS chats ("
        "id TEXT PRIMARY KEY, title TEXT NOT NULL, created_ts TEXT NOT NULL, updated_ts TEXT NOT NULL)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, ts TEXT, role TEXT, text TEXT, rating INTEGER)"
    )
    cols = {row[1] for row in db.execute("PRAGMA table_info(log)").fetchall()}
    if "chat_id" not in cols:
        db.execute("ALTER TABLE log ADD COLUMN chat_id TEXT")
    db.execute("CREATE INDEX IF NOT EXISTS idx_log_chat_id ON log(chat_id, id)")
    _ensure_log_ad_trigger(db)
    db.commit()
    return backfill_chats(db)


def backfill_chats(db) -> int:
    """chat_id alanı boş eski log satırlarını zaman boşluğuna göre sohbetlere gruplar."""
    rows = db.execute(
        "SELECT id, ts, role, text FROM log WHERE chat_id IS NULL ORDER BY id ASC"
    ).fetchall()
    if not rows:
        return 0

    groups = []
    grp = []
    prev_dt = None
    for row in rows:
        _, ts, _, _ = row
        cur_dt = None
        if ts:
            try:
                cur_dt = datetime.fromisoformat(str(ts))
            except ValueError:
                cur_dt = None
        if grp:
            split_gap = False
            if cur_dt is not None and prev_dt is not None:
                try:
                    split_gap = (cur_dt - prev_dt).total_seconds() > LEGACY_GAP_SEC
                except TypeError:
                    split_gap = False
            if len(grp) >= 60 or split_gap:
                groups.append(grp)
                grp = []
        grp.append(row)
        prev_dt = cur_dt
    if grp:
        groups.append(grp)

    chat_inserts = []
    log_updates = []
    for g in groups:
        cid = f"legacy-{g[0][0]}"
        created_ts = g[0][1] or ""
        updated_ts = g[-1][1] or created_ts
        first_user_text = next((r[3] for r in g if r[2] == "user"), g[0][3])
        title = make_title(first_user_text, created_ts)
        chat_inserts.append((cid, title, created_ts, updated_ts))
        for r in g:
            log_updates.append((cid, r[0]))

    db.executemany(
        "INSERT OR IGNORE INTO chats (id, title, created_ts, updated_ts) VALUES (?, ?, ?, ?)",
        chat_inserts,
    )
    db.executemany("UPDATE log SET chat_id=? WHERE id=?", log_updates)
    db.commit()
    return len(groups)


def create_chat(db, title: str = "", ts: str | None = None) -> dict:
    """Yeni bir sohbet kaydı oluşturur ve meta verisini döndürür."""
    cid = uuid.uuid4().hex[:12]
    now = ts or datetime.now().isoformat()
    clean_title = make_title(title, now)
    db.execute(
        "INSERT INTO chats (id, title, created_ts, updated_ts) VALUES (?, ?, ?, ?)",
        (cid, clean_title, now, now),
    )
    db.commit()
    return {"id": cid, "title": clean_title, "created_ts": now, "updated_ts": now}


def touch_chat(db, chat_id: str, ts: str | None = None) -> None:
    """Sohbetin son güncellenme zamanını günceller."""
    if not chat_id:
        return
    now = ts or datetime.now().isoformat()
    db.execute("UPDATE chats SET updated_ts=? WHERE id=?", (now, chat_id))
    db.commit()


def list_chats(db, query: str = "", limit: int = 50) -> list[dict]:
    """Sohbetleri güncellenme sırasına göre listeler; varsa Türkçe-uyumlu arama yapar."""
    lim = max(0, int(limit))
    if lim == 0:
        return []
    q = _fold_tr(str(query or "").strip())
    sql = (
        "SELECT c.id, c.title, c.created_ts, c.updated_ts, "
        "COUNT(CASE WHEN l.role IN ('user', 'assistant') THEN 1 END) AS cnt, "
        "(SELECT l2.text FROM log l2 "
        " WHERE l2.chat_id = c.id AND l2.role IN ('user', 'assistant') "
        " ORDER BY l2.id DESC LIMIT 1) AS last_text "
        "FROM chats c "
        "LEFT JOIN log l ON l.chat_id = c.id "
        "GROUP BY c.id "
        "ORDER BY c.updated_ts DESC, c.rowid DESC"
    )
    rows = db.execute(sql + (" LIMIT ?" if not q else ""), (lim,) if not q else ()).fetchall()
    out = []
    for cid, title, created_ts, updated_ts, cnt, last_text in rows:
        if q and q not in _fold_tr(title or ""):
            if not any(
                q in _fold_tr(text or "")
                for (text,) in db.execute("SELECT text FROM log WHERE chat_id=?", (cid,))
            ):
                continue
        out.append(
            {
                "id": cid,
                "title": title,
                "created_ts": created_ts,
                "updated_ts": updated_ts,
                "count": cnt,
                "preview": _collapse_clip(last_text, 90),
            }
        )
        if len(out) >= lim:
            break
    return out


def load_chat(db, chat_id: str, limit: int = 120) -> dict | None:
    """Belirtilen sohbeti ve son mesajlarını kronolojik sırada yükler."""
    row = db.execute(
        "SELECT id, title, created_ts, updated_ts FROM chats WHERE id=?", (chat_id,)
    ).fetchone()
    if not row:
        return None
    lim = max(0, int(limit))
    msg_rows = db.execute(
        "SELECT role, text, ts FROM log "
        "WHERE chat_id=? AND role IN ('user', 'assistant') "
        "ORDER BY id DESC LIMIT ?",
        (chat_id, lim),
    ).fetchall()
    msg_rows.reverse()
    return {
        "id": row[0],
        "title": row[1],
        "created_ts": row[2],
        "updated_ts": row[3],
        "messages": [{"role": r, "text": t, "ts": ts} for r, t, ts in msg_rows],
    }


def rename_chat(db, chat_id: str, title: str) -> bool:
    """Sohbet başlığını günceller."""
    clean = " ".join(str(title or "").split())[:100].strip()
    if not clean:
        return False
    cur = db.execute("UPDATE chats SET title=? WHERE id=?", (clean, chat_id))
    db.commit()
    return cur.rowcount > 0


def delete_chat(db, chat_id: str) -> bool:
    """Sohbeti ve ilişkili log satırlarını (FTS5 dahil) siler."""
    exists = db.execute("SELECT 1 FROM chats WHERE id=?", (chat_id,)).fetchone()
    if not exists:
        return False
    _ensure_log_ad_trigger(db)
    db.execute("DELETE FROM log WHERE chat_id=?", (chat_id,))
    db.execute("DELETE FROM chats WHERE id=?", (chat_id,))
    db.commit()
    return True

