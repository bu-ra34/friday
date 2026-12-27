"""Arayüz sunucusu (ui.py) ve FRIDAY'in olay kancaları. Gerçek mikrofon, hoparlör, kamera ve beyin yok; sunucu geçici
bir portta, FRIDAY_DB geçici. Pencere (Edge) açılmaz.

& $PY -m unittest discover -s eval -p "test_*.py"
"""
import contextlib
import http.client
import io
import json
import os
import queue
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(HERE))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
# test_units.py ile aynı ortam. friday.py burada değil setUpModule'da içe aktarılır: keşifte bu dosya test_units'ten
# önce yüklenir ve FRIDAY_DB'yi o ayarlamalı (yasak/engel testleri kendi DB yolunu okuyor).
os.environ["FRIDAY_DB"] = os.path.join(tempfile.mkdtemp(prefix="friday_ui_test_"), "test.db")
os.environ["FRIDAY_BACKEND"] = "ollama"

import run  # noqa: E402
import ui  # noqa: E402
import voice  # noqa: E402

f = None
_mic = mock.patch.object(voice.sd, "InputStream", side_effect=AssertionError("testte gerçek mikrofon açılmamalı"))
_play = [mock.patch.object(voice.sd, n, side_effect=AssertionError("testte gerçek hoparlör kullanılmamalı"))
         for n in ("play", "wait", "stop")]


def setUpModule():
    global f
    assert Path(os.environ["FRIDAY_DB"]).resolve() != (BASE / "memory.db").resolve()
    import friday
    f = friday
    run.install_guards()
    for p in (_mic, *_play):
        p.start()


def tearDownModule():
    for p in (_mic, *_play):
        p.stop()
    run.uninstall_guards()
    ui.stop()
    ui.handlers.clear()


def wait_until(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


class SSE:
    """Ham soketle olay akışı istemcisi (kapatma testlerinde soketi tam denetlemek için)."""

    def __init__(self, port, token, host=None):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        host = host or f"127.0.0.1:{port}"
        self.sock.sendall(f"GET /api/events?t={token} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
        self.f = self.sock.makefile("rb")
        self.status = int(self.f.readline().split()[1])
        self.headers = {}
        while (line := self.f.readline()) not in (b"\r\n", b""):
            k, _, v = line.decode().partition(":")
            self.headers[k.strip().lower()] = v.strip()

    def event(self):
        while True:
            line = self.f.readline()
            if not line:
                raise EOFError
            if line.startswith(b"data: "):
                self.f.readline()  # olayı bitiren boş satır
                return json.loads(line[6:])

    def until(self, kind, limit=5000):
        """`kind` türünde olay gelene kadar okur; arada gelenlerle birlikte döndürür."""
        got = []
        for _ in range(limit):
            got.append(self.event())
            if got[-1]["type"] == kind:
                return got
        raise AssertionError(f"{kind} gelmedi: {got}")

    def close(self):
        self.f.close()
        self.sock.close()


class Rec:
    """Olay kancası yerine: yayılan olayları sırayla tutar."""

    def __init__(self):
        self.events = []
        self.lock = threading.Lock()

    def __call__(self, event):
        with self.lock:
            self.events.append(event)

    def kinds(self, perf=False):
        """Olay türleri sırayla. Hız rozeti olayı (perf, tur profili) ayrı denetlenir: varsayılan sayılmaz."""
        return [e["type"] + (f":{e['state']}" if e["type"] == "state" else "") for e in self.events
                if perf or e["type"] != "perf"]


class ServerBase(unittest.TestCase):
    def setUp(self):
        ui.handlers.clear()
        self.page = Path(tempfile.mkdtemp(prefix="friday_ui_page_"), "index.html")
        self.page.write_text("<!doctype html><title>FRIDAY</title><p>arayüz", encoding="utf-8")
        self._page = mock.patch.object(ui, "PAGE", self.page)
        self._page.start()
        self.url = ui.start(ports=[0])
        self.port, self.token = ui._port, ui._token
        self.clients = []

    def tearDown(self):
        for c in self.clients:
            c.close()
        ui.stop()
        ui.handlers.clear()
        self._page.stop()

    def req(self, method, path, body=None, headers=None, host=None, token=True):
        h = {"Host": host or f"127.0.0.1:{self.port}"}
        if token and method == "POST":
            h["X-Friday-Token"] = self.token if token is True else token
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=h)
            r = conn.getresponse()
            data = r.read()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, data
        finally:
            conn.close()

    def sse(self, token=None, host=None):
        c = SSE(self.port, self.token if token is None else token, host)
        self.clients.append(c)
        return c


class TestSecurity(ServerBase):
    def test_bound_to_loopback_only(self):
        self.assertEqual(ui._server.server_address[0], "127.0.0.1")
        self.assertEqual(self.url, f"http://127.0.0.1:{self.port}/?t={self.token}")
        self.assertGreaterEqual(len(self.token), 32)

    def test_page_has_no_token(self):
        status, headers, body = self.req("GET", f"/?t={self.token}")
        self.assertEqual(status, 200)
        self.assertIn(b"aray", body)
        self.assertNotIn(self.token.encode(), body)
        self.assertTrue(headers["content-type"].startswith("text/html"))
        self.assertEqual(headers["referrer-policy"], "no-referrer")  # dış bağlantılar adresteki jetonu görmesin
        self.assertEqual(headers["x-frame-options"], "DENY")

    def test_missing_page_placeholder(self):
        self.page.unlink()
        status, _, body = self.req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("ui/index.html", body.decode())
        self.assertIn("bulunamadı", body.decode())

    def test_token_required(self):
        ui.handlers["send"] = lambda text: None
        self.assertEqual(self.sse(token="").status, 403)
        self.assertEqual(self.sse(token="yanlis").status, 403)
        self.assertEqual(self.sse(token=self.token[:-1]).status, 403)
        self.assertEqual(self.sse(token="%C5%9Fifre").status, 403)  # ASCII olmayan jeton çökertmesin
        for token in (False, "yanlis", self.token + "x", "şifre"):
            hdr = {"X-Friday-Token": token.encode("utf-8").decode("latin-1")} if token == "şifre" else None
            status, _, _ = self.req("POST", "/api/send", {"text": "selam"}, headers=hdr,
                                    token=False if hdr else token)
            self.assertEqual(status, 403, token)
        for path in ("/api/mic", "/api/stop"):
            self.assertEqual(self.req("POST", path, token=False)[0], 403, path)
        self.assertEqual(self.req("POST", "/api/send", {"text": "selam"})[0], 200)
        self.assertEqual(self.sse().status, 200)

    def test_bad_host_rejected(self):
        ui.handlers["send"] = lambda text: None
        for host in ("evil.example", f"evil.example:{self.port}", "127.0.0.1:1", f"127.0.0.1.evil.example:{self.port}",
                     "127.0.0.1"):
            self.assertEqual(self.req("GET", "/", host=host)[0], 403, host)
            self.assertEqual(self.sse(host=host).status, 403, host)
            self.assertEqual(self.req("POST", "/api/send", {"text": "x"}, host=host)[0], 403, host)
        self.assertEqual(self.req("GET", "/", host=f"localhost:{self.port}")[0], 200)
        self.assertEqual(self.sse(host=f"localhost:{self.port}").status, 200)

    def test_foreign_origin_rejected_on_post(self):
        got = []
        ui.handlers["send"] = lambda text: got.append(text)
        for origin in ("http://evil.example", "null", f"http://127.0.0.1:{self.port + 1}", f"https://127.0.0.1:{self.port}"):
            self.assertEqual(self.req("POST", "/api/send", {"text": "x"}, {"Origin": origin})[0], 403, origin)
        for origin in (f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}", None):
            hdr = {"Origin": origin} if origin else None
            self.assertEqual(self.req("POST", "/api/send", {"text": "x"}, hdr)[0], 200, origin)
        self.assertEqual(got, ["x"] * 3)

    def test_body_limits(self):
        got = []
        ui.handlers["send"] = lambda text: got.append(text)
        big = json.dumps({"text": "a" * (ui.MAX_BODY + 100)}).encode()
        status, _, body = self.req("POST", "/api/send", big, {"Content-Type": "application/json"})
        self.assertEqual(status, 413)
        self.assertFalse(json.loads(body)["ok"])
        self.assertEqual(self.req("POST", "/api/send", b"{bozuk")[0], 400)
        self.assertEqual(self.req("POST", "/api/send", {"text": "   "})[0], 400)
        self.assertEqual(self.req("POST", "/api/send", {"text": 5})[0], 400)
        self.assertEqual(self.req("POST", "/api/send", [1])[0], 400)
        self.assertEqual(got, [])

    def test_no_cors_headers(self):
        ui.handlers["send"] = lambda text: None
        responses = [self.req("GET", "/", headers={"Origin": "http://evil.example"}),
                     self.req("POST", "/api/send", {"text": "x"}),
                     self.req("POST", "/api/send", {"text": "x"}, {"Origin": "http://evil.example"}),
                     self.req("OPTIONS", "/api/send", headers={"Origin": "http://evil.example",
                                                               "Access-Control-Request-Method": "POST"})]
        self.assertNotEqual(responses[-1][0], 200)  # ön kontrol (preflight) geçmez
        for _, headers, _ in responses:
            self.assertFalse([h for h in headers if h.startswith("access-control")], headers)
        self.assertFalse([h for h in self.sse().headers if h.startswith("access-control")])


class TestEvents(ServerBase):
    def test_history_first_then_events_in_order(self):
        ui.emit({"type": "user", "text": "saat kaç", "who": None, "source": "voice"})
        ui.emit({"type": "assistant_start", "who": None})
        ui.emit({"type": "assistant_delta", "text": "Efendim, saat 10:00."})
        ui.emit({"type": "assistant_end", "text": "Efendim, saat 10:00.", "who": None})
        ui.emit({"type": "user", "text": "merhaba", "who": "Ayşe", "source": "voice"})
        c = self.sse()
        self.assertEqual(c.status, 200)
        self.assertTrue(c.headers["content-type"].startswith("text/event-stream"))
        first = c.event()
        self.assertEqual(first["type"], "history")
        self.assertEqual(first["messages"], [
            {"role": "user", "text": "saat kaç", "who": None, "source": "voice"},
            {"role": "assistant", "text": "Efendim, saat 10:00.", "who": None, "source": None},
            {"role": "user", "text": "merhaba", "who": "Ayşe", "source": "voice"}])
        self.assertEqual(c.event(), {"type": "state", "state": "idle"})  # o anki durum
        sent = [{"type": "state", "state": "thinking"}, {"type": "tool", "name": "web_search", "detail": "hava"},
                {"type": "tool_done", "name": "web_search"}, {"type": "level", "value": 0.5},
                {"type": "notice", "text": "Hatırlatma: çay"}]
        for e in sent:
            ui.emit(e)
        self.assertEqual([c.event() for _ in sent], sent)

    def test_history_capped(self):
        for i in range(ui.HISTORY + 30):
            ui.emit({"type": "user", "text": str(i), "who": None, "source": "text"})
        msgs = self.sse().event()["messages"]
        self.assertEqual(len(msgs), ui.HISTORY)
        self.assertEqual(msgs[-1]["text"], str(ui.HISTORY + 29))

    def test_ping(self):
        with mock.patch.object(ui, "PING_SEC", 0.2):
            c = self.sse()
            self.assertEqual(c.until("ping")[-1], {"type": "ping"})

    def test_two_clients_both_receive(self):
        a, b = self.sse(), self.sse()
        wait_until(lambda: ui.clients() == 2)
        ui.emit({"type": "notice", "text": "ikiniz de"})
        for c in (a, b):
            self.assertEqual(c.until("notice")[-1]["text"], "ikiniz de")

    def test_disconnected_client_removed(self):
        a, b = self.sse(), self.sse()
        self.assertTrue(wait_until(lambda: ui.clients() == 2))
        a.close()
        # kapanan pencere ancak ona yazılınca anlaşılır (olay ya da ping)
        self.assertTrue(wait_until(lambda: ui.emit({"type": "level", "value": 0.1}) or ui.clients() == 1))
        ui.emit({"type": "notice", "text": "hâlâ buradayım"})
        self.assertEqual(b.until("notice")[-1]["text"], "hâlâ buradayım")

    def test_stuck_client_dropped_when_queue_full(self):
        q = queue.Queue(1)
        q.put_nowait(b"okunmadi")  # pencere olayları okuyamıyor: kuyruğu dolu
        with ui._lock:
            ui._clients.add(q)
        ui.emit({"type": "level", "value": 0.2})
        self.assertEqual(ui.clients(), 0)
        self.assertIsNone(q.get_nowait())  # bağlantı kendi iş parçacığında kapanır, bellek birikmez

    def test_stop_closes_streams(self):
        c = self.sse()
        c.until("state")
        ui.stop()
        with self.assertRaises((EOFError, OSError)):
            for _ in range(5):
                c.event()

    def test_state_composition(self):
        c = self.sse()
        c.until("state")
        for s in ("thinking", "speaking", "idle", "spoken", "listening", "listening", "idle"):
            ui.emit({"type": "state", "state": s})
        ui.emit({"type": "notice", "text": "son"})
        states = [e["state"] for e in c.until("notice") if e["type"] == "state"]
        # konuşurken tur bitse de "speaking" kalır, konuşma bitince tur durumuna (idle) döner; tekrarlar yollanmaz
        self.assertEqual(states, ["thinking", "speaking", "idle", "listening", "idle"])

    def test_presence_only_on_change_and_replayed(self):
        c = self.sse()
        c.until("state")
        for p in ({"camera": True, "people": ["Efendim"]}, {"camera": True, "people": ["Efendim"]},
                  {"camera": True, "people": ["Efendim", "Ayşe"]}):
            ui.emit({"type": "presence", **p})
        ui.emit({"type": "notice", "text": "son"})
        got = [e for e in c.until("notice") if e["type"] == "presence"]
        self.assertEqual([e["people"] for e in got], [["Efendim"], ["Efendim", "Ayşe"]])
        late = self.sse()
        self.assertEqual(late.until("presence")[-1], {"type": "presence", "camera": True, "people": ["Efendim", "Ayşe"]})

    def test_emit_is_noop_without_server(self):
        ui.stop()
        ui.emit({"type": "user", "text": "x", "who": None, "source": "text"})
        self.assertIsNone(ui.url())
        self.assertFalse(ui.open_window())  # sunucu yokken pencere açmaz (tepsi menüsü)
        self.assertIs(f.UI_EMIT, f._no_ui)
        self.assertIs(voice.UI_EMIT, voice._no_ui)


class TestHandlers(ServerBase):
    def test_send_routes_text(self):
        got = []
        ui.handlers["send"] = lambda text: got.append(text)
        status, _, body = self.req("POST", "/api/send", {"text": "  müziği aç  "})
        self.assertEqual((status, json.loads(body)), (200, {"ok": True}))
        self.assertEqual(got, ["müziği aç"])

    def test_not_ready(self):
        status, _, body = self.req("POST", "/api/send", {"text": "selam"})
        self.assertEqual(status, 503)
        self.assertFalse(json.loads(body)["ok"])

    def test_refusal_is_403_with_turkish_error(self):
        watcher = types.SimpleNamespace(available=True, owner_recent=lambda s=20: False,
                                        someone_recent=lambda s=20: True)  # kadrajda sahip değil, başkası var
        s = f.Session([{"role": "system", "content": "s"}], watcher=watcher)
        ui.handlers.update(send=s.ui_send, mic=s.ui_mic, stop=s.ui_stop)
        with contextlib.redirect_stdout(io.StringIO()):
            status, _, body = self.req("POST", "/api/send", {"text": "dosyalarımı sil"})
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body), {"ok": False, "error": "Sahibim burada değilken yazılı komut almıyorum."})
        self.assertTrue(s.inbox.empty())
        watcher.owner_recent = lambda s=20: True
        self.assertEqual(self.req("POST", "/api/send", {"text": "selam"})[0], 200)
        self.assertEqual(s.inbox.get_nowait(), ("text", "selam"))

    def test_mic_routes_and_gates(self):
        s = f.Session([{"role": "system", "content": "s"}])
        ui.handlers.update(send=s.ui_send, mic=s.ui_mic, stop=s.ui_stop)
        status, _, body = self.req("POST", "/api/mic")
        self.assertEqual(status, 403)  # sesli mod kapalı
        self.assertIn("Sesli mod", json.loads(body)["error"])
        s.voice_mode = True
        self.assertEqual(self.req("POST", "/api/mic")[0], 200)
        self.assertEqual(s.inbox.get_nowait(), ("mic", None))

    def test_stop_calls_speaker_stop(self):
        spk = types.SimpleNamespace(stopped=0)
        spk.stop = lambda: setattr(spk, "stopped", spk.stopped + 1)
        s = f.Session([{"role": "system", "content": "s"}], speaker=spk, voice_mode=True)
        s.speaker = None  # "sessiz ol" denmiş olsa da asıl ses susturulur
        ui.handlers.update(send=s.ui_send, mic=s.ui_mic, stop=s.ui_stop)
        self.addCleanup(f.CANCEL.clear)
        with mock.patch.object(voice, "stop_listening") as stop_listening:
            self.assertEqual(self.req("POST", "/api/stop")[0], 200)
        self.assertEqual(spk.stopped, 1)
        self.assertTrue(f.CANCEL.is_set())  # süren cevap da kesilir
        stop_listening.assert_called_once()  # dinliyorsa dinleme de biter
        self.assertTrue(s.inbox.empty())  # sıradaki arayüz isteği iptal edilmez


