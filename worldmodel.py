"""Dünya modeli: memory.db içinde küçük bir bilgi grafiği (kişiler, projeler, hedefler, yerler...).
Boşta işi (idle 'world') facts ve episode özetlerinden beyinle varlık/ilişki çıkarır; who_what(query) sorgular."""
import json
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path

KINDS = {"person", "project", "goal", "place", "org", "event", "thing"}
TR = str.maketrans("çğıöşüÇĞİÖŞÜI", "cgiosucgiosui")


def db_path():
    return os.environ.get("FRIDAY_DB", str(Path(__file__).parent / "memory.db"))


def _db():
    db = sqlite3.connect(db_path(), timeout=10)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS entities (id INTEGER PRIMARY KEY, kind TEXT, name TEXT, norm TEXT UNIQUE,
                                             attrs TEXT DEFAULT '{}', updated TEXT);
        CREATE TABLE IF NOT EXISTS relations (src INTEGER, rel TEXT, dst INTEGER, ts TEXT, source TEXT,
                                              UNIQUE(src, rel, dst));
        CREATE TABLE IF NOT EXISTS wm_seen (kind TEXT, ref INTEGER, PRIMARY KEY(kind, ref));
    """)
    return db


def norm(name):
    return re.sub(r"\s+", " ", (name or "").translate(TR).lower()).strip(" .,'\"")


def _now():
    return datetime.now().isoformat(timespec="seconds")


def upsert(db, name, kind="thing", attrs=None):
    n = norm(name)
    if not n:
        return None
    kind = kind if kind in KINDS else "thing"
    row = db.execute("SELECT id, attrs, kind FROM entities WHERE norm=?", (n,)).fetchone()
    if row:
        a = json.loads(row[1] or "{}")
        a.update(attrs or {})
        new_kind = kind if (row[2] == "thing" and kind != "thing") else row[2]
        db.execute("UPDATE entities SET kind=?, attrs=?, updated=? WHERE id=?",
                   (new_kind, json.dumps(a, ensure_ascii=False), _now(), row[0]))
        return row[0]
    cur = db.execute("INSERT INTO entities (kind, name, norm, attrs, updated) VALUES (?,?,?,?,?)",
                     (kind, name.strip(), n, json.dumps(attrs or {}, ensure_ascii=False), _now()))
    return cur.lastrowid


def relate(db, src, rel, dst, source=""):
    if src and dst and rel and src != dst:
        db.execute("INSERT OR IGNORE INTO relations (src, rel, dst, ts, source) VALUES (?,?,?,?,?)",
                   (src, rel.strip(), dst, _now(), source))


PROMPT = ("Metinden varlıkları ve ilişkileri çıkar. SADECE JSON ver: "
          '{"entities":[{"name":"Mert","kind":"person","attrs":{"rol":"arkadaş"}}],'
          '"relations":[{"src":"Kullanıcı","rel":"arkadaşı","dst":"Mert"},'
          '{"src":"Mert","rel":"halı saha","dst":"Cuma 21:00"}]}. '
          "kind: person|project|goal|place|org|event|thing. Kullanıcının kendisi için 'Kullanıcı' yaz. Uydurma.")


def _json(text):
    clean = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    dec = json.JSONDecoder()
    idx = 0
    while True:
        pos = clean.find("{", idx)
        if pos < 0:
            return {}
        try:
            data, _ = dec.raw_decode(clean, pos)
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
        idx = pos + 1


def apply(db, data, source=""):
    ids = {}
    for e in data.get("entities") or []:
        if isinstance(e, dict) and e.get("name"):
            ids[norm(str(e["name"]))] = upsert(db, str(e["name"]), e.get("kind", "thing"),
                                               e.get("attrs") if isinstance(e.get("attrs"), dict) else {})
    for r in data.get("relations") or []:
        if not isinstance(r, dict):
            continue
        s_raw, rel_raw, d_raw = r.get("src"), r.get("rel"), r.get("dst")
        if not s_raw or not rel_raw or not d_raw:
            continue
        s, rel, d = str(s_raw).strip(), str(rel_raw).strip(), str(d_raw).strip()
        if not s or not rel or not d:
            continue
        sid = ids.get(norm(s)) or upsert(db, s, "person" if norm(s) == "kullanici" else "thing")
        did = ids.get(norm(d)) or upsert(db, d, "person" if norm(d) == "kullanici" else "thing")
        relate(db, sid, rel, did, source)


def build(brain_fn, limit=10):
    """Henüz işlenmemiş facts/episodes'u beyne verip grafiğe ekler. Dönüş: işlenen kayıt sayısı."""
    db = _db()
    todo = []
    for kind, sql in (("fact", "SELECT id, text FROM facts"), ("episode", "SELECT id, summary FROM episodes")):
        try:
            rows = db.execute(sql).fetchall()
        except sqlite3.OperationalError:
            continue
        todo += [(kind, i, t) for i, t in rows
                 if t and not db.execute("SELECT 1 FROM wm_seen WHERE kind=? AND ref=?", (kind, i)).fetchone()]
    done = 0
    for kind, i, text in todo[:limit]:
        reply = brain_fn([{"role": "system", "content": PROMPT}, {"role": "user", "content": text[:2000]}])
        apply(db, _json(reply), f"{kind}:{i}")
        db.execute("INSERT OR IGNORE INTO wm_seen VALUES (?,?)", (kind, i))
        db.commit()
        done += 1
    db.close()
    return done


def _upcoming(db, word):
    out = []
    now = datetime.now().isoformat(timespec="minutes")
    for sql in ("SELECT start, title FROM events WHERE start>=? ORDER BY start LIMIT 50",
                "SELECT due, text FROM reminders WHERE due>=? AND done=0 ORDER BY due LIMIT 50"):
        try:
            rows = db.execute(sql, (now,)).fetchall()
        except sqlite3.OperationalError:
            continue
        out += [f"{str(d)[:16].replace('T', ' ')} {t}" for d, t in rows if word in norm(t)]
    return out[:5]


def who_what(query: str) -> str:
    db = _db()
    q = norm(query)
    rows = db.execute("SELECT id, kind, name, attrs FROM entities WHERE norm=?", (q,)).fetchall() or \
        db.execute("SELECT id, kind, name, attrs FROM entities WHERE norm LIKE ? LIMIT 3", (f"%{q}%",)).fetchall()
    if not q or not rows:
        db.close()
        return f"'{query}' hakkında dünya modelinde kayıt yok."
    out = []
    for eid, kind, name, attrs in rows:
        a = json.loads(attrs or "{}")
        lines = [f"{name} ({kind})" + (": " + ", ".join(f"{k}={v}" for k, v in a.items()) if a else "")]
        for rel, other, outgoing in db.execute(
                "SELECT r.rel, e.name, 1 FROM relations r JOIN entities e ON e.id=r.dst WHERE r.src=? UNION ALL "
                "SELECT r.rel, e.name, 0 FROM relations r JOIN entities e ON e.id=r.src WHERE r.dst=?", (eid, eid)):
            lines.append(f"- {rel}: {other}" if outgoing else f"- {other} {rel} {name}")
        dates = _upcoming(db, norm(name))
        if dates:
            lines.append("Yaklaşan: " + "; ".join(dates))
        out.append("\n".join(lines))
    db.close()
    return "\n\n".join(out)


TOOLS = {"who_what": who_what}
TOOL_SPECS = [{"type": "function", "function": {"name": "who_what",
               "description": "Kişi/proje/plan hakkında bilinenler",
               "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}}]
