"""Hafıza ekranı API'leri, geri bildirim (feedback.py) ve arayüz (ui/index.html) kontrolleri. Geçici FRIDAY_DB; gerçek
memory.db'ye dokunulmaz.

& $PY -m unittest eval.test_ux_ui_memory_feedback   (ya da discover -s eval)
"""
import http.client
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(HERE))
_TMP = tempfile.mkdtemp(prefix="friday_ux_ui_")

import feedback  # noqa: E402
import memview  # noqa: E402
import ui  # noqa: E402

_POPEN = subprocess.Popen  # run.install_guards() sonradan subprocess.run'ı yasaklar; keşifte asıl işlevi sakla

HTML = (BASE / "ui" / "index.html").read_text(encoding="utf-8")


class Base(unittest.TestCase):
    def setUp(self):
        self.db = os.path.join(tempfile.mkdtemp(prefix="friday_ux_db_", dir=_TMP), "t.db")
        self._env = mock.patch.dict(os.environ, {"FRIDAY_DB": self.db})
        self._env.start()
        self.assertNotEqual(Path(feedback.db_path()).resolve(), (BASE / "memory.db").resolve())

    def tearDown(self):
        self._env.stop()

    def sql(self, q, *a):
        c = sqlite3.connect(self.db)
        try:
            r = c.execute(q, a).fetchall()
            c.commit()
            return r
        finally:
            c.close()


class TestFeedback(Base):
    def test_add_list_validation(self):
        i = feedback.add("selam", "merhaba", -1, "yanlıştı  ")
        feedback.add("x", "y", 1)
        rows = feedback.list_feedback(-1)
        self.assertEqual([(r["id"], r["user_text"], r["reply"], r["rating"], r["comment"]) for r in rows],
                         [(i, "selam", "merhaba", -1, "yanlıştı")])
        self.assertEqual(len(feedback.list_feedback()), 2)
        for bad in (0, 2, True, "1", None):
            with self.assertRaises(ValueError):
                feedback.add("a", "b", bad)
        with self.assertRaises(ValueError):
            feedback.add("a", "  ", 1)

    def test_mirrors_rating_to_log(self):
        self.sql("CREATE TABLE log (id INTEGER PRIMARY KEY, ts TEXT, role TEXT, text TEXT, rating INTEGER)")
        self.sql("INSERT INTO log (ts, role, text) VALUES ('t','user','soru'), ('t','assistant','cevap')")
        feedback.add("soru", "cevap", -1)
        self.assertEqual(self.sql("SELECT rating FROM log WHERE role='assistant'"), [(-1,)])

    def test_export_cases_only_thumbs_down_and_idempotent(self):
        feedback.add("Spotify'da duman aç", "Tamam, açtım.", -1, "açmadı")
        feedback.add("merhaba", "selam", 1)
        out = Path(_TMP) / "cases_feedback.json"
        out.unlink(missing_ok=True)
        r = feedback.export_cases(out)
        self.assertEqual((r["added"], r["total"]), (1, 1))
        data = json.loads(out.read_text(encoding="utf-8"))
        c = data["cases"][0]
        self.assertEqual(c["turns"], ["Spotify'da duman aç"])
        self.assertEqual(c["source"]["kind"], "negative_rating")
        self.assertIn("geri bildirim #", c["source"]["ref"])
        self.assertEqual(c["status"], "active")  # "yaptım" iddiası var -> etkin
        self.assertEqual(feedback.export_cases(out)["added"], 0)
        import harvest
        self.assertEqual(len(harvest.load_cases(out)), 1)

    def test_gitignored(self):
        self.assertIn("eval/cases_feedback.json", (BASE / ".gitignore").read_text(encoding="utf-8").splitlines())


class TestMemview(Base):
    def test_facts_edit_delete(self):
        self.sql("CREATE TABLE facts (id INTEGER PRIMARY KEY, ts TEXT, text TEXT, source TEXT)")
        self.sql("INSERT INTO facts (ts, text, source) VALUES ('2026-01-01T10:00','Kahveyi sever','@overhear'),"
                 "('2026-01-02T10:00','Adı Buğra', NULL)")
        fs = memview.facts()
        self.assertEqual([f["text"] for f in fs], ["Adı Buğra", "Kahveyi sever"])
        self.assertIsNone(memview.update_fact(fs[0]["id"], "  Adı   Bugra "))
        self.assertEqual(memview.facts()[0]["text"], "Adı Bugra")
        self.assertIsNotNone(memview.update_fact(fs[0]["id"], "  "))
        self.assertIsNone(memview.delete_fact(fs[0]["id"]))
        self.assertIsNotNone(memview.delete_fact(fs[0]["id"]))
        self.assertEqual(len(memview.facts()), 1)

    def test_timeline_merges_sources(self):
        self.sql("CREATE TABLE chats (id TEXT PRIMARY KEY, title TEXT NOT NULL, created_ts TEXT NOT NULL, updated_ts TEXT NOT NULL)")
        self.sql("INSERT INTO chats VALUES ('c1','Bütçe konuşması','2026-02-01T09:00:00','2026-02-01T09:30:00')")
        fake_wf = mock.MagicMock()
        fake_wf.list_invoices_data.return_value = [{"customer": "Acme", "total": "120.00", "currency": "TRY",
                                                    "approved_ts": "2026-02-02T10:00:00"}]
        fake_wf.recent_audit.return_value = [{"ts": "2026-02-03T08:00:00", "summary": "Fatura onaylandı", "category": "invoice",
                                              "status": "ok", "action": "approve"}]
        with mock.patch.dict(sys.modules, {"workflows": fake_wf}):
            tl = memview.timeline()
        self.assertEqual([e["kind"] for e in tl], ["audit", "invoice", "chat"])
        self.assertEqual(tl[1]["title"], "Fatura: Acme")
        fake_wf.list_invoices_data.assert_called_with("approved", 15)


