import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import worldmodel  # noqa: E402


class TestWorldModel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("FRIDAY_DB")
        os.environ["FRIDAY_DB"] = str(Path(self.tmp.name) / "m.db")
        db = sqlite3.connect(os.environ["FRIDAY_DB"])
        db.execute("CREATE TABLE facts (id INTEGER PRIMARY KEY, ts TEXT, text TEXT, source TEXT)")
        db.execute("CREATE TABLE episodes (id INTEGER PRIMARY KEY, ts TEXT, summary TEXT)")
        db.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, start TEXT, title TEXT, note TEXT)")
        db.execute("INSERT INTO facts (text) VALUES ('Mert kullanıcının arkadaşı, cuma 21:00 halı saha')")
        db.execute("INSERT INTO episodes (summary) VALUES ('Kullanıcı ŞENOL ile proje konuştu')")
        soon = (datetime.now() + timedelta(days=2)).isoformat(timespec="minutes")
        db.execute("INSERT INTO events (start, title) VALUES (?, 'Mert ile halı saha')", (soon,))
        db.commit()
        db.close()
        self.calls = 0

    def tearDown(self):
        if self.old is None:
            os.environ.pop("FRIDAY_DB", None)
        else:
            os.environ["FRIDAY_DB"] = self.old
        self.tmp.cleanup()

    def brain(self, messages):
        self.calls += 1
        text = messages[-1]["content"]
        if "Mert" in text:
            return "```json\n" + json.dumps({
                "entities": [{"name": "Mert", "kind": "person", "attrs": {"rol": "arkadaş"}}],
                "relations": [{"src": "Kullanıcı", "rel": "arkadaşı", "dst": "Mert"},
                              {"src": "Mert", "rel": "halı saha", "dst": "Cuma 21:00"}]}, ensure_ascii=False) + "\n```"
        return json.dumps({"entities": [{"name": "Şenol", "kind": "person"}],
                           "relations": [{"src": "şenol", "rel": "proje ortağı", "dst": "Kullanıcı"}]})

    def test_build_and_query(self):
        self.assertEqual(worldmodel.build(self.brain), 2)
        out = worldmodel.who_what("mert")
        self.assertIn("Mert (person)", out)
        self.assertIn("rol=arkadaş", out)
        self.assertIn("halı saha: Cuma 21:00", out)
        self.assertIn("Kullanıcı arkadaşı Mert", out)
        self.assertIn("Yaklaşan:", out)

    def test_dedupe_turkish_names_and_idempotent(self):
        worldmodel.build(self.brain)
        self.assertEqual(worldmodel.build(self.brain), 0)  # işlenenler tekrar işlenmez
        self.assertEqual(self.calls, 2)
        db = sqlite3.connect(os.environ["FRIDAY_DB"])
        self.assertEqual(db.execute("SELECT COUNT(*) FROM entities WHERE norm='senol'").fetchone()[0], 1)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM entities WHERE norm='kullanici'").fetchone()[0], 1)
        db.close()
        self.assertIn("Şenol", worldmodel.who_what("SENOL"))

    def test_bad_json_and_unknown(self):
        self.assertEqual(worldmodel.build(lambda m: "bilmiyorum"), 2)
        self.assertIn("kayıt yok", worldmodel.who_what("Ayşe"))

    def test_json_trailing_braces_and_apply_guards_and_done_reminders(self):
        parsed = worldmodel._json('{"entities":[{"name":"Ali","kind":"person"}],"relations":[]} ekstra {not json}')
        self.assertEqual(parsed["entities"][0]["name"], "Ali")
        db = sqlite3.connect(os.environ["FRIDAY_DB"])
        db.execute("CREATE TABLE reminders (id INTEGER PRIMARY KEY, due TEXT, text TEXT, done INTEGER DEFAULT 0)")
        soon = (datetime.now() + timedelta(days=1)).isoformat(timespec="minutes")
        db.execute("INSERT INTO reminders (due, text, done) VALUES (?, 'Ali arama', 1)", (soon,))
        db.commit()
        db.close()
        worldmodel.build(lambda m: json.dumps({
            "entities": [{"name": "Ali", "kind": "thing"}],
            "relations": [{"src": "Ali", "rel": "tanıdığı", "dst": "Kullanıcı"}, {"src": None, "rel": "x", "dst": "y"}],
        }))
        out = worldmodel.who_what("Ali")
        self.assertNotIn("Ali arama", out)
        db = sqlite3.connect(os.environ["FRIDAY_DB"])
        kind = db.execute("SELECT kind FROM entities WHERE norm='kullanici'").fetchone()[0]
        db.close()
        self.assertEqual(kind, "person")


if __name__ == "__main__":
    unittest.main()
