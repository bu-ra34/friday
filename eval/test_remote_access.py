"""Telefondan uzak erişim (Tailscale adı + kalıcı anahtar)."""
import http.client
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ui  # noqa: E402

HOST = "pc.tailtest.ts.net"


class TestRemoteAccess(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"FRIDAY_REMOTE_HOSTS": HOST, "FRIDAY_PWA_HOSTS": ""})
        self.env.start()
        self.tf = mock.patch.object(ui, "TOKEN_FILE", Path(self.tmp.name) / "tok.txt")
        self.tf.start()
        ui.stop()
        ui.start(ports=range(8790, 8799))
        self.seen = []
        ui.handlers["send"] = lambda text: self.seen.append((text, ui.is_remote_request()))

    def tearDown(self):
        ui.stop()
        ui.handlers.pop("send", None)
        self.tf.stop()
        self.env.stop()
        self.tmp.cleanup()

    def req(self, method, path, host, token=None, body=None, origin=None):
        c = http.client.HTTPConnection("127.0.0.1", ui._port, timeout=5)
        h = {"Host": host, "Content-Type": "application/json"}
        if token:
            h["X-Friday-Token"] = token
        if origin:
            h["Origin"] = origin
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        r.read()
        return r.status

    def test_token_is_persistent(self):
        tok = ui._token
        ui.stop()
        ui.start(ports=range(8790, 8799))
        self.assertEqual(ui._token, tok)
        self.assertEqual(ui.remote_url(), f"https://{HOST}/?t={tok}")

    def test_unknown_host_rejected(self):
        self.assertEqual(self.req("GET", "/", "evil.example.com"), 403)
        self.assertEqual(self.req("GET", "/", HOST), 200)

    def test_remote_post_needs_token_and_counts_as_remote(self):
        body = '{"text": "merhaba"}'
        self.assertEqual(self.req("POST", "/api/send", HOST, token="yanlis", body=body,
                                  origin=f"https://{HOST}"), 403)
        self.req("POST", "/api/send", HOST, token=ui._token, body=body, origin=f"https://{HOST}")
        self.assertTrue(self.seen and self.seen[-1][1])
        self.assertFalse(ui.is_remote_request())  # istek bitince sıfırlanır

    def test_http_origin_from_remote_rejected(self):
        self.assertEqual(self.req("POST", "/api/send", HOST, token=ui._token, body='{"text":"x"}',
                                  origin=f"http://{HOST}"), 403)

    def test_without_remote_hosts_token_is_ephemeral(self):
        with mock.patch.dict(os.environ, {"FRIDAY_REMOTE_HOSTS": ""}):
            self.assertNotEqual(ui._session_token(), ui._session_token())
            self.assertIsNone(ui.remote_url())


if __name__ == "__main__":
    unittest.main()
