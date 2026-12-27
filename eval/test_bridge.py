"""Telefon köprüsü PC tarafı (bridge.py): izin listesi, yerel döngü sunucuyla kimlik/tekrar, hafıza birleştirme."""
import os
import secrets
import sqlite3
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bridge  # noqa: E402

proto = bridge.proto
SECRET = secrets.token_hex(32).encode()


class Bridge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "memory.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_allowlist(self):
        self.assertEqual(set(bridge.ACTIONS), {"ask", "say", "spotify", "lock", "notify", "open_url", "status"})
        self.assertIn("http", bridge._open_url("file:///C:/Windows/system32/cmd.exe"))
        with mock.patch.object(bridge, "ASK", None):
            self.assertIn("çalıştırmıyor", bridge._ask("merhaba"))
        with mock.patch.object(bridge, "ASK", lambda t: f"cevap: {t}"):
            self.assertEqual(bridge._ask("merhaba"), "cevap: merhaba")
        self.assertIn("Seçenekler", bridge._spotify("rm -rf"))  # desktop yalnızca geçerli işte çağrılır

    def test_server_auth_replay_and_unknown_action(self):
        actions = dict(bridge.ACTIONS, ask=lambda a: f"PC: {a}")
        srv = proto.serve(SECRET, actions, 0, "127.0.0.1", name="pc")
        port = srv.server_address[1]
        try:
            self.assertEqual(proto.call("127.0.0.1", port, SECRET, "/do", {"action": "ask", "arg": "selam"})["result"],
                             "PC: selam")
            self.assertIn("error", proto.call("127.0.0.1", port, SECRET, "/do", {"action": "run_shell", "arg": "dir"}))
            with self.assertRaises(RuntimeError):
                proto.call("127.0.0.1", port, b"y" * 64, "/do", {"action": "ask", "arg": "x"})
            body = b'{"action": "ask", "arg": "x"}'
            ts, nonce = str(int(time.time())), secrets.token_hex(16)
            h = {"X-Bridge-Ts": ts, "X-Bridge-Nonce": nonce, "X-Bridge-Sig": proto.sign(SECRET, "POST", "/do", ts, nonce, body)}
            codes = []
            for _ in range(2):
                try:
                    with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/do", body, h), timeout=5) as r:
                        codes.append(r.status)
                except urllib.error.HTTPError as e:
                    codes.append(e.code)
            self.assertEqual(codes, [200, 401])
            with mock.patch.object(proto, "private_ip", return_value=False), self.assertRaises(RuntimeError):
                proto.call("127.0.0.1", port, SECRET, "/do", {"action": "ask", "arg": "x"})
        finally:
            srv.shutdown()
            srv.server_close()

    def test_phone_do_loopback(self):
        srv = proto.serve(SECRET, {"battery": lambda a: "%77"}, 0, "127.0.0.1", name="phone")
        try:
            peer = proto.Peer("phone", srv.server_address[1], "127.0.0.1")
            with mock.patch.dict(bridge.STATE, {"peer": peer, "secret": SECRET}):
                self.assertEqual(bridge.phone_do("battery"), "%77")
                self.assertIn("reddetti", bridge.phone_do("sms", "x"))
        finally:
            srv.shutdown()
            srv.server_close()
        with mock.patch.dict(bridge.STATE, {"peer": None, "secret": None}):
            self.assertIn("bağlı değil", bridge.phone_do("battery"))

    def test_sync_merge(self):
        d = sqlite3.connect(self.db)
        d.execute("CREATE TABLE facts (id INTEGER PRIMARY KEY, ts TEXT, text TEXT, source TEXT)")
        d.execute("INSERT INTO facts (ts, text, source) VALUES ('2026-01-01T00:00', 'Kullanıcının adı Tuğra', 'x')")
        d.execute("INSERT INTO facts (ts, text, source) VALUES ('2026-01-01T00:00', 'Çayı şekersiz içer', 'x')")
        d.commit()
        d.close()
        got = {"facts": [{"text": "kullanıcının adı tuğra", "ts": "2025-01-01"},
                         {"text": "Çayı şekersiz içer.", "ts": "2026-09-09T00:00"},
                         {"text": "Telefonda Android kullanır", "ts": "2026-02-02T00:00"}],
               "episodes": [{"text": "Telefonda alarm kurduk.", "ts": "2026-02-02T08:00"}]}
        self.assertEqual(bridge.apply_memory(got, self.db), (2, 1))
        self.assertEqual(bridge.apply_memory(got, self.db), (0, 0))
        d = sqlite3.connect(self.db)
        sources = dict(d.execute("SELECT text, source FROM facts"))
        d.close()
        self.assertEqual(sources["Telefonda Android kullanır"], "@telefon")  # kullanıcının sözü sanılmasın
        out = bridge.export_memory(self.db)
        texts = {f["text"] for f in out["facts"]}
        self.assertEqual(texts, {"Kullanıcının adı Tuğra", "Çayı şekersiz içer.", "Telefonda Android kullanır"})
        self.assertEqual([e["text"] for e in out["episodes"]], ["Telefonda alarm kurduk."])

    def test_start_without_secret_is_off(self):
        with mock.patch.object(bridge, "SECRET_PATH", Path(self.tmp.name) / "yok.txt"), \
                mock.patch.dict(bridge.STATE, {"server": None}):
            self.assertIsNone(bridge.start())

    def test_start_ephemeral_port_and_stop(self):
        import threading
        sec_path = Path(self.tmp.name) / "bridge_secret.txt"
        proto.make_secret(sec_path)
        fake_beacon_stop = threading.Event()
        with mock.patch.object(bridge, "SECRET_PATH", sec_path), \
                mock.patch.object(proto, "start_beacon", return_value=fake_beacon_stop) as sb, \
                mock.patch.dict(bridge.STATE, {"server": None, "peer": None, "secret": None,
                                               "beacon_stop": None, "sync_stop": None}):
            srv = bridge.start(port=0, host="127.0.0.1")
            try:
                self.assertIsNotNone(srv)
                actual_port = srv.server_address[1]
                self.assertGreater(actual_port, 0)
                self.assertEqual(sb.call_args[0][2], actual_port)
                self.assertIs(bridge.STATE["beacon_stop"], fake_beacon_stop)
                self.assertIsNotNone(bridge.STATE["sync_stop"])
                sync_stop = bridge.STATE["sync_stop"]
            finally:
                bridge.stop()
            self.assertTrue(fake_beacon_stop.is_set())
            self.assertTrue(sync_stop.is_set())
            self.assertIsNone(bridge.STATE["server"])

    def test_tool_registration(self):
        self.assertEqual(bridge.SECTION, "phone")
        self.assertEqual([s["function"]["name"] for s in bridge.TOOL_SPECS], list(bridge.TOOLS))
        actions = {a.strip() for a in bridge.PHONE_ACTIONS.split("|")}
        for name in ("volume", "open_app", "brightness", "wifi", "tts", "vibrate", "get_clipboard", "status"):
            self.assertIn(name, actions)
        import re
        for msg in ("telefona bildirim gönder", "telefonda alarm kur", "mobil pil kaç",
                    "telefonumun ses seviyesi kaç", "feneri aç", "parlaklığı %50 yap"):
            self.assertTrue(re.search(bridge.HINTS, msg), msg)

    def test_set_phone_alarm_prefers_bridge_and_falls_back_honestly(self):
        import gmail
        with mock.patch.dict(bridge.STATE, {"secret": SECRET}), \
                mock.patch.object(bridge, "phone_do", return_value="Alarm kuruldu: 10:00 — Sabah alarmı") as pd, \
                mock.patch.object(gmail, "_api") as api:
            res = gmail.set_phone_alarm("10:00", "Sabah alarmı")
        pd.assert_called_once_with("alarm", "10:00|Sabah alarmı")
        api.assert_not_called()
        self.assertIn("Android telefona gerçek alarm kuruldu", res)

        with mock.patch.dict(bridge.STATE, {"secret": None, "peer": None}), \
                mock.patch.object(gmail, "_api", return_value={}) as api:
            res = gmail.set_phone_alarm("10:00", "Sabah alarmı")
        api.assert_called_once()
        self.assertIn("Android Saat uygulamasına doğrudan alarm kurulamadı", res)
        self.assertNotIn("iPhone", res)


if __name__ == "__main__":
    unittest.main()