class TestOverhearEndpoints(ServerBase):
    def test_toggle_requires_real_boolean(self):
        got = []
        ui.handlers["overhear"] = got.append
        for bad in ({"on": "false"}, {"on": "true"}, {"on": 1}, {"on": None}, {}, [True]):
            status, _, body = self.req("POST", "/api/overhear", bad)
            self.assertEqual((status, json.loads(body)), (400, {"ok": False, "error": "Geçersiz istek."}), bad)
        self.assertEqual(self.req("POST", "/api/overhear", b"bozuk")[0], 400)
        self.assertEqual(got, [])
        self.assertEqual(self.req("POST", "/api/overhear", {"on": False})[0], 200)
        self.assertEqual(self.req("POST", "/api/overhear", {"on": True})[0], 200)
        self.assertEqual(got, [False, True])

    def test_toggle_refusal_and_missing_handler(self):
        self.assertEqual(self.req("POST", "/api/overhear", {"on": True})[0], 503)
        ui.handlers["overhear"] = lambda on: "Kapatılmış."
        status, _, body = self.req("POST", "/api/overhear", {"on": True})
        self.assertEqual((status, json.loads(body)["error"]), (403, "Kapatılmış."))

    def test_fact_happy_path(self):
        got = []
        ui.handlers["overhear_fact"] = lambda fid, ok: got.append((fid, ok))
        status, _, body = self.req("POST", "/api/overhear_fact", {"id": 7, "ok": True})
        self.assertEqual((status, json.loads(body)), (200, {"ok": True}))
        self.assertEqual(self.req("POST", "/api/overhear_fact", {"id": 8, "ok": False})[0], 200)
        self.assertEqual(got, [(7, True), (8, False)])

    def test_fact_bad_body(self):
        got = []
        ui.handlers["overhear_fact"] = lambda fid, ok: got.append((fid, ok))
        for bad in ({"id": "7", "ok": True}, {"id": 7, "ok": "true"}, {"id": True, "ok": True}, {"id": 7}, {"ok": True},
                    {"id": 1.5, "ok": True}, [1, True], {"id": 2 ** 63, "ok": True}, {"id": 10 ** 30, "ok": True},
                    {"id": 0, "ok": True}, {"id": -1, "ok": True}):
            status, _, body = self.req("POST", "/api/overhear_fact", bad)
            self.assertEqual((status, json.loads(body)), (400, {"ok": False, "error": "Geçersiz istek."}), bad)
        self.assertEqual(self.req("POST", "/api/overhear_fact", b"bozuk")[0], 400)
        self.assertEqual(got, [])

    def test_fact_missing_handler_is_503(self):
        self.assertEqual(self.req("POST", "/api/overhear_fact", {"id": 1, "ok": True})[0], 503)

    def test_fact_refusal_is_403(self):
        ui.handlers["overhear_fact"] = lambda fid, ok: "Olmaz."
        status, _, body = self.req("POST", "/api/overhear_fact", {"id": 1, "ok": True})
        self.assertEqual((status, json.loads(body)["error"]), (403, "Olmaz."))

    def test_fact_needs_token_and_origin(self):
        got = []
        ui.handlers["overhear_fact"] = lambda fid, ok: got.append((fid, ok))
        body = {"id": 1, "ok": True}
        self.assertEqual(self.req("POST", "/api/overhear_fact", body, token=False)[0], 403)
        self.assertEqual(self.req("POST", "/api/overhear_fact", body, token="yanlis")[0], 403)
        self.assertEqual(self.req("POST", "/api/overhear_fact", body, headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(got, [])

    def test_overheard_facts_replayed_to_new_client(self):
        ui.emit({"type": "overheard_facts", "items": [{"id": 3, "text": "Kedisi var."}]})
        late = self.sse()  # sonradan açılan pencere bekleyenleri görür
        ev = late.until("overheard_facts")[-1]
        self.assertEqual(ev["items"], [{"id": 3, "text": "Kedisi var."}])
        ui.emit({"type": "overheard_facts", "items": []})  # hepsi karara bağlandı: boş liste de yinelenir
        self.assertEqual(self.sse().until("overheard_facts")[-1]["items"], [])


class TestFactsSource(unittest.TestCase):
    """facts.source: "@" ile başlayanlar kökendir (kullanıcının sözü değil); sistem mesajında 'tam sözü' diye yazılmaz."""

    def setUp(self):
        f.DB.execute("DELETE FROM facts")
        f.DB.commit()
        self.addCleanup(lambda: (f.DB.execute("DELETE FROM facts"), f.DB.commit()))

    def add(self, text, source):
        f.DB.execute("INSERT INTO facts (ts, text, source) VALUES ('t', ?, ?)", (text, source))
        f.DB.commit()

    def test_user_words_starting_with_at_still_shown(self):
        self.add("Mail adresini paylaştı.", "@ali'ye yazdım, adresim x@y.com")  # sıradan kaynak: "@" ile başlasa da söz
        self.assertIn('(user\'s exact words: "@ali\'ye yazdım, adresim x@y.com")', f.build_system())

    def test_phone_source_is_origin_not_words(self):
        self.add("Telefonda Android kullanır.", "telefon")  # eski köprü kaydı
        self.assertIn('exact words: "telefon"', f.build_system())  # göç öncesi hâli (sorun buydu)
        f.migrate_facts(f.DB)
        system = f.build_system()
        self.assertTrue(system.endswith("- Telefonda Android kullanır."))  # söz etiketi yok
        self.assertNotIn('"telefon"', system)
        self.assertEqual(f.DB.execute("SELECT source FROM facts").fetchone()[0], "@telefon")

    def test_build_system_hides_provenance_markers(self):
        self.add("Kedisi var.", "@overhear")
        self.add("Çayı şekersiz içer.", "çayı şekersiz içerim")
        self.add("Eski bilgi.", None)
        system = f.build_system()
        self.assertIn("- Kedisi var.\n", system)
        self.assertNotIn("overhear", system)
        self.assertIn('- Çayı şekersiz içer. (user\'s exact words: "çayı şekersiz içerim")', system)
        self.assertIn("- Eski bilgi.", system)
        self.assertNotIn('Kedisi var. (user', system)

    def test_migration_renames_old_rows_and_is_idempotent(self):
        self.add("Eski duyulan bilgi.", "overhear")
        self.add("Başka.", "overheard by me")
        f.migrate_facts(f.DB)
        f.migrate_facts(f.DB)
        rows = dict(f.DB.execute("SELECT text, source FROM facts"))
        self.assertEqual(rows, {"Eski duyulan bilgi.": "@overhear", "Başka.": "overheard by me"})
        self.assertNotIn("exact words", f.build_system().split("Eski duyulan bilgi.")[1].split("\n")[0])


class TestOverhearHandlers(unittest.TestCase):
    """friday.py'deki overhear_toggle / overhear_fact / restore_overhear: geçici DB, sahte UI_EMIT. overhear.py ve
    friday.DB AYNI sqlite dosyasını kullanır (gerçek uygulamadaki gibi): iki ayrı dosya kilit/görünürlük hatalarını
    gizlerdi."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="friday_ovh_ui_")
        self.saved_env = {k: os.environ.get(k) for k in ("FRIDAY_DB", "FRIDAY_OVERHEAR")}
        self.path = os.path.join(self.tmp, "o.db")
        os.environ["FRIDAY_DB"] = self.path  # overhear.py kendi bağlantısını buna açar
        os.environ.pop("FRIDAY_OVERHEAR", None)
        import overhear
        self.overhear = overhear
        self.old_db = overhear._db
        overhear._db = None
        p = mock.patch.object(overhear, "BUSY_TIMEOUT", 0.2)  # kilit testi hızlı olsun
        p.start()
        self.addCleanup(p.stop)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)  # friday.DB'nin yerini alır
        self.conn.execute("CREATE TABLE facts (id INTEGER PRIMARY KEY, ts TEXT, text TEXT, source TEXT)")
        self.conn.commit()
        self.events = []
        self.saved_voice = voice.OVERHEAR
        for p in (mock.patch.object(f, "DB", self.conn), mock.patch.object(f, "UI_EMIT", self.events.append)):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        assert Path(os.environ["FRIDAY_DB"]).resolve() != (BASE / "memory.db").resolve()
        self.overhear._db and self.overhear._db.close()
        self.overhear._db = self.old_db
        self.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        voice.set_overhear(self.saved_voice)

    def pending(self, text="Kedisinin adı Pamuk."):
        return self.overhear.propose_fact(text)

    def facts(self):
        return self.conn.execute("SELECT text, source FROM facts").fetchall()

    def test_approve_saves_fact_with_origin(self):
        fid = self.pending()
        self.assertIsNone(f.overhear_fact(fid, True))
        self.assertEqual(self.facts(), [("Kedisinin adı Pamuk.", "@overhear")])
        system = f.build_system()
        self.assertTrue(system.endswith("- Kedisinin adı Pamuk."))  # söz etiketi yok
        self.assertNotIn("exact words: \"@overhear", system)
        self.assertEqual(self.events[-1], {"type": "overheard_facts", "items": []})

    def test_reject_does_not_save(self):
        fid = self.pending()
        self.assertIsNone(f.overhear_fact(fid, False))
        self.assertEqual(self.facts(), [])
        self.assertIsNone(self.overhear.propose_fact("kedisinin adı pamuk"))  # reddedilen bir daha sorulmaz

    def test_locked_database_returns_error_and_keeps_pending(self):
        fid = self.pending()
        third = sqlite3.connect(self.path, isolation_level=None)  # üçüncü bağlantı yazma kilidini tutar
        third.execute("BEGIN EXCLUSIVE")
        before = voice.OVERHEAR
        try:
            error = f.overhear_fact(fid, True)  # istisna fırlatmamalı
            self.assertIsInstance(error, str)
            self.assertTrue(error)
            toggle_error = f.overhear_toggle(False)
            self.assertIsInstance(toggle_error, str)
            self.assertEqual(voice.OVERHEAR, before)  # tercih yazılamadıysa yakalama durumu da değişmedi
        finally:
            third.execute("ROLLBACK")
            third.close()
        self.assertEqual([p["id"] for p in self.overhear.pending_facts()], [fid])  # hâlâ bekliyor
        self.assertEqual(self.facts(), [])  # yarım yazı yok
        self.assertEqual(self.conn.execute("SELECT status FROM overheard_facts").fetchone()[0], "pending")
        self.assertIsNone(f.overhear_fact(fid, True))  # kilit kalkınca tekrar denenebilir
        self.assertEqual(self.facts(), [("Kedisinin adı Pamuk.", "@overhear")])
        self.assertEqual(self.overhear.pending_facts(), [])

    def test_approve_does_not_duplicate_existing_fact(self):
        self.conn.execute("INSERT INTO facts (ts, text, source) VALUES ('t', 'kedisinin adı pamuk', 'x')")
        self.conn.commit()
        fid = self.pending()
        self.assertIsNone(f.overhear_fact(fid, True))
        self.assertEqual(len(self.facts()), 1)
        self.assertEqual(self.overhear.pending_facts(), [])

    def test_unknown_or_double_resolve_is_harmless(self):
        fid = self.pending()
        f.overhear_fact(fid, True)
        self.assertIsNone(f.overhear_fact(fid, True))
        self.assertIsNone(f.overhear_fact(99999, True))
        self.assertEqual(len(self.facts()), 1)

    def test_toggle_persists(self):
        self.assertIsNone(f.overhear_toggle(False))
        self.assertFalse(voice.OVERHEAR)
        self.assertFalse(self.overhear.get_enabled())
        self.assertEqual(self.events[-1], {"type": "overhear", "on": False})
        self.assertIsNone(f.overhear_toggle(True))
        self.assertTrue(voice.OVERHEAR)
        self.assertTrue(self.overhear.get_enabled(default=False))

    def test_toggle_refused_when_env_off(self):
        os.environ["FRIDAY_OVERHEAR"] = "0"
        voice.set_overhear(False)
        error = f.overhear_toggle(True)
        self.assertIsInstance(error, str)
        self.assertIn("FRIDAY_OVERHEAR", error)
        self.assertFalse(voice.OVERHEAR)
        self.assertTrue(self.overhear.get_enabled())  # kalıcı tercih değişmedi
        self.assertEqual(self.events, [])

    def test_restore_honours_saved_value_and_env(self):
        self.overhear.set_enabled(False)
        voice.set_overhear(True)
        f.restore_overhear()
        self.assertFalse(voice.OVERHEAR)  # kayıtlı tercih kapalı
        self.overhear.set_enabled(True)
        f.restore_overhear()
        self.assertTrue(voice.OVERHEAR)
        os.environ["FRIDAY_OVERHEAR"] = "0"  # ortam her zaman kazanır
        voice.set_overhear(False)
        f.restore_overhear()
        self.assertFalse(voice.OVERHEAR)


# --- FRIDAY kancaları (friday.py / voice.py): olaylar sahte kancaya yazılır ------------------------------------
def call(tool, **args):
    return {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": tool, "arguments": args}}]}


class HookBase(unittest.TestCase):
    def setUp(self):
        self.rec = Rec()
        self.ran = []
        for p in (mock.patch.object(f, "UI_EMIT", self.rec), mock.patch.dict(f.TOOLS),
                  mock.patch.object(f, "chat_once", f.chat_once), mock.patch.object(f, "restore_own_window",
                                                                                     lambda: None)):
            p.start()
            self.addCleanup(p.stop)
        f.TOOLS["web_search"] = lambda query: self.ran.append(query) or "1. Hava güneşli"

    def brain(self, replies):
        replies = list(replies)

        def chat_once(model, messages, tools=None, think=None, on_text=None, slot=None):
            msg = dict(replies.pop(0))
            if on_text and msg.get("content"):
                for i in range(0, len(msg["content"]), 5):
                    on_text(msg["content"][i:i + 5])
            return msg
        f.chat_once = chat_once

    def session(self, **kw):
        return f.Session([{"role": "system", "content": "s"}], **kw)


class TestTurnEvents(HookBase):
    def test_respond_turn_sequence(self):
        self.brain([call("web_search", query="istanbul hava durumu"),
                    {"role": "assistant", "content": "Efendim, İstanbul'da hava güneşli. Akşam serinleyecek."}])
        s = self.session()
        with f.TURN_LOCK, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(s.handle("istanbulda hava nasıl"), "responded")
        kinds = self.rec.kinds()
        first_delta = kinds.index("assistant_delta")
        self.assertEqual(kinds[:first_delta], ["user", "state:thinking", "tool", "tool_done", "assistant_start"])
        self.assertEqual(kinds[-2:], ["assistant_end", "state:idle"])
        self.assertTrue(all(k == "assistant_delta" for k in kinds[first_delta:-2]))
        # hız rozeti: cevap bittikten sonra, turun süresi ve araç süresiyle
        self.assertEqual(self.rec.kinds(perf=True)[-3:], ["assistant_end", "perf", "state:idle"])
        badge = next(e for e in self.rec.events if e["type"] == "perf")
        self.assertEqual(badge["kind"], "model")
        self.assertIsInstance(badge["total_ms"], int)
        self.assertIn("tools_ms", badge)
        ev = [e for e in self.rec.events if e["type"] != "perf"]
        self.assertEqual(ev[0], {"type": "user", "text": "istanbulda hava nasıl", "who": None, "source": "text"})
        self.assertEqual(ev[2], {"type": "tool", "name": "web_search", "detail": "istanbul hava durumu",
                                 "args": "query: istanbul hava durumu"})
        self.assertIsInstance(ev[3].pop("ms"), int)
        self.assertEqual(ev[3], {"type": "tool_done", "name": "web_search", "result": "1. Hava güneşli",
                                 "output": "1. Hava güneşli"})
        end = ev[-2]
        self.assertEqual(end["text"], s.messages[-1]["content"])
        self.assertEqual(end["text"], "Efendim, İstanbul'da hava güneşli. Akşam serinleyecek.")
        streamed = "".join(e["text"] for e in ev if e["type"] == "assistant_delta")
        self.assertEqual(streamed.strip(), end["text"])
        self.assertEqual(self.ran, ["istanbul hava durumu"])

    def test_independent_read_tools_run_in_parallel(self):
        seen = []

        def slow(query):
            seen.append((query, getattr(f.UI_THREAD, "active", None)))
            time.sleep(0.4)
            return f"sonuç {query}"
        f.TOOLS["web_search"] = slow
        two = {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "web_search", "arguments": {"query": "a"}}},
            {"function": {"name": "web_search", "arguments": {"query": "b"}}}]}
        self.brain([two, {"role": "assistant", "content": "Efendim, ikisine de baktım."}])
        s = self.session()
        f.UI_THREAD.active = True
        try:
            start = time.monotonic()
            with f.TURN_LOCK, contextlib.redirect_stdout(io.StringIO()):
                s.handle("a ve b'yi ara")
            took = time.monotonic() - start
        finally:
            f.UI_THREAD.active = False
        self.assertLess(took, 0.75)  # sırayla olsa 0.8 sn
        self.assertEqual(sorted(seen), [("a", True), ("b", True)])  # arayüz turu bilgisi işçilere taşındı
        tool_msgs = [m["content"] for m in s.messages if m.get("role") == "tool"]
        self.assertIn("sonuç a", tool_msgs[-2])  # sonuçlar çağrı sırasıyla (güvenilmez veri işaretiyle)
        self.assertIn("sonuç b", tool_msgs[-1])

    def test_stop_skips_parallel_calls_not_started(self):
        import turn
        seen = []

        def slow(query):
            seen.append(query)
            turn.CANCEL.set()  # ilk arama sürerken Durdur'a basıldı
            time.sleep(0.2)
            return f"sonuç {query}"
        f.TOOLS["web_search"] = slow
        many = {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "web_search", "arguments": {"query": str(i)}}} for i in range(8)]}
        self.brain([many, {"role": "assistant", "content": "Efendim."}])
        s = self.session()
        with mock.patch.object(turn, "PARALLEL_MAX", 2), f.TURN_LOCK, contextlib.redirect_stdout(io.StringIO()):
            try:
                s.handle("8 şey ara")
            finally:
                turn.CANCEL.clear()
        self.assertLessEqual(len(seen), 2)  # başlamış olanlar biter, kalan 6 arama hiç çalışmaz

    def test_tool_error_still_done(self):
        f.TOOLS["web_search"] = lambda query: 1 / 0
        self.brain([call("web_search", query="x"), {"role": "assistant", "content": "Efendim, arama başarısız oldu."}])
        with f.TURN_LOCK, contextlib.redirect_stdout(io.StringIO()):
            self.session().handle("ara")
        kinds = self.rec.kinds()
        self.assertEqual(kinds[2:4], ["tool", "tool_done"])

    def test_brain_error_ends_message(self):
        def down(*a, **k):
            raise OSError("bağlantı reddedildi")
        f.chat_once = down
        with f.TURN_LOCK, contextlib.redirect_stdout(io.StringIO()):
            reply = self.session().handle("merhaba")
        self.assertEqual(self.rec.kinds(), ["user", "state:thinking", "assistant_start", "assistant_end", "state:idle"])
        self.assertIn("beyne ulaşamadım", self.rec.events[3]["text"])

    def test_guest_turn_has_who(self):
        person = {"pid": "ayse", "name": "Ayşe", "address": "Ayşe Hanım", "level": 1}
        with mock.patch.object(f, "speaking_person", lambda w, s=None: (True, person)):
            self.brain([{"role": "assistant", "content": "Merhaba Ayşe Hanım."}])
            with f.TURN_LOCK, contextlib.redirect_stdout(io.StringIO()):
                self.session().handle("merhaba", heard=True)
        f.PERSON_CHATS.pop("ayse", None)
        ev = self.rec.events
        self.assertEqual(ev[0], {"type": "user", "text": "merhaba", "who": "Ayşe", "source": "voice"})
        self.assertEqual([e.get("who") for e in ev if e["type"].startswith("assistant_") and "who" in e],
                         ["Ayşe", "Ayşe"])

    def test_shortcut_reply_is_a_message(self):
        with f.TURN_LOCK, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.session().handle("saat kaç"), "done")
        self.assertEqual(self.rec.kinds(), ["user", "state:thinking", "assistant_start", "assistant_delta",
                                            "assistant_end", "state:idle"])
        self.assertTrue(self.rec.events[4]["text"].startswith("Efendim, saat"))

    def test_ui_bye_ends_conversation_but_console_bye_quits(self):
        s = self.session()
        s.messages.append({"role": "user", "content": "eski"})
        with f.TURN_LOCK, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(s.handle("çık"), "quit")  # konsolda eskisi gibi kapanır
            self.assertEqual(len(s.messages), 2)
            self.assertEqual(s.handle("çık", from_ui=True), "bye")  # arayüzden FRIDAY kapatılmaz
        self.assertEqual(len(s.messages), 1)
        self.assertIn({"type": "assistant_end", "text": "Görüşürüz Efendim.", "who": None}, self.rec.events)

    def test_rating_is_notice_not_message(self):
        s = self.session()
        s.last_id = f.log("assistant", "deneme")
        with f.TURN_LOCK, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(s.handle("+"), "done")
        self.assertEqual(self.rec.kinds(), ["notice"])

    def test_risky_command_not_asked_on_ui_thread(self):
        out = []

        def work():
            f.UI_THREAD.active = True
            out.append(f.confirm("terminal komutu", "Remove-Item C:\\deneme.txt"))
            out.append(f.confirm("terminal komutu", "Get-Date"))
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(f, "AUTO_RUN", True):
            t = threading.Thread(target=work)
            t.start()
            t.join(5)
        self.assertEqual(out, [False, True])  # input() (koruma) hiç çağrılmadı
        self.assertEqual(self.rec.kinds(), ["notice"])
        self.assertFalse(getattr(f.UI_THREAD, "active", False))  # sadece o iş parçacığında

    def test_tool_detail_is_short_and_safe(self):
        d = f.tool_detail
        self.assertEqual(d({"text": "gizli mektup içeriği"}), "")
        self.assertEqual(d({"code": "print(open('x').read())"}), "")
        self.assertEqual(d({"fact": "şifrem 1234"}), "")
        self.assertEqual(d({"url": "https://site.com/a/b?token=abc123&x=1#y"}), "https://site.com/a/b")
        self.assertEqual(d({"path": "C:\\Users\\ornek\\friday\\google_token.json", "start": 1}),
                         "C:\\Users\\ornek\\friday\\google_token.json")
        bearer = d({"command": "curl -H 'Authorization: Bearer abcDEF123456' https://api.x.com"})
        self.assertNotIn("abcDEF123456", bearer)
        self.assertNotIn("sk-ant-api03-abcdefghij1234567890", d({"command": "echo sk-ant-api03-abcdefghij1234567890"}))
        self.assertNotIn("hunter2", d({"command": "set password=hunter2"}))
        self.assertLessEqual(len(d({"query": "uzun " * 100})), 80)
        self.assertEqual(d(None), "")
        self.assertEqual(d({"query": "  çok   boşluk\nsatır "}), "çok boşluk satır")

    def test_presence_names(self):
        w = types.SimpleNamespace(available=True, people_recent=lambda s=20: {"owner", "ayse", "silinmis"})
        with mock.patch.object(f, "people", lambda: {"ayse": {"name": "Ayşe"}}):
            self.assertEqual(f.ui_presence(w), {"camera": True, "people": ["Efendim", "Ayşe"]})
        w.available = False
        self.assertEqual(f.ui_presence(w), {"camera": False, "people": []})
        self.assertEqual(f.ui_presence(None), {"camera": False, "people": []})

    def test_stopped_reply_not_spoken_further(self):
        spk = types.SimpleNamespace(stops=0, said=[])
        spk.say = spk.said.append
        s = f.ReplyStream(spk)
        with contextlib.redirect_stdout(io.StringIO()):
            s.feed("Efendim, birinci cümle. ")
            spk.stops += 1  # arayüzden "durdur"
            s.feed("İkinci cümle. Üçüncü cümle. ")
            text = s.finish()
        self.assertEqual(len(spk.said), 1)
        self.assertIn("Üçüncü cümle.", text)  # yazı akmaya devam eder


class TestStopButton(HookBase):
    def stop_on(self, text):
        """Model `text` parçasını akıtırken Durdur'a basılmış gibi."""
        def on_text_hook(model, messages, tools=None, think=None, on_text=None, slot=None):
            msg = dict(self.replies.pop(0))
            for i in range(0, len(msg.get("content") or ""), 5):
                if text is not None and i >= msg["content"].index(text):
                    f.CANCEL.set()
                on_text(msg["content"][i:i + 5])
            if msg.get("tool_calls") and text is None:
                f.CANCEL.set()
            return msg
        f.chat_once = on_text_hook
        self.addCleanup(f.CANCEL.clear)

    def test_stop_while_streaming_keeps_partial_and_drops_turn(self):
        self.replies = [{"role": "assistant", "content": "Efendim, birinci cümle. İkinci cümle uzun uzun devam eder."}]
        self.stop_on("İkinci")
        spk = types.SimpleNamespace(stops=0, said=[], stopped=0)
        spk.say = spk.said.append
        spk.stop = lambda: setattr(spk, "stopped", spk.stopped + 1)
        s = self.session(speaker=spk)
        with f.TURN_LOCK, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(s.handle("anlat"), "done")
        end = [e for e in self.rec.events if e["type"] == "assistant_end"]
        self.assertEqual(len(end), 1)
        self.assertEqual(end[0]["text"], "Efendim, birinci cümle. (durduruldu)")
        self.assertEqual(self.rec.kinds()[-1], "state:idle")
        self.assertEqual(s.messages, [{"role": "system", "content": "s"}])  # yarım tur geçmişte kalmaz
        self.assertGreaterEqual(spk.stopped, 1)

    def test_stop_before_tool_runs_nothing(self):
        self.replies = [call("web_search", query="x"), {"role": "assistant", "content": "Efendim, buldum."}]
        self.stop_on(None)  # model araç çağrısını bitirince basıldı
        s = self.session()
        with f.TURN_LOCK, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(s.handle("ara"), "done")
        self.assertEqual(self.ran, [])
        self.assertNotIn("tool", self.rec.kinds())
        self.assertEqual([e["text"] for e in self.rec.events if e["type"] == "assistant_end"], ["(durduruldu)"])
        self.assertEqual(len(s.messages), 1)

    def test_next_turn_not_cancelled(self):
        f.CANCEL.set()  # boştayken basılan Durdur sonraki soruyu kesmesin
        self.addCleanup(f.CANCEL.clear)
        self.brain([{"role": "assistant", "content": "Efendim, tamam."}])
        with f.TURN_LOCK, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.session().handle("merhaba"), "responded")

    def test_stop_while_listening_returns_nothing(self):
        def record(**k):
            voice.stop_listening()  # kullanıcı dinlerken Durdur'a bastı
            self.assertTrue(k["stop"]())
            return np.zeros(16000, np.int16)
        with mock.patch.object(voice, "record", record):
            self.assertEqual(voice.listen(), "")
        with mock.patch.object(voice, "record", lambda **k: None):
            voice.listen()
        self.assertFalse(voice._listen_stop.is_set())  # her dinleme temiz başlar


class TestTurnLock(HookBase):
    def test_ui_and_main_loop_never_respond_at_once(self):
        """Ana döngü (TURN_LOCK + handle) ve arayüz iş parçacığı (ui_loop) aynı anda girdi alır."""
        active, peak, users = [0], [0], []
        guard = threading.Lock()

        def chat_once(model, messages, tools=None, think=None, on_text=None, slot=None):
            with guard:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            try:
                time.sleep(0.15)
                users.append(messages[-1]["content"].split("\n")[0])
                text = "Efendim, tamam."
                on_text and on_text(text)
                return {"role": "assistant", "content": text}
            finally:
                with guard:
                    active[0] -= 1
        f.chat_once = chat_once
        s = self.session()
        with contextlib.redirect_stdout(io.StringIO()):
            worker = threading.Thread(target=s.ui_loop, daemon=True)
            worker.start()
            for i in range(3):
                s.inbox.put(("text", f"arayüz {i}"))

            def main_loop():
                for i in range(3):
                    with f.TURN_LOCK:
                        s.handle(f"konsol {i}")
            m = threading.Thread(target=main_loop)
            m.start()
            m.join(10)
            self.assertTrue(wait_until(lambda: len(users) == 6, 10), users)
            s.inbox.put(None)
            worker.join(5)
        self.assertEqual(peak[0], 1)
        self.assertEqual(sorted(users), sorted([f"arayüz {i}" for i in range(3)] + [f"konsol {i}" for i in range(3)]))
        # hepsi aynı (sahibin) geçmişinde, sırayla: her kullanıcı mesajının hemen ardından cevabı gelir
        roles = [m["role"] for m in s.messages[1:]]
        self.assertEqual(roles, ["user", "assistant"] * 6)
        self.assertFalse(worker.is_alive())


class TestMainWithUI(unittest.TestCase):
    """Gerçek main(): sahte klavye, sahte beyin, kamera/ses yok. Arayüz sunucusu geçici portta açılır, pencere açılmaz."""

    def test_console_and_ui_share_conversation(self):
        import improve
        inputs, opened, peak, active, seen = queue.Queue(), [], [0], [0], []
        guard = threading.Lock()

        def fake_input(prompt=""):
            v = inputs.get(timeout=30)
            if v is EOFError:
                raise EOFError
            return v

        def chat_once(model, messages, tools=None, think=None, on_text=None, slot=None):
            with guard:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            try:
                time.sleep(0.2)
                seen.append((messages[-1]["content"].split("\n")[0], id(messages)))
                text = "Efendim, tamam."
                on_text and on_text(text)
                return {"role": "assistant", "content": text}
            finally:
                with guard:
                    active[0] -= 1
        saved_live = dict(f.LIVE)
        patches = [mock.patch("builtins.input", fake_input), mock.patch.object(f, "chat_once", chat_once),
                   mock.patch.object(f, "backup_db", lambda: None),
                   mock.patch.object(f.reminders, "start", lambda on_due: None),
                   mock.patch.object(f.bridge, "start", lambda **kw: None),
                   mock.patch.object(f.channels, "start_channels", lambda: None),
                   mock.patch.object(f.workflows, "start_scheduler", lambda: None),
                   mock.patch.object(f.automation, "start_watcher", lambda: None),
                   mock.patch.object(improve, "due", lambda: False),
                   mock.patch.object(ui, "PORTS", [0]),
                   mock.patch.object(f, "CARD_SOURCES", []),  # kartlar gerçek Google/Spotify'a gitmesin
                   mock.patch.object(ui, "open_window", lambda: opened.append(ui.url()) or True)]
        patches += [mock.patch.object(f, n, getattr(f, n)) for n in ("face", "announce", "ask_yes_no", "OWN_WINDOW")]
        for p in patches:
            p.start()
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                t = threading.Thread(target=f.main, args=(["friday", "--yuzsuz"],), daemon=True)
                t.start()
                self.assertTrue(wait_until(lambda: "send" in ui.handlers, 15), out.getvalue())
                port, token = ui._port, ui._token
                c = SSE(port, token)
                self.assertEqual(c.event()["type"], "history")

                def post(text):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    conn.request("POST", "/api/send", json.dumps({"text": text}),
                                 {"X-Friday-Token": token, "Content-Type": "application/json",
                                  "Origin": f"http://127.0.0.1:{port}"})
                    status = conn.getresponse().status
                    conn.close()
                    return status
                self.assertEqual(post("arayüzden selam"), 200)
                inputs.put("konsoldan selam")  # ana döngü input()'ta beklerken arayüz turu da işlenir
                self.assertEqual(post("ikinci"), 200)
                ends, users = [], []
                while len(ends) < 3:
                    e = c.event()
                    if e["type"] == "user":
                        users.append(e["text"])
                    elif e["type"] == "assistant_end":
                        ends.append(e["text"])
                c.close()
                turns = list(seen)  # kapanıştaki oturum özeti ayrı bir listeyle sorulur, sayılmaz
                inputs.put(EOFError)
                t.join(15)
        finally:
            for p in reversed(patches):
                p.stop()
            f.LIVE.update(saved_live)
        self.assertFalse(t.is_alive(), out.getvalue())
        self.assertEqual(peak[0], 1)  # iki respond() hiç aynı anda çalışmadı
        self.assertEqual(sorted(users), ["arayüzden selam", "ikinci", "konsoldan selam"])
        self.assertEqual(ends, ["Efendim, tamam."] * 3)
        self.assertEqual(len(turns), 3)
        self.assertEqual(len({mid for _, mid in turns}), 1)  # hepsi aynı sahip konuşmasında
        self.assertEqual(len(opened), 1)  # tepsi modu değil: pencere bir kez açıldı
        self.assertIn("?t=", opened[0])
        self.assertIn(f"Arayüz: http://127.0.0.1:{port}/?t=", out.getvalue())
        self.assertIsNone(ui.url())  # main bitince sunucu kapandı
        self.assertIs(f.UI_EMIT, f._no_ui)
        self.assertEqual(ui.handlers, {})

    def test_arayuzsuz_flag(self):
        import improve
        patches = [mock.patch("builtins.input", side_effect=EOFError), mock.patch.object(f, "backup_db", lambda: None),
                   mock.patch.object(f.reminders, "start", lambda on_due: None),
                   mock.patch.object(f.bridge, "start", lambda **kw: None),
                   mock.patch.object(f.channels, "start_channels", lambda: None),
                   mock.patch.object(f.workflows, "start_scheduler", lambda: None),
                   mock.patch.object(f.automation, "start_watcher", lambda: None),
                   mock.patch.object(improve, "due", lambda: False),
                   mock.patch.object(ui, "start", side_effect=AssertionError("arayüz açılmamalı"))]
        patches += [mock.patch.object(f, n, getattr(f, n)) for n in ("face", "announce", "ask_yes_no", "OWN_WINDOW")]
        saved_live = dict(f.LIVE)
        for p in patches:
            p.start()
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                f.main(["friday", "--yuzsuz", "--arayuzsuz"])
        finally:
            for p in reversed(patches):
                p.stop()
            f.LIVE.update(saved_live)
        self.assertNotIn("Arayüz:", out.getvalue())
        self.assertIs(f.UI_EMIT, f._no_ui)


class TestMedia(ServerBase):
    def get(self, path, token=True, host=None):
        if token:
            path += "?t=" + (self.token if token is True else token)
        return self.req("GET", path, host=host)

    def test_media_served_with_token_only(self):
        jpg = b"\xff\xd8\xff\xe0sahte-jpeg"
        link = ui.add_media(jpg)
        self.assertRegex(link, r"^/api/media/[0-9a-f]{16}$")
        status, h, body = self.get(link)
        self.assertEqual((status, body), (200, jpg))
        self.assertEqual(h["content-type"], "image/jpeg")
        self.assertEqual(h["cache-control"], "no-store")
        self.assertEqual(h["x-content-type-options"], "nosniff")
        self.assertNotIn("access-control-allow-origin", h)
        self.assertEqual(self.get(link, token=False)[0], 403)
        self.assertEqual(self.get(link, token="yanlis")[0], 403)
        self.assertEqual(self.get(link, host="evil.com")[0], 403)
        self.assertEqual(self.get(link, host=f"evil.com:{self.port}")[0], 403)
        self.assertEqual(self.get("/api/media/0123456789abcdef")[0], 404)
        self.assertEqual(self.get("/api/media/")[0], 404)
        png = ui.add_media(b"\x89PNG....", "image/png")
        self.assertEqual(self.get(png)[1]["content-type"], "image/png")

    def test_only_image_types(self):
        for mime in ("text/html", "image/svg+xml", "application/javascript"):
            with self.assertRaises(ValueError):
                ui.add_media(b"<script>alert(1)</script>", mime)

    def test_eviction_after_20(self):
        links = [ui.add_media(bytes([i])) for i in range(21)]
        self.assertEqual(self.get(links[0])[0], 404)
        self.assertEqual(self.get(links[1])[2], bytes([1]))
        self.assertEqual(self.get(links[-1])[2], bytes([20]))
        self.assertEqual(len(ui._media), 20)

    def test_media_cleared_on_restart(self):
        link = ui.add_media(b"x")
        ui.stop()
        self.url = ui.start(ports=[0])
        self.port, self.token = ui._port, ui._token
        self.assertEqual(self.get(link)[0], 404)


class TestCardsAndPanelsStream(ServerBase):
    def test_cards_dedup_and_replay_panels_not_replayed(self):
        c = self.sse()
        c.until("state")
        items = [{"kind": "music", "title": "Çalıyor", "lines": ["Şarkı - Sanatçı (çalıyor)"], "ask": ""}]
        ui.emit({"type": "cards", "items": items})
        ui.emit({"type": "cards", "items": list(items)})  # aynısı: tekrar yollanmaz
        ui.emit({"type": "panel", "id": "p1", "kind": "text", "title": "Çıktı", "content": "x", "lang": "", "url": ""})
        ui.emit({"type": "notice", "text": "işaret"})
        got = c.until("notice")
        self.assertEqual([e["type"] for e in got], ["cards", "panel", "notice"])
        self.assertEqual(got[0], {"type": "cards", "items": items})
        c2 = self.sse()  # sonradan açılan pencere: kartlar durumla birlikte gelir, panel gelmez
        ui.emit({"type": "notice", "text": "işaret"})
        first = c2.until("notice")
        self.assertEqual([e["type"] for e in first], ["history", "state", "cards", "notice"])
        self.assertEqual(first[2]["items"], items)
        ui.emit({"type": "cards", "items": []})  # sahip yok: boşaltma da bir değişiklik
        self.assertEqual(c.until("cards")[-1], {"type": "cards", "items": []})


class TestToolDone(HookBase):
    PERSON = {"pid": "ayse", "name": "Ayşe", "address": "Ayşe Hanım", "level": 1}

    def run_tool(self, tool, person=None, **args):
        self.brain([call(tool, **args), {"role": "assistant", "content": "Efendim, tamam."}])
        with contextlib.redirect_stdout(io.StringIO()):
            f.respond("yap", [{"role": "system", "content": "s"}], person=person)
        f.PERSON_CHATS.pop("ayse", None)
        return [e for e in self.rec.events if e["type"] == "tool_done"][-1]

    def test_owner_gets_duration_and_masked_truncated_result(self):
        def tool(query):
            time.sleep(0.05)
            return ("password=hunter2 Authorization: Bearer abcDEF123456 https://site.com/a?token=gizli123&x=1 "
                    "sk-ant-api03-abcdefghij1234567890 " + "uzun\n\n  satır " * 200)
        f.TOOLS["web_search"] = tool
        done = self.run_tool("web_search", query="x")
        self.assertGreaterEqual(done["ms"], 40)
        self.assertNotIn("ok", done)
        r = done["result"]
        self.assertLessEqual(len(r), 600)
        self.assertTrue(r.endswith("…"))
        for secret in ("hunter2", "abcDEF123456", "gizli123", "sk-ant-api03-abcdefghij1234567890", "\n", "  "):
            self.assertNotIn(secret, r)
        self.assertIn("https://site.com/a", r)

    def test_tool_error_and_blocked_are_not_ok(self):
        f.TOOLS["web_search"] = lambda query: 1 / 0
        done = self.run_tool("web_search", query="x")
        self.assertIs(done["ok"], False)
        self.assertTrue(done["result"].startswith("Araç hatası"))
        f.TOOLS["web_search"] = lambda query: "Hata: Google 500"
        self.assertIs(self.run_tool("web_search", query="x")["ok"], False)
        with mock.patch.object(f, "check_call", lambda p, n, a: "ENGELLENDİ: izin yok"):
            done = self.run_tool("web_search", person=self.PERSON, query="x")
        self.assertIs(done["ok"], False)
        self.assertNotIn("result", done)

    def test_guest_turn_has_no_result(self):
        with mock.patch.object(f, "check_call", lambda p, n, a: None):
            done = self.run_tool("web_search", person=self.PERSON, query="x")
        self.assertEqual(self.ran, ["x"])
        self.assertEqual(set(done), {"type", "name", "ms"})

    def test_clipboard_never_shown(self):
        f.TOOLS["get_clipboard"] = lambda: "kopyalanan gizli metin"
        done = self.run_tool("get_clipboard")
        self.assertNotIn("result", done)

    def test_preview_strips_url_queries(self):
        self.assertEqual(f.ui_preview("bak: http://a.com/yol?x=1#frag ve https://b.org"),
                         "bak: http://a.com/yol ve https://b.org")
        self.assertEqual(f.ui_preview("  a \n b  "), "a b")


class TestPanels(HookBase):
    PERSON = TestToolDone.PERSON

    def setUp(self):
        super().setUp()
        self.media = []
        frame = np.zeros((48, 64, 3), np.uint8)
        frame[:, :, 2] = 200  # BGR: kırmızı
        self.folder = Path(tempfile.mkdtemp(prefix="friday_ui_foto_"))
        watcher = types.SimpleNamespace(available=True, snapshot=lambda: frame)
        for p in (mock.patch.object(f, "UI_MEDIA", lambda data: self.media.append(data) or f"/api/media/m{len(self.media)}"),
                  mock.patch.dict(f.LIVE, watcher=watcher), mock.patch.object(f, "pictures_dir", lambda: self.folder),
                  mock.patch.object(f.os, "startfile", lambda p: None, create=True),
                  mock.patch.object(f, "check_call", lambda p, n, a: None)):
            p.start()
            self.addCleanup(p.stop)

    def panels(self, tool, person=None, **args):
        self.rec.events.clear()
        self.brain([call(tool, **args), {"role": "assistant", "content": "Efendim, tamam."}])
        with contextlib.redirect_stdout(io.StringIO()):
            f.respond("yap", [{"role": "system", "content": "s"}], person=person)
        f.PERSON_CHATS.pop("ayse", None)
        kinds = [e["type"] for e in self.rec.events]
        got = [e for e in self.rec.events if e["type"] == "panel"]
        if got:  # panel aracın içinde/hemen sonunda, tool_done'dan önce
            self.assertLess(kinds.index("panel"), kinds.index("tool_done"))
        for p in got:
            self.assertRegex(p["id"], r"^p\d+$")
            self.assertEqual(set(p), {"type", "id", "kind", "title", "content", "lang", "url"})
        return got

    def test_camera_images(self):
        (p,) = self.panels("take_photo")
        self.assertEqual((p["kind"], p["url"]), ("image", "/api/media/m1"))
        self.assertRegex(p["title"], r"^Fotoğraf — \d\d:\d\d$")
        self.assertTrue(self.media[0].startswith(b"\xff\xd8"))
        self.assertEqual(self.media[0], next(self.folder.glob("foto_*.jpg")).read_bytes())
        (p,) = self.panels("look_at_camera")
        self.assertEqual((p["kind"], p["title"], p["url"]), ("image", "Kamera", "/api/media/m2"))
        self.assertTrue(self.media[1].startswith(b"\xff\xd8"))

    def test_screen_and_image_file(self):
        from PIL import Image
        with mock.patch.object(f, "screenshot", lambda: Image.new("RGB", (3200, 1800), "white")):
            (p,) = self.panels("look_at_screen")
        self.assertEqual(p["title"], "Ekran")
        self.assertEqual(Image.open(io.BytesIO(self.media[-1])).size, (1600, 900))
        png = self.folder / "resim.png"
        Image.new("RGBA", (20, 10), (0, 0, 255, 128)).save(png)
        (p,) = self.panels("look_at_image", path=str(png))
        self.assertEqual(p["title"], "resim.png")
        self.assertEqual(Image.open(io.BytesIO(self.media[-1])).format, "JPEG")
        gif = self.folder / "hareket.gif"
        Image.new("RGB", (5, 5)).save(gif)
        self.assertEqual(self.panels("look_at_image", path=str(gif)), [])

    def test_vision_still_gets_the_frame(self):
        from PIL import Image
        seen = []
        with mock.patch.object(f, "_vision", lambda image, q, hint="": seen.append(image) or "kırmızı"):
            self.panels("look_at_camera")
        self.assertEqual((seen[0].size, seen[0].getpixel((0, 0))), ((64, 48), (200, 0, 0)))
        shown = Image.open(io.BytesIO(self.media[-1]))
        self.assertEqual((shown.format, shown.size), ("JPEG", (64, 48)))

    def test_text_panels(self):
        f.TOOLS.update(
            google_events=lambda days="7": "04.11 Çar 10:00 Toplantı\n04.11 Çar 15:00 Dişçi",
            read_mail=lambda query="", count="5": "[a1] [OKUNMAMIŞ] Tue | Ali <ali@x.com> | Fatura\n    özet",
            open_mail=lambda mail_id: "Kimden: Ali\nKime: ben\nTarih: bugün\nKonu: Fatura Ekim\n\nmerhaba",
            ask_coder=lambda task: "import os\n\ndef f():\n    pass",
            run_python=lambda code: "satır\n" * 200)
        (p,) = self.panels("google_events", days="1")
        self.assertEqual((p["kind"], p["title"], p["content"]), ("list", "Takvim", "04.11 Çar 10:00 Toplantı\n04.11 Çar 15:00 Dişçi"))
        (p,) = self.panels("read_mail", query="is:unread")
        self.assertEqual((p["kind"], p["title"]), ("list", "Mailler"))
        (p,) = self.panels("open_mail", mail_id="a1")
        self.assertEqual((p["kind"], p["title"]), ("text", "Fatura Ekim"))
        self.assertIn("merhaba", p["content"])
        (p,) = self.panels("ask_coder", task="kod yaz")
        self.assertEqual((p["kind"], p["title"], p["lang"]), ("code", "Kod", "python"))
        f.TOOLS["ask_coder"] = lambda task: "SELECT * FROM t"
        self.assertEqual(self.panels("ask_coder", task="sql")[0]["lang"], "")
        (p,) = self.panels("run_python", code="x")
        self.assertEqual((p["kind"], p["title"]), ("text", "Çıktı"))
        f.TOOLS["run_python"] = lambda code: "kısa çıktı"
        self.assertEqual(self.panels("run_python", code="x"), [])
        f.TOOLS["open_mail"] = lambda mail_id: "Hata: Google 404"
        self.assertEqual(self.panels("open_mail", mail_id="x"), [])
        f.TOOLS["open_mail"] = lambda mail_id: "gövde"
        self.assertEqual(self.panels("open_mail", mail_id="x")[0]["title"], "Mail")

    def test_no_panels_for_guests_or_without_ui(self):
        f.TOOLS["google_events"] = lambda days="7": "04.11 Çar 10:00 Toplantı"
        for tool in ("take_photo", "look_at_camera", "google_events"):
            self.assertEqual(self.panels(tool, person=self.PERSON), [], tool)
        self.assertEqual(self.media, [])
        with mock.patch.object(f, "UI_MEDIA", None):
            self.assertEqual(self.panels("look_at_camera"), [])
        self.assertFalse(getattr(f.PANELS, "on", False))  # tur dışında panel açılmaz
        f.ui_panel("text", "x", "y")
        self.assertNotIn("panel", [e["type"] for e in self.rec.events])


class TestCards(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="friday_ui_cards_"))
        (tmp / "g.json").write_text("{}")
        (tmp / "s.json").write_text("{}")
        self.quiet = []

        def events(days="7"):
            self.quiet.append(getattr(f.gmail.QUIET, "on", False))
            return "04.11 Çar 10:00 Toplantı — Ofis\n04.11 Çar tüm gün Bayram"
        self.patches = [
            mock.patch.object(f.gmail, "TOKEN_FILE", tmp / "g.json"),
            mock.patch.object(f.spotify, "TOKEN_FILE", tmp / "s.json"),
            mock.patch.object(f.gmail, "google_events", events),
            mock.patch.object(f.gmail, "read_mail", lambda query="", count="5":
                              "[a1] [OKUNMAMIŞ] Tue, 4 Nov | \"Ali Veli\" <ali@x.com> | Fatura\n    özet\n"
                              "[a2] [OKUNMAMIŞ] Tue, 4 Nov | bulten@site.com | Kampanya\n    özet"),
            mock.patch.object(f.gmail, "_api", lambda *a, **k: {"resultSizeEstimate": 7}),
            mock.patch.object(f.spotify, "spotify_now", side_effect=RuntimeError("ağ yok")),  # bozuk kaynak
            mock.patch.object(f.reminders, "list_reminders", lambda: "#3 05.11 09:00: ilaç\n#4 05.11 18:00 (günlük): yürüyüş")]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_builder(self):
        items = f.ui_cards()
        self.assertEqual(items, [
            {"kind": "calendar", "title": "Bugün", "lines": ["10:00 Toplantı — Ofis", "tüm gün Bayram"],
             "ask": "Bugünkü programımı anlat"},
            {"kind": "mail", "title": "7 okunmamış mail", "lines": ["Ali Veli — Fatura", "bulten@site.com — Kampanya"],
             "ask": "Okunmamış maillerimi özetle"},
            {"kind": "reminder", "title": "Hatırlatmalar", "lines": ["05.11 09:00: ilaç", "05.11 18:00 (günlük): yürüyüş"],
             "ask": "Hatırlatmalarımı göster"}])
        self.assertEqual(self.quiet, [True])  # kaynak iş parçacığında Google girişi kapalı
        with mock.patch.object(f.spotify, "spotify_now", lambda: "Şarkı - Sanatçı (çalıyor)"):
            music = [c for c in f.ui_cards() if c["kind"] == "music"]
        self.assertEqual(music, [{"kind": "music", "title": "Çalıyor", "lines": ["Şarkı - Sanatçı (çalıyor)"], "ask": ""}])
        with mock.patch.object(f.spotify, "spotify_now", lambda: "Şu an bir şey çalmıyor."):
            self.assertNotIn("music", [c["kind"] for c in f.ui_cards()])

    def test_missing_tokens_skip_sources(self):
        with mock.patch.object(f.gmail, "TOKEN_FILE", Path(tempfile.gettempdir(), "yok_friday_token.json")), \
                mock.patch.object(f.spotify, "TOKEN_FILE", Path(tempfile.gettempdir(), "yok_spotify_token.json")), \
                mock.patch.object(f.spotify, "spotify_now", side_effect=AssertionError("çağrılmamalı")):
            self.assertEqual([c["kind"] for c in f.ui_cards()], ["reminder"])
        self.assertEqual(self.quiet, [])

    def test_slow_source_dropped(self):
        def slow():
            time.sleep(1)
            return {"kind": "weather", "title": "geç", "lines": [], "ask": ""}
        with mock.patch.object(f, "CARD_SOURCES", [slow, f.card_reminders]):
            start = time.monotonic()
            self.assertEqual([c["kind"] for c in f.ui_cards(timeout=0.2)], ["reminder"])
            self.assertLess(time.monotonic() - start, 0.9)

    def test_background_login_refused(self):
        out = []

        def work():
            f.gmail.QUIET.on = True
            try:
                f.gmail.login()
            except RuntimeError as e:
                out.append(str(e))
        with mock.patch.object(f.gmail, "webbrowser", side_effect=AssertionError("tarayıcı açılmamalı")):
            t = threading.Thread(target=work)
            t.start()
            t.join(5)
        self.assertEqual(len(out), 1)
        self.assertIn("giriş", out[0])

    def test_watch_privacy_blanks_and_restores(self):
        rec, builds = Rec(), []
        alive = iter(["u"] * 4 + [None])
        owner = iter([True, False, False, True])
        fake_ui = types.SimpleNamespace(url=lambda: next(alive))
        watcher = types.SimpleNamespace(available=True, owner_recent=lambda s: next(owner), someone_recent=lambda s: True)
        cards = [{"kind": "reminder", "title": "Hatırlatmalar", "lines": ["x"], "ask": "Hatırlatmalarımı göster"}]
        with mock.patch.object(f, "UI_EMIT", rec), mock.patch.object(f, "ui_cards", lambda: builds.append(1) or cards):
            f.watch_ui_cards(fake_ui, watcher, interval=0)
        self.assertEqual([e["items"] for e in rec.events], [cards, [], [], cards])
        self.assertEqual(builds, [1])  # 10 dk dolmadan yeniden kurulmaz
        self.assertTrue(f.owner_at_screen(None))
        alone = types.SimpleNamespace(available=True, owner_recent=lambda s: False, someone_recent=lambda s: False)
        self.assertTrue(f.owner_at_screen(alone))  # kimse yoksa ekranda yabancı da yok

    def test_watch_survives_builder_error(self):
        rec = Rec()
        alive = iter(["u", "u", None])
        fake_ui = types.SimpleNamespace(url=lambda: next(alive))

        def boom():
            raise RuntimeError("x")
        with mock.patch.object(f, "UI_EMIT", rec), mock.patch.object(f, "ui_cards", boom):
            f.watch_ui_cards(fake_ui, None, interval=0, every=0)
        self.assertEqual(rec.events, [])


