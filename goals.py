"""Hedef koçu: goals + progress tabloları, goal_add/goal_log/goal_status araçları. Boşta işleri hedef önerir ve
sabah özetine tek koçluk satırı yazar (sadece FRIDAY'in kendi arayüzü; dışarıya bildirim yok)."""
import contextlib
import math
import os
import re
import sqlite3
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path


def _tr_casefold(text: str) -> str:
    return (
        unicodedata.normalize("NFC", str(text or ""))
        .replace("İ", "i")
        .replace("I", "ı")
        .casefold()
        .replace("i\u0307", "i")
    )


def db_path():
    return os.environ.get("FRIDAY_DB", str(Path(__file__).parent / "memory.db"))


def _db():
    db = sqlite3.connect(db_path(), timeout=10)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS goals (id INTEGER PRIMARY KEY, title TEXT, why TEXT, target_date TEXT, metric TEXT,
                                          status TEXT DEFAULT 'active');
        CREATE TABLE IF NOT EXISTS progress (goal_id INTEGER, ts TEXT, value REAL, note TEXT);
        CREATE TABLE IF NOT EXISTS goal_suggested (title TEXT PRIMARY KEY, ts TEXT);
    """)
    return db


def _find(db, goal):
    goal = str(goal or "").strip()
    if not goal:
        return None
    if goal.isdigit():
        return db.execute("SELECT id, title FROM goals WHERE id=? AND status='active'", (int(goal),)).fetchone()
    needle = _tr_casefold(goal)
    rows = db.execute("SELECT id, title FROM goals WHERE status='active' ORDER BY id DESC").fetchall()
    for gid, title in rows:
        if needle in _tr_casefold(title):
            return (gid, title)
    return None


def goal_add(title: str, target_date: str = "", metric: str = "", why: str = "") -> str:
    title = (title or "").strip()
    if not title:
        return "Hata: hedef adı boş."
    with contextlib.closing(_db()) as db:
        cur = db.execute("INSERT INTO goals (title, why, target_date, metric) VALUES (?,?,?,?)",
                         (title, why, target_date, metric))
        db.execute("INSERT OR IGNORE INTO goal_suggested VALUES (?,?)", (_tr_casefold(title), datetime.now().isoformat()))
        db.commit()
        last_id = cur.lastrowid
    return f"Hedef eklendi (#{last_id}): {title}" + (f", hedef tarih {target_date}" if target_date else "")


def goal_log(goal: str, value: float = 1, note: str = "") -> str:
    try:
        value = float(value)
    except (TypeError, ValueError):
        value = 1.0
    if not math.isfinite(value):
        return "Hata: geçerli bir sayısal ilerleme değeri girin."
    with contextlib.closing(_db()) as db:
        g = _find(db, goal)
        if not g:
            return f"Hata: '{goal}' adında aktif hedef yok."
        db.execute("INSERT INTO progress VALUES (?,?,?,?)",
                   (g[0], datetime.now().isoformat(timespec="seconds"), value, note))
        db.commit()
        g_title = g[1]
    return f"Kaydedildi: {g_title} +{value:g}" + (f" ({note})" if note else "")


def stats(db, gid, today=None):
    today = today or date.today()
    days = {datetime.fromisoformat(t).date() for (t,) in db.execute("SELECT ts FROM progress WHERE goal_id=?", (gid,))}
    total = db.execute("SELECT COALESCE(SUM(value),0) FROM progress WHERE goal_id=?", (gid,)).fetchone()[0]
    streak, d = 0, today if today in days else today - timedelta(days=1)
    while d in days:
        streak, d = streak + 1, d - timedelta(days=1)
    since = (today - max(days)).days if days else None
    return {"total": total, "streak": streak, "since": since}


def goal_status(goal: str = "") -> str:
    with contextlib.closing(_db()) as db:
        rows = [_find(db, goal)] if goal else db.execute("SELECT id, title FROM goals WHERE status='active'").fetchall()
        rows = [r for r in rows if r]
        if not rows:
            return "Aktif hedef yok." if not goal else f"'{goal}' adında hedef yok."
        out = []
        for gid, title in rows:
            tgt, metric = db.execute("SELECT target_date, metric FROM goals WHERE id=?", (gid,)).fetchone()
            s = stats(db, gid)
            last = "hiç kayıt yok" if s["since"] is None else ("bugün" if s["since"] == 0 else f"{s['since']} gün önce")
            out.append(f"#{gid} {title}" + (f" (hedef {tgt})" if tgt else "")
                       + f": toplam {s['total']:g} {metric or ''}".rstrip()
                       + f", seri {s['streak']} gün, son kayıt {last}")
        return "\n".join(out)


def coach_line(today=None):
    """Sabah özeti için tek kısa koçluk satırı; en uzun süredir ihmal edilen aktif hedefe odaklanır. Hedef yoksa None."""
    with contextlib.closing(_db()) as db:
        best = None
        for gid, title in db.execute("SELECT id, title FROM goals WHERE status='active'").fetchall():
            s = stats(db, gid, today)
            gap = 10 ** 6 if s["since"] is None else s["since"]
            if best is None or gap > best[0]:
                best = (gap, title, s)
    if not best:
        return None
    gap, title, s = best
    if s["since"] is None:
        return f"'{title}' hedefine henüz başlamadın; bugün küçük bir adım atalım mı?"
    if gap >= 2:
        return f"{gap} gündür {title} için kayıt yok, bugün 1 saat ayıralım mı?"
    return f"{title}: {s['streak']} günlük seri, böyle devam!"


SUGGEST = ("Kullanıcı bilgilerinden, kullanıcının açıkça bahsettiği uzun vadeli hedefleri (sınav, proje, alışkanlık) "
           "çıkar. Her satıra bir tane: 'Başlık | hedef tarih'. Yoksa 'YOK' yaz. En çok 2.")


def suggest(brain_fn, limit=2):
    """Facts'ten hedef önerir; önerilmiş/eklenmiş olanları atlar. Dönüş: sabah özeti metinleri (hedef YAZMAZ)."""
    with contextlib.closing(_db()) as db:
        try:
            facts = [t for (t,) in db.execute("SELECT text FROM facts ORDER BY id DESC LIMIT 60")]
        except sqlite3.OperationalError:
            facts = []
        if not facts:
            return []
        text = brain_fn([{"role": "system", "content": SUGGEST}, {"role": "user", "content": "\n".join(facts)[:3000]}])
        seen_suggested = {_tr_casefold(r[0]) for r in db.execute("SELECT title FROM goal_suggested")}
        seen_goals = {_tr_casefold(r[0]) for r in db.execute("SELECT title FROM goals")}
        out = []
        for line in re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).splitlines():
            title, _, tgt = line.strip(" -•*").partition("|")
            title, tgt = title.strip(), tgt.strip()
            if not title or title.upper() == "YOK" or len(out) >= limit:
                continue
            cf = _tr_casefold(title)
            if cf in seen_suggested or cf in seen_goals:
                continue
            seen_suggested.add(cf)
            db.execute("INSERT OR IGNORE INTO goal_suggested VALUES (?,?)", (cf, datetime.now().isoformat()))
            out.append(f"Hedef önerisi: {title}" + (f" ({tgt})" if tgt else "") + ". Hedef olarak ekleyeyim mi?")
        db.commit()
        return out


TOOLS = {"goal_add": goal_add, "goal_log": goal_log, "goal_status": goal_status}
_S = {"type": "string"}
TOOL_SPECS = [
    {"type": "function", "function": {"name": "goal_add",
     "description": "Hedef ekle (sadece kullanıcı onaylarsa)",
     "parameters": {"type": "object", "properties": {"title": _S, "target_date": _S, "metric": _S},
                    "required": ["title"]}}},
    {"type": "function", "function": {"name": "goal_log", "description": "Hedefe ilerleme kaydet",
     "parameters": {"type": "object", "properties": {"goal": _S, "value": {"type": "number"}, "note": _S},
                    "required": ["goal"]}}},
    {"type": "function", "function": {"name": "goal_status", "description": "Hedef durumu",
     "parameters": {"type": "object", "properties": {"goal": _S}}}},
]
