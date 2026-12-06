"""Cevap geri bildirimi (👍/👎): `feedback` tablosu + 👎'lerden eval vakası.

Arayüzdeki 👍/👎 düğmeleri ui.py üzerinden buraya yazar. Veritabanı yolu FRIDAY_DB (yoksa memory.db) ve her çağrıda
okunur. 👎 kayıtları `export_cases()` ile eval/cases_feedback.json'a, eval/harvest.py'nin ürettiği vaka biçiminde
yazılır (kişisel konuşma içerdiği için .gitignore'dadır); dosya `harvest.load_cases(path)` ile okunabilir.
"""
import contextlib
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
OUT = BASE / "eval" / "cases_feedback.json"
MAX_TEXT = 4000
MAX_COMMENT = 500


def db_path():
    return os.environ.get("FRIDAY_DB", str(BASE / "memory.db"))


def _db():
    db = sqlite3.connect(db_path(), timeout=10)
    db.execute("PRAGMA busy_timeout=5000")
    db.execute("CREATE TABLE IF NOT EXISTS feedback (id INTEGER PRIMARY KEY, ts TEXT, user_text TEXT, reply TEXT, "
               "rating INTEGER, comment TEXT)")
    return db


def add(user_text, reply, rating, comment=""):
    """Geri bildirimi kaydeder. rating: 1 (👍) ya da -1 (👎). Dönüş: kayıt id'si; geçersizse ValueError."""
    if isinstance(rating, bool) or rating not in (1, -1):
        raise ValueError("rating 1 ya da -1 olmalı")
    reply = str(reply or "").strip()[:MAX_TEXT]
    if not reply:
        raise ValueError("cevap metni boş")
    user_text = str(user_text or "").strip()[:MAX_TEXT]
    comment = " ".join(str(comment or "").split())[:MAX_COMMENT]
    with contextlib.closing(_db()) as db:
        cur = db.execute("INSERT INTO feedback (ts, user_text, reply, rating, comment) VALUES (?,?,?,?,?)",
                         (datetime.now().isoformat(timespec="seconds"), user_text, reply, rating, comment))
        _mirror_rating(db, reply, rating)
        db.commit()
        return cur.lastrowid


def _mirror_rating(db, reply, rating):
    """Varsa log tablosundaki aynı cevabın puanını da yazar: longmem.sync_ratings 👎'yi hata defterine aktarır."""
    try:
        row = db.execute("SELECT id FROM log WHERE role='assistant' AND substr(text, 1, 200) = ? ORDER BY id DESC LIMIT 1",
                         (reply[:200],)).fetchone()
        if row:
            db.execute("UPDATE log SET rating=? WHERE id=?", (rating, row[0]))
    except sqlite3.Error:
        pass


def list_feedback(rating=None, limit=100):
    lim = max(1, min(1000, int(limit or 100)))
    sql = "SELECT id, ts, user_text, reply, rating, comment FROM feedback"
    args = []
    if rating in (1, -1):
        sql += " WHERE rating=?"
        args.append(rating)
    with contextlib.closing(_db()) as db:
        rows = db.execute(sql + " ORDER BY id DESC LIMIT ?", (*args, lim)).fetchall()
    return [dict(zip(("id", "ts", "user_text", "reply", "rating", "comment"), r)) for r in rows]


def export_cases(out=None):
    """👎 kayıtlarını eval/cases_feedback.json'a vaka olarak ekler (var olan vakalara dokunmaz).
    Dönüş: {"total", "added", "path"}."""
    ev = str(BASE / "eval")
    if ev not in sys.path:
        sys.path.insert(0, ev)
    import harvest
    out = Path(out or OUT)
    rows = [{"kind": "negative_rating", "user": r["user_text"], "reply": r["reply"], "tool": "",
             "detail": f"feedback:{r['id']}" + (f" {r['comment']}" if r["comment"] else ""), "ts": r["ts"],
             "ref": f"geri bildirim #{r['id']}"} for r in reversed(list_feedback(-1, 1000))]
    cases, added = harvest.merge(harvest.read_file(out), harvest.build(rows))
    if added:
        out.write_text(json.dumps({"version": 1, "updated": datetime.now().isoformat(timespec="seconds"),
                                   "cases": cases}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {"total": len(cases), "added": added, "path": str(out)}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    r = export_cases()
    print(f"{r['added']} yeni vaka eklendi ({r['total']} toplam): {r['path']}")