class TestVoiceHooks(unittest.TestCase):
    def setUp(self):
        self.rec = Rec()
        p = mock.patch.object(voice, "UI_EMIT", self.rec)
        p.start()
        self.addCleanup(p.stop)

    def test_levels_follow_rms(self):
        rate = 16000  # dilim 800 örnek, 220 Hz'in tam 11 periyodu
        t = np.arange(int(rate * 0.5)) / rate
        tone = (0.25 * 32767 * np.sin(2 * np.pi * 220 * t)).astype(np.int16)
        silence = np.zeros(rate // 2, np.int16)
        lv = voice.levels(np.concatenate([tone, silence]), rate)
        self.assertEqual(len(lv), 20)  # 1 sn, saniyede 20
        self.assertAlmostEqual(lv[5], voice.level(0.25 / np.sqrt(2)), places=2)  # sinüs RMS = genlik/√2
        self.assertTrue(0.7 < lv[5] < 0.85, lv[5])
        self.assertLess(lv[-1], 0.05)  # sessizlikte söner
        self.assertTrue(all(lv[i] >= lv[i + 1] for i in range(10, 19)))  # yavaş düşer, zıplamaz
        self.assertEqual(voice.level(0), 0.0)
        self.assertEqual(voice.level(1), 1.0)

    def test_speak_emits_levels_while_playing(self):
        rate = 20000  # dilim 1000 örnek: 0.3 sn tam 6 seviye
        t = np.arange(int(rate * 0.3)) / rate
        audio = (0.3 * 32767 * np.sin(2 * np.pi * 200 * t)).astype(np.int16)
        chunk = types.SimpleNamespace(audio_int16_bytes=audio.tobytes(), sample_rate=rate)
        fake_piper = types.SimpleNamespace(synthesize=lambda text, cfg: iter([chunk]))
        config = types.ModuleType("piper.config")
        config.SynthesisConfig = lambda **k: None
        played = []
        with mock.patch.dict(sys.modules, {"piper": types.ModuleType("piper"), "piper.config": config}), \
                mock.patch.object(voice, "_load_piper", lambda: fake_piper), \
                mock.patch.object(voice.sd, "play", lambda a, r: played.append((len(a), r))), \
                mock.patch.object(voice.sd, "wait", lambda: None):
            start = time.monotonic()
            voice.speak("Merhaba Efendim.")
            took = time.monotonic() - start
        self.assertEqual(played, [(len(audio), rate)])
        vals = [e["value"] for e in self.rec.events]
        self.assertEqual(self.rec.kinds(), ["level"] * 7)  # 0.3 sn x 20 + sonda 0
        self.assertEqual(vals[-1], 0.0)
        self.assertTrue(all(0.6 < v <= 1 for v in vals[:-1]), vals)
        self.assertGreater(took, 0.25)  # çalma hızında (bir kerede değil)

    def test_no_levels_without_ui(self):
        played = []
        chunk = types.SimpleNamespace(audio_int16_bytes=np.ones(2205, np.int16).tobytes(), sample_rate=22050)
        config = types.ModuleType("piper.config")
        config.SynthesisConfig = lambda **k: None
        with mock.patch.object(voice, "UI_EMIT", voice._no_ui), \
                mock.patch.dict(sys.modules, {"piper": types.ModuleType("piper"), "piper.config": config}), \
                mock.patch.object(voice, "_load_piper", lambda: types.SimpleNamespace(synthesize=lambda t, c: [chunk])), \
                mock.patch.object(voice, "levels", side_effect=AssertionError("arayüz yokken hesaplanmamalı")), \
                mock.patch.object(voice.sd, "play", lambda a, r: played.append(1)), \
                mock.patch.object(voice.sd, "wait", lambda: played.append(2)):
            voice.speak("Merhaba.")
        self.assertEqual(played, [1, 2])

    def test_speaker_reports_speaking_until_queue_drains(self):
        said, gate = [], threading.Event()

        def speak(text, stopped=None):
            gate.wait(2)  # ikinci cümle kuyruğa girene kadar ilki "çalsın"
            said.append(text)
        with mock.patch.object(voice, "speak", speak), mock.patch.object(voice.sd, "stop", lambda: None):
            spk = voice.Speaker()
            spk.say("bir")
            spk.say("iki")
            gate.set()
            spk.wait()
            self.assertTrue(wait_until(lambda: self.rec.events[-1:] == [{"type": "state", "state": "spoken"}]))
            states = [e["state"] for e in self.rec.events]
            self.assertEqual(states[0], "speaking")
            self.assertEqual(states.count("spoken"), 1)
            self.assertEqual(said, ["bir", "iki"])
            n = spk.stops
            spk.stop()
            self.assertEqual(spk.stops, n + 1)

    def test_wake_drops_audio_recorded_during_ui_turn(self):
        calls, heard = [], []

        def record(**k):
            calls.append(k)
            if len(calls) == 1:
                with voice.held():  # bu kayıt sürerken arayüz turu başladı (ve bitti)
                    self.assertTrue(k["stop"]())
                return np.full(voice.RATE, 1, np.int16)
            return np.full(voice.RATE, 2, np.int16)

        def transcribe(model, audio, prompt, beam=1):
            heard.append(int(audio[0]))
            return "Friday saat kaç"
        with mock.patch.object(voice, "record", record), mock.patch.object(voice, "load_tiny", lambda: None), \
                mock.patch.object(voice, "_transcribe", transcribe), \
                mock.patch.object(voice, "_verify", lambda a: ("owner", None)), \
                mock.patch.object(voice.endpoint, "FAST_WORDS", False), \
                mock.patch.object(voice, "_load_whisper", lambda: None), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(voice.wait_for_wake(), "saat kaç")
        self.assertEqual(heard, [2, 2])  # arayüz turu sırasında kaydedilen ses hiç işlenmedi
        self.assertFalse(calls[1]["stop"]())
        self.assertEqual(voice._held[0], 0)

    def test_listen_meters_mic_only_when_listening(self):
        seen = []
        with mock.patch.object(voice, "record", lambda **k: seen.append(k.get("meter")) or None):
            voice.listen()
        self.assertEqual(seen, [True])


class TestConfirmCard(ServerBase):
    """Onay kartı: arayüzden (ya da telefondan) gelen tur konsoldan soru soramaz; pencere açıksa orada sorulur."""

    def setUp(self):
        super().setUp()
        self._hooks = [mock.patch.object(f, "UI_EMIT", ui.emit), mock.patch.object(f, "ask_yes_no", None)]
        for p in self._hooks:
            p.start()
        ui.handlers["confirm"] = f.ui_confirm_answer
        f.CANCEL.clear()
        self.out = []

    def tearDown(self):
        f.CANCEL.clear()
        for p in self._hooks:
            p.stop()
        super().tearDown()

    def ask(self, text="Remove-Item C:\\deneme.txt", tainted=False):
        def work():
            f.UI_THREAD.active, f.TAINT.on = True, tainted
            self.out.append(f.confirm("terminal komutu", text))
        t = threading.Thread(target=work)
        t.start()
        return t

    def answer(self, cid, ok):
        return self.req("POST", "/api/confirm", {"id": cid, "ok": ok})

    def test_approve_and_reject_in_window(self):
        client = self.sse()
        with contextlib.redirect_stdout(io.StringIO()):
            for ok in (True, False):
                t = self.ask()
                card = client.until("confirm")[-1]
                self.assertEqual((card["kind"], card["text"], card["why"]),
                                 ("terminal komutu", "Remove-Item C:\\deneme.txt", "Riskli"))
                self.assertEqual(self.answer(card["id"], ok)[0], 200)
                t.join(5)
                self.assertEqual(client.until("confirm_done")[-1]["id"], card["id"])
        self.assertEqual(self.out, [True, False])
        self.assertIsNone(ui._now["confirm"])

    def test_untrusted_content_reason_is_shown(self):
        client = self.sse()
        with contextlib.redirect_stdout(io.StringIO()):
            t = self.ask("Get-Date", tainted=True)  # riskli değil: sadece güvenilmez içerik yüzünden soruluyor
            card = client.until("confirm")[-1]
            self.assertEqual(card["why"], "İnternetten okunan içerikten sonra")
            self.answer(card["id"], True)
            t.join(5)
        self.assertEqual(self.out, [True])

    def test_no_answer_or_stop_means_no(self):
        client = self.sse()
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(f.uibridge, "CONFIRM_WAIT", 0.4):
            t = self.ask()
            card = client.until("confirm")[-1]
            t.join(5)
            self.assertEqual(self.out, [False])  # süre doldu
            self.assertEqual(self.answer(card["id"], True)[0], 403)  # geç gelen cevap geçersiz
        with contextlib.redirect_stdout(io.StringIO()):
            t = self.ask()
            client.until("confirm")
            f.CANCEL.set()  # Durdur düğmesi
            t.join(5)
        self.assertEqual(self.out, [False, False])

    def test_without_window_command_is_refused(self):
        with contextlib.redirect_stdout(io.StringIO()):
            t = self.ask()
            t.join(5)
        self.assertEqual(self.out, [False])  # kart gösterilemedi: beklemeden reddedildi
        self.assertFalse(f.uibridge._confirms)

    def test_late_window_sees_pending_card(self):
        first = self.sse()
        with contextlib.redirect_stdout(io.StringIO()):
            t = self.ask()
            card = first.until("confirm")[-1]
            late = self.sse()  # yeniden bağlanan / sonradan açılan pencere
            self.assertEqual(late.until("confirm")[-1]["id"], card["id"])
            self.answer(card["id"], False)
            t.join(5)
        self.assertEqual(self.out, [False])

    def test_bad_requests(self):
        self.assertEqual(self.answer("yok", True)[0], 403)  # bekleyen kart yok
        for body in ({"id": "x"}, {"id": "x", "ok": "true"}, {"id": 5, "ok": True}, [1]):
            self.assertEqual(self.req("POST", "/api/confirm", body)[0], 400, body)
        self.assertEqual(self.req("POST", "/api/confirm", {"id": "x", "ok": True}, token=False)[0], 403)
        ui.handlers.clear()
        self.assertEqual(self.answer("x", True)[0], 503)

    def test_owner_must_be_at_the_screen(self):
        s = f.Session([{"role": "system", "content": "s"}])
        slot = {"done": threading.Event(), "ok": None}
        with mock.patch.dict(f.uibridge._confirms, {"k1": slot}):
            with mock.patch.object(f, "keyboard_allowed", lambda w: False):
                self.assertEqual(s.ui_confirm("k1", True), f.KEYBOARD_REFUSED)
            self.assertFalse(slot["done"].is_set())
            with mock.patch.object(f, "keyboard_allowed", lambda w: True):
                self.assertIsNone(s.ui_confirm("k1", True))
            self.assertTrue(slot["done"].is_set() and slot["ok"])


class TestUIHardeningFixes(unittest.TestCase):
    def test_real_index_http11_repeated_get_and_css_invariants(self):
        real_page = BASE / "ui" / "index.html"
        html_txt = real_page.read_text(encoding="utf-8")
        self.assertEqual(html_txt.count("</script>"), 1)
        self.assertNotIn("backdrop-filter", html_txt)
        self.assertIn("z-index: 30", html_txt)
        self.assertIn("max-width: 1520px", html_txt)

        ui.stop()
        orig_page = ui.PAGE
        ui.PAGE = real_page
        try:
            ui.start(ports=[0])
            port = ui._port
            for _ in range(10):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                conn.request("GET", "/", headers={"Host": f"127.0.0.1:{port}"})
                r = conn.getresponse()
                body = r.read()
                conn.close()
                self.assertEqual(r.status, 200)
                self.assertEqual(len(body), len(real_page.read_bytes()))
        finally:
            ui.stop()
            ui.PAGE = orig_page

    def test_uibridge_upload_secret_bypass_corrupt_image_and_value_errors(self):
        import idle
        import rag
        import uibridge
        tmp_up = Path(tempfile.mkdtemp(prefix="friday_up_fix_"))
        orig_up = rag.UPLOADS_DIR
        rag.UPLOADS_DIR = tmp_up
        try:
            for bad_name in (".env.txt", ".env", "  .env.local  "):
                r = uibridge.ui_upload(bad_name, "text/plain", b"SECRET=123")
                self.assertFalse(r["ok"], bad_name)
                self.assertIn("Güvenlik", r["error"])
            self.assertEqual(list(tmp_up.iterdir()), [])

            r_img = uibridge.ui_upload("broken.png", "image/png", b"\x89PNG\r\n\x1a\nbroken")
            self.assertFalse(r_img["ok"])
            self.assertIn("Görsel okunamadı", r_img["error"])
            self.assertEqual(list(tmp_up.iterdir()), [])

            with mock.patch.object(uibridge.mind, "run_cognitive_cycle", side_effect=idle.Yield()):
                r_y = uibridge.ui_action("mind_think_now", {})
            self.assertFalse(r_y["ok"])
            self.assertEqual(r_y["status"], 409)

            for act, args in (
                ("mcp_add", {"name": ""}),
                ("invoice_draft", {"customer": ""}),
                ("workflow_create", {"name": ""}),
            ):
                r_v = uibridge.ui_action(act, args)
                self.assertFalse(r_v["ok"], act)
                self.assertEqual(r_v["status"], 400, act)
        finally:
            rag.UPLOADS_DIR = orig_up
            shutil.rmtree(tmp_up, ignore_errors=True)

    def test_bridgeproto_transfer_encoding_and_non_dict_json(self):
        import secrets
        from mobile import bridgeproto as proto
        sec = secrets.token_hex(32).encode()
        srv = proto.serve(sec, {"ping": lambda a: "ok"}, 0, "127.0.0.1", name="pc")
        port = srv.server_address[1]
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            conn.request("POST", "/ping", b"0\r\n\r\n", {"Transfer-Encoding": "chunked"})
            r_te = conn.getresponse()
            r_te.read()
            conn.close()
            self.assertEqual(r_te.status, 411)

            body = b"[1, 2, 3]"
            ts, nonce = str(int(time.time())), secrets.token_hex(16)
            sig = proto.sign(sec, "POST", "/do", ts, nonce, body)
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            conn.request("POST", "/do", body, {
                "Content-Type": "application/json",
                "X-Bridge-Ts": ts,
                "X-Bridge-Nonce": nonce,
                "X-Bridge-Sig": sig,
            })
            r_arr = conn.getresponse()
            r_arr.read()
            conn.close()
            self.assertEqual(r_arr.status, 400)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
