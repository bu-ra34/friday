"""idle.py (boş zaman beyni) testleri. Gerçek beyin, araç, kamera, mikrofon yok; FRIDAY_DB ve klasörler geçici.

& $PY -m unittest discover -s eval -p "test_*.py"
"""
import http.client
import http.server
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(BASE))
os.environ.setdefault("FRIDAY_DB", os.path.join(tempfile.mkdtemp(prefix="friday_idle_test_"), "test.db"))

import idle  # noqa: E402

FORBIDDEN = ("spotify_play", "spotify_pause", "send_mail", "google_add_event", "run_shell", "run_python")


def boom(*a, **k):
    raise AssertionError("yan etkili araç çağrılmamalı")


class IdleTest(unittest.TestCase):
    def setUp(self):
        assert Path(os.environ["FRIDAY_DB"]).resolve() != (BASE / "memory.db").resolve()
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_idle_"))
        idle._db = None
        self.old_db = os.environ["FRIDAY_DB"]
        os.environ["FRIDAY_DB"] = str(self.tmp / "t.db")
        self.events = []
        self.patches = [mock.patch.object(idle, "PROPOSALS_DIR", self.tmp / "proposals"),
                        mock.patch.object(idle, "CANDIDATES_DIR", self.tmp / "candidates"),
                        mock.patch.object(idle, "HARVEST_OUT", self.tmp / "cases_auto.json"),
                        mock.patch.object(idle, "emit", self.events.append),
                        mock.patch.object(idle, "last_input", time.time() - 3600),
                        mock.patch.object(idle, "busy", lambda: False),
                        mock.patch.object(idle, "say", None), mock.patch.object(idle, "at_screen", None),
                        mock.patch.object(idle, "longmem", None), mock.patch.object(idle, "tools", {}),
                        mock.patch.object(idle, "brain", lambda m: ""),
                        mock.patch.object(idle.selfdev, "tracked", lambda repo: set()),  # git'e gidilmez
                        mock.patch("subprocess.Popen", boom)]
        for p in self.patches:
            p.start()
        idle.PAUSE.clear()
        idle._stop.clear()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        idle.PAUSE.clear()
        idle._stop.clear()
        idle._db and idle._db.close()
        idle._db = None
        os.environ["FRIDAY_DB"] = self.old_db

    def kinds(self, kind):
        return [e for e in self.events if e.get("type") == kind]

    def test_only_when_idle(self):
        idle.last_input = time.time()
        self.assertIsNone(idle.step())  # 10 dk geçmedi
        idle.last_input = time.time() - 3600
        idle.PAUSE.set()
        self.assertIsNone(idle.step())  # tur sürüyor
        idle.PAUSE.clear()
        with mock.patch.object(idle, "busy", lambda: True):  # dinleniyor / konuşuluyor
            self.assertIsNone(idle.step())
        self.assertEqual(idle.step(), "longmem")

    def test_pauses_when_turn_starts(self):
        started, released = threading.Event(), threading.Event()

        def slow_brain(messages):
            started.set()
            released.wait(5)
            return "BAŞLIK: geç kalmış öneri"
        idle.brain = slow_brain
        out = {}
        def run():
            try:
                idle.JOB_FUNCS["proposal"]()
                out["r"] = "done"
            except idle.Yield:
                out["r"] = "yield"
        th = threading.Thread(target=run)
        th.start()
        self.assertTrue(started.wait(5))
        idle.turn_started()
        released.set()
        th.join(5)
        self.assertEqual(out["r"], "yield")
        self.assertEqual(idle.proposals(), [])  # yarım iş kaydedilmedi
        idle.turn_ended()

    def test_http_request_aborted_on_turn(self):
        """Gerçek akışlı istek (sahte sunucu) tur başlayınca hemen kesilir ve Yield olur."""
        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    for _ in range(100):
                        self.wfile.write(b'data: {"choices":[{"delta":{"content":"a"}}]}\n\n')
                        self.wfile.flush()
                        time.sleep(0.1)
                except OSError:
                    pass

            def log_message(self, *a):
                pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        out = {}

        def run():
            try:
                out["r"] = idle._llama([{"role": "user", "content": "x"}])
            except idle.Yield:
                out["r"] = "yield"
        try:
            with mock.patch.object(idle, "LLAMA_PORT", srv.server_address[1]):
                th = threading.Thread(target=run)
                th.start()
                time.sleep(0.4)
                t0 = time.time()
                idle.turn_started()
                th.join(5)
            self.assertEqual(out.get("r"), "yield")
            self.assertLess(time.time() - t0, 2)
        finally:
            idle.turn_ended()
            srv.shutdown()

    def test_request_uses_side_slot_without_thinking(self):
        seen = {}

        class FakeConn:
            def __init__(self, *a, **k):
                self.sock = None

            def request(self, method, path, body, headers):
                seen.update(json.loads(body))

            def getresponse(self):
                return iter([b'data: {"choices":[{"delta":{"content":"tamam"}}]}', b"data: [DONE]"])

            def close(self):
                pass
        with mock.patch.object(idle.http.client, "HTTPConnection", FakeConn):
            self.assertEqual(idle._llama([{"role": "user", "content": "x"}]), "tamam")
        self.assertEqual(seen["id_slot"], 1)
        self.assertEqual(seen["chat_template_kwargs"], {"enable_thinking": False})
        self.assertLessEqual(seen["max_tokens"], 1000)

    def test_selftest_only_read_tools_and_reports_failure(self):
        calls = []
        sp = types.SimpleNamespace(TOKEN_FILE=self.tmp / "tok", spotify_play=boom, spotify_pause=boom,
                                   spotify_now=lambda: calls.append("now") or "Çalıyor: x",
                                   spotify_playlists=lambda: (_ for _ in ()).throw(RuntimeError("403 Forbidden")))
        gm = types.SimpleNamespace(TOKEN_FILE=self.tmp / "tok", send_mail=boom, google_add_event=boom,
                                   read_mail=lambda q, c: calls.append(("mail", q, c)) or "[1] a | b | c",
                                   google_events=lambda d: calls.append("cal") or "Bugün etkinlik yok")
        (self.tmp / "tok").write_text("x")
        f = types.SimpleNamespace(spotify=sp, gmail=gm, run_shell=boom, run_python=boom,
                                  web_search=lambda q: calls.append(("web", q)) or "sonuç")
        idle.tools = idle.safe_tools(f)
        self.assertFalse(set(idle.tools) & set(FORBIDDEN))
        idle.job_selftest()
        notices = [e["text"] for e in self.kinds("notice")]
        self.assertTrue(any("Spotify bağlantısı bozuldu: 403" in n for n in notices), notices)
        self.assertTrue(any("Spotify" in b for b in idle.pending_brief()))
        self.assertIn(("mail", "is:unread", "1"), calls)
        self.events.clear()
        idle.job_selftest()  # aynı hata günde bir kez bildirilir
        self.assertFalse(self.kinds("notice"))

    def test_no_token_no_google_or_spotify(self):
        f = types.SimpleNamespace(spotify=types.SimpleNamespace(TOKEN_FILE=self.tmp / "yok"),
                                  gmail=types.SimpleNamespace(TOKEN_FILE=self.tmp / "yok"), web_search=lambda q: "")
        self.assertEqual(set(idle.safe_tools(f)), {"web_search"})

    def test_longmem_absent_tolerated(self):
        with mock.patch.dict(sys.modules, {"longmem": None}):
            idle.job_longmem()
            idle.job_mistakes()
        self.assertTrue(self.kinds("inner"))

    def test_mistakes_and_candidates(self):
        lm = types.SimpleNamespace(recent_mistakes=lambda: ["Spotify'da yanlış şarkı açtı"],
                                   summarize_pending=lambda: "2 özet")
        idle.longmem = lm
        idle.brain = lambda m: ('{"messages":[{"role":"user","content":"a"},{"role":"assistant","content":"b"}]}\n'
                                "çöp satır")
        idle.job_candidates()
        files = list((self.tmp / "candidates").glob("*.jsonl"))
        self.assertEqual(len(files), 1)
        lines = files[0].read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        json.loads(lines[0])
        idle.brain = lambda m: "Neden: yanlış eşleşme. Düzeltme: tam ad karşılaştır."
        idle.job_mistakes()
        idle.job_longmem()
        jobs = {r["job"] for r in idle.recent()}
        self.assertTrue({"candidates", "mistakes", "longmem"} <= jobs)

    def test_news_to_brief(self):
        idle.db().execute("CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, ts TEXT, text TEXT, source TEXT)")
        idle.db().execute("INSERT INTO facts (text) VALUES ('YKS''ye hazırlanıyor'), ('Fenerbahçe tutuyor')")
        searched = []
        idle.tools = {"web_search_q": lambda q: searched.append(q) or "haber metni"}
        answers = iter(["YKS 2027 tarihleri\nFenerbahçe son maç", "- YKS tarihi açıklandı\n- FB kazandı"])
        idle.brain = lambda m: next(answers)
        idle.job_news()
        self.assertEqual(len(searched), 2)
        self.assertIn("YKS tarihi", idle.pending_brief()[0])

    def test_proposal_without_code_pick_not_written(self):
        # Gerçek kodu hedeflemeyen (fonksiyon seçmeyen) öneri kaydedilmez; git'e hiç gidilmez.
        idle.brain = lambda m: "BAŞLIK: Önbellek ekle\n```diff\n--- a/yok.py\n+++ b/yok.py\n@@ -1 +1 @@\n-x\n+y\n```"
        with mock.patch.object(idle.selfdev, "tracked", lambda repo: set()), mock.patch("subprocess.run", boom):
            idle.job_proposal()
        self.assertEqual(idle.proposals(), [])
        self.assertEqual(list((self.tmp / "proposals").glob("*")), [])
        self.assertIsNotNone(idle.set_proposal(1, "applied"))
        self.assertIsNotNone(idle.set_proposal(99, "approved"))

    def test_brief_on_return_spoken_only_at_screen(self):
        idle.add_brief("Spotify bağlantısı bozuldu")
        spoken = []
        idle.say, idle.at_screen = spoken.append, lambda: False
        idle.turn_started()
        idle.turn_ended()
        self.assertEqual(self.kinds("brief")[0]["items"], ["Spotify bağlantısı bozuldu"])
        self.assertEqual(spoken, [])
        self.assertEqual(idle.pending_brief(), [])
        idle.add_brief("Yeni haber")
        idle.last_input = time.time() - 3600
        idle.at_screen = lambda: True
        idle.turn_started()
        idle.turn_ended()
        self.assertEqual(len(spoken), 1)
        idle.add_brief("Bir tane daha")
        idle.turn_started()  # az önce konuştu: dönüş sayılmaz
        idle.turn_ended()
        self.assertEqual(len(self.kinds("brief")), 2)

    def test_ui_proposal_endpoint(self):
        import ui
        got = []
        ui.handlers["proposal"] = lambda pid, status: got.append((pid, status)) or None
        try:
            ui.start(ports=range(18790, 18800))
            c = http.client.HTTPConnection("127.0.0.1", ui._port, timeout=5)
            body = json.dumps({"id": 3, "status": "approved"})
            c.request("POST", "/api/proposal", body, {"X-Friday-Token": ui._token, "Content-Type": "application/json",
                                                      "Host": f"127.0.0.1:{ui._port}"})
            self.assertEqual(c.getresponse().status, 200)
            self.assertEqual(got, [(3, "approved")])
        finally:
            ui.handlers.pop("proposal", None)
            ui.stop()


if __name__ == "__main__":
    unittest.main()