class TestApi(Base):
    def setUp(self):
        super().setUp()
        self.sql("CREATE TABLE facts (id INTEGER PRIMARY KEY, ts TEXT, text TEXT, source TEXT)")
        self.sql("INSERT INTO facts (ts, text, source) VALUES ('2026-01-01T10:00','Çay sever',NULL)")
        ui.handlers.clear()
        ui.start(ports=[0])
        self.port, self.token = ui._port, ui._token

    def tearDown(self):
        ui.stop()
        super().tearDown()

    def call(self, method, path, body=None, token=True):
        h = {"Host": f"127.0.0.1:{self.port}"}
        if method == "POST" and token:
            h["X-Friday-Token"] = self.token
            h["Content-Type"] = "application/json"
        if token and method == "GET":
            path += ("&" if "?" in path else "?") + "t=" + self.token
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            c.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
            r = c.getresponse()
            data = r.read()
            return r.status, json.loads(data) if data[:1] == b"{" else data
        finally:
            c.close()

    def test_auth_required(self):
        self.assertEqual(self.call("GET", "/api/memory", token=False)[0], 403)
        for p in ("/api/memory/update", "/api/memory/delete", "/api/feedback"):
            self.assertEqual(self.call("POST", p, {"id": 1}, token=False)[0], 403, p)
        self.assertEqual(len(memview.facts()), 1)

    def test_memory_roundtrip(self):
        st, d = self.call("GET", "/api/memory")
        self.assertEqual(st, 200)
        self.assertEqual(d["facts"][0]["text"], "Çay sever")
        fid = d["facts"][0]["id"]
        self.assertEqual(self.call("POST", "/api/memory/update", {"id": fid, "text": "Kahve sever"})[0], 200)
        self.assertEqual(self.sql("SELECT text FROM facts"), [("Kahve sever",)])
        self.assertEqual(self.call("POST", "/api/memory/update", {"id": fid, "text": " "})[0], 400)
        self.assertEqual(self.call("POST", "/api/memory/update", {"id": "1", "text": "x"})[0], 400)
        self.assertEqual(self.call("POST", "/api/memory/delete", {"id": fid + 99})[0], 404)
        self.assertEqual(self.call("POST", "/api/memory/delete", {"id": fid})[0], 200)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM facts"), [(0,)])

    def test_feedback_endpoint(self):
        st, d = self.call("POST", "/api/feedback", {"user_text": "a", "reply": "b", "rating": -1, "comment": "kötü"})
        self.assertEqual(st, 200)
        self.assertEqual(self.sql("SELECT user_text, reply, rating, comment FROM feedback"), [("a", "b", -1, "kötü")])
        self.assertEqual(self.call("POST", "/api/feedback", {"user_text": "a", "reply": "b", "rating": 5})[0], 400)
        self.assertEqual(self.call("POST", "/api/feedback", {"reply": "", "rating": 1})[0], 400)


class TestPage(unittest.TestCase):
    def test_script_syntax(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node yok")
        for i, js in enumerate(re.findall(r"<script>(.*?)</script>", HTML, re.S)):
            f = Path(_TMP) / f"s{i}.js"
            f.write_text(js, encoding="utf-8")
            pr = _POPEN([node, "--check", str(f)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            _, err = pr.communicate(timeout=60)
            self.assertEqual(pr.returncode, 0, err)

    def test_wiring(self):
        m = re.search(r"\['history',.*?\]\.forEach", HTML, re.S)
        self.assertIn("'turn_issue'", m.group(0))
        for needle in ("case 'turn_issue':", "Tekrar dene", "/api/feedback", "/api/memory", 'id="sugg"', 'id="modeBtn"',
                       'id="fontBtn"', "friday.mode", "friday.fontScale", 'data-tab="mem"', "Fatura hazırla", "Bugünkü özetim",
                       "Belge yükle", "Müzik aç", "(b.kind === 'live') - (a.kind === 'live')"):
            self.assertIn(needle, HTML, needle)

    def test_effort_labels_plain_turkish_values_kept(self):
        for lv in ("low", "medium", "high", "xhigh", "ultra"):
            self.assertIn(f'data-effort="{lv}"', HTML)
            self.assertIn(f'data-hubeffort="{lv}"', HTML)
        for name in ("Hızlı", "Dengeli", "Dikkatli", "En dikkatli"):
            self.assertIn(f">{name}<", HTML)
        self.assertNotRegex(HTML, r'class="ef-name">(Low|Medium|High|XHigh|Ultra)<')


if __name__ == "__main__":
    unittest.main()
