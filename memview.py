"""'FRIDAY benim hakkımda ne biliyor?' ekranının verisi: kayıtlı bilgiler (facts), son özetler ve etkinlik zaman çizgisi.

Veritabanı yolu FRIDAY_DB (yoksa memory.db) ve her çağrıda okunur. Zaman çizgisi: geçmiş sohbetler (chats), onaylı
faturalar (workflows.list_invoices_data) ve denetim kaydı (workflows.recent_audit). Bilgiler düzenlenebilir/silinebilir.
"""
import contextlib
import os
import sqlite3
from pathlib import Path

BASE = Path(__file__).resolve().parent
MAX_FACT = 500


def db_path():
    return os.environ.get("FRIDAY_DB", str(BASE / "memory.db"))


def _db():
    db = sqlite3.connect(db_path(), timeout=10)
    db.execute("PRAGMA busy_timeout=5000")
    db.execute("CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, ts TEXT, text TEXT, source TEXT)")
    if "source" not in {r[1] for r in db.execute("PRAGMA table_info(facts)")}:
        db.execute("ALTER TABLE facts ADD COLUMN source TEXT")
    return db


def _has(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def facts(limit=500):
    with contextlib.closing(_db()) as db:
        rows = db.execute("SELECT id, ts, text, source FROM facts ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    return [{"id": i, "ts": ts or "", "text": t or "", "source": s or ""} for i, ts, t, s in rows]


def episodes(limit=20):
    with contextlib.closing(_db()) as db:
        if not _has(db, "episodes"):
            return []
        rows = db.execute("SELECT id, ts, summary FROM episodes ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    return [{"id": i, "ts": ts or "", "text": s or ""} for i, ts, s in rows]


def timeline(limit=40):
    """Son etkinlikler, yeniden eskiye: [{"ts", "kind": chat|invoice|audit, "title", "detail"}]."""
    out = []
    with contextlib.closing(_db()) as db:
        if _has(db, "chats"):
            for cid, title, ts in db.execute("SELECT id, title, updated_ts FROM chats ORDER BY updated_ts DESC LIMIT 15"):
                out.append({"ts": ts or "", "kind": "chat", "title": title or "Sohbet", "detail": "", "ref": cid})
    try:
        import workflows
        for inv in workflows.list_invoices_data("approved", 15):
            out.append({"ts": inv.get("approved_ts") or inv.get("ts") or "", "kind": "invoice",
                        "title": f"Fatura: {inv.get('customer') or '?'}",
                        "detail": f"{inv.get('total', '')} {inv.get('currency', '')}".strip()})
        for a in workflows.recent_audit(15):
            out.append({"ts": a.get("ts") or "", "kind": "audit",
                        "title": str(a.get("summary") or a.get("action") or "")[:160],
                        "detail": f"{a.get('category', '')} · {a.get('status', '')}".strip(" ·")})
    except Exception:  # noqa: BLE001 - zaman çizgisi yardımcıdır; bir kaynak bozuksa ekran yine açılır
        pass
    out.sort(key=lambda e: str(e["ts"]), reverse=True)
    return out[:int(limit)]


def snapshot():
    return {"facts": facts(), "episodes": episodes(), "timeline": timeline()}


def update_fact(fact_id, text):
    """Bilgiyi günceller. Dönüş: None = tamam, metin = hata."""
    text = " ".join(str(text or "").split())
    if not text:
        return "Bilgi metni boş olamaz."
    with contextlib.closing(_db()) as db:
        cur = db.execute("UPDATE facts SET text=? WHERE id=?", (text[:MAX_FACT], int(fact_id)))
        db.commit()
        return None if cur.rowcount else "Bu bilgi bulunamadı."


def delete_fact(fact_id):
    with contextlib.closing(_db()) as db:
        cur = db.execute("DELETE FROM facts WHERE id=?", (int(fact_id),))
        db.commit()
        return None if cur.rowcount else "Bu bilgi bulunamadı."
