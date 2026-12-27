"""Köprü protokolü (bridgeproto.py) + telefon tarafı (bridge.py): yerel döngü (127.0.0.1) sunucu, sahte işler."""
import importlib.util
import json
import secrets
import sys
import tempfile
import time
import types
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

MOBILE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(MOBILE))

import bridgeproto as proto  # noqa: E402
import core  # noqa: E402

# Kök bridge.py ile sys.modules["bridge"] çakışmasını önlemek için mobile/bridge.py doğrudan yüklenir
_spec = importlib.util.spec_from_file_location("mobile_bridge", MOBILE / "bridge.py")
bridge = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bridge)

SECRET = secrets.token_hex(32).encode()


def raw_post(port, path, body, headers):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def signed(path, body, secret=SECRET, ts=None, nonce=None):
    ts = str(int(time.time() if ts is None else ts))
    nonce = nonce or secrets.token_hex(16)
    return {"X-Bridge-Ts": ts, "X-Bridge-Nonce": nonce, "X-Bridge-Sig": proto.sign(secret, "POST", path, ts, nonce, body)}


class Protocol(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.srv = proto.serve(SECRET, {"echo": lambda a: self.calls.append(a) or f"ok:{a}"}, 0, "127.0.0.1",
                               on_sync=lambda p: {"got": len(p.get("facts", []))}, name="test")
        self.port = self.srv.server_address[1]

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def test_good_call_and_allowlist(self):
        r = proto.call("127.0.0.1", self.port, SECRET, "/do", {"action": "echo", "arg": "x"})
        self.assertEqual(r["result"], "ok:x")
        r = proto.call("127.0.0.1", self.port, SECRET, "/do", {"action": "shell", "arg": "rm -rf /"})
        self.assertIn("error", r)
        self.assertEqual(r["allowed"], ["echo"])
        self.assertEqual(self.calls, ["x"])
        self.assertEqual(proto.call("127.0.0.1", self.port, SECRET, "/sync", {"facts": [1, 2]}), {"got": 2})

    def test_bad_signature(self):
        with self.assertRaises(RuntimeError):
            proto.call("127.0.0.1", self.port, secrets.token_hex(32).encode(), "/do", {"action": "echo"})
        body = b'{"action": "echo", "arg": "y"}'
        h = signed("/do", body)
        self.assertEqual(raw_post(self.port, "/do", body.replace(b"y", b"z"), h), 401)  # gövde değişti
        self.assertEqual(raw_post(self.port, "/do", body, {}), 401)
        self.assertEqual(self.calls, [])

    def test_replay_and_stale(self):
        body = b'{"action": "echo", "arg": "y"}'
        h = signed("/do", body)
        self.assertEqual(raw_post(self.port, "/do", body, h), 200)
        self.assertEqual(raw_post(self.port, "/do", body, h), 401)  # aynı nonce
        self.assertEqual(raw_post(self.port, "/do", body, signed("/do", body, ts=time.time() - 600)), 401)
        self.assertEqual(self.calls, ["y"])

    def test_public_ip_rejected(self):
        for ip in ("8.8.8.8", "1.1.1.1", "0.0.0.0", "2001:4860::1"):
            self.assertFalse(proto.private_ip(ip), ip)
        for ip in ("192.168.1.5", "10.0.0.2", "172.16.4.4", "127.0.0.1", "fe80::1", "::ffff:192.168.1.2"):
            self.assertTrue(proto.private_ip(ip), ip)
        with mock.patch.object(proto, "private_ip", return_value=False):
            body = b'{"action": "echo"}'
            self.assertEqual(raw_post(self.port, "/do", body, signed("/do", body)), 403)
        self.assertEqual(self.calls, [])

    def test_beacon(self):
        b = proto.beacon_bytes(SECRET, "pc", 8780)
        self.assertEqual(proto.parse_beacon(SECRET, b), ("pc", 8780))
        self.assertIsNone(proto.parse_beacon(b"x" * 64, b))
        self.assertIsNone(proto.parse_beacon(SECRET, proto.beacon_bytes(SECRET, "pc", 8780, now=time.time() - 999)))
        forged = json.loads(b)
        forged["port"] = 9999
        self.assertIsNone(proto.parse_beacon(SECRET, json.dumps(forged).encode()))
        p = proto.Peer("pc", 8780)
        p.update("8.8.8.8")
        self.assertIsNone(p.addr())
        p.update("192.168.1.10", 8780)
        self.assertEqual(p.addr(), ("192.168.1.10", 8780))

    def test_secret_file(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "bridge_secret.txt"
            self.assertIsNone(proto.load_secret(f))
            proto.make_secret(f)
            s = proto.load_secret(f)
            proto.make_secret(f)  # var olanı değiştirmez
            self.assertEqual(proto.load_secret(f), s)
            self.assertEqual(len(s), 64)


class Merge(unittest.TestCase):
    def test_merge_dedupe_and_lww(self):
        local = [{"id": 1, "text": "Kullanıcının adı Tuğra.", "ts": "2026-01-01T10:00"},
                 {"id": 2, "text": "Kahveyi sütsüz içer", "ts": "2026-05-01T10:00"}]
        incoming = [{"text": "kullanicinin adi tugra", "ts": "2025-01-01"},             # aynı, eski: atla
                    {"text": "Kahveyi sütsüz içer.", "ts": "2026-06-01T10:00"},        # benzer, yeni: güncelle
                    {"text": "Futbolu sever", "ts": "2026-02-02"},                    # yeni
                    {"text": "Futbolu sever", "ts": "2026-02-02"},                    # tekrar
                    {"text": "  ", "ts": "x"}]
        ins, upd = proto.merge(local, incoming)
        self.assertEqual(ins, [("Futbolu sever", "2026-02-02")])
        self.assertEqual(upd, [(2, "Kahveyi sütsüz içer.", "2026-06-01T10:00")])

    def test_similar_but_different_facts_are_both_kept(self):
        # Benzerlik oranı yüksek (0.95+) ama anlamı farklı bilgiler: eskiden yenisi eskisinin üzerine yazıyor,
        # eski tarihlisi sessizce atılıyordu
        local = [{"id": 1, "text": "Spotify çalışıyor", "ts": "2026-05-01"},
                 {"id": 2, "text": "Toplantı salı 14:00", "ts": "2026-05-01"},
                 {"id": 3, "text": "Kardeşimin adı Çiğdem, 12 yaşında", "ts": "2026-05-01"}]
        incoming = [{"text": "Spotify çalışmıyor", "ts": "2026-06-01"},              # yeni tarihli: üzerine yazmaz
                    {"text": "Toplantı salı 15:00", "ts": "2026-04-01"},             # eski tarihli: atılmaz
                    {"text": "Kardeşimin adı Çiğdem, 13 yaşında", "ts": "2026-06-01"}]
        ins, upd = proto.merge(local, incoming)
        self.assertEqual(upd, [])
        self.assertEqual([t for t, _ in ins], ["Spotify çalışmıyor", "Toplantı salı 15:00",
                                               "Kardeşimin adı Çiğdem, 13 yaşında"])
        self.assertTrue(proto.same("Kullanıcının adı Tuğra.", "kullanicinin adi tugra"))
        self.assertFalse(proto.same("Spotify çalışıyor", "Spotify çalışmıyor"))


class PhoneSide(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_path = core.DB_PATH
        core.open_db(Path(self.tmp.name) / "mobile.db")
        self.fake = types.SimpleNamespace(
            notify=mock.Mock(return_value="bildirim"),
            set_alarm=mock.Mock(return_value="alarm"),
            set_timer=mock.Mock(return_value="t"),
            open_url=mock.Mock(return_value="u"),
            flashlight=mock.Mock(return_value="f"),
            battery=mock.Mock(return_value="%80"),
            set_clipboard=mock.Mock(return_value="c"),
            get_clipboard=mock.Mock(return_value="pano"),
            volume=mock.Mock(return_value="music sesi 8/15"),
            open_app=mock.Mock(return_value="spotify açıldı."),
            brightness=mock.Mock(return_value="Parlaklık 128/255 yapıldı."),
            wifi=mock.Mock(return_value="Wi-Fi: Ev, IP: 192.168.1.5"),
            phone_status=mock.Mock(return_value="%80\nmusic sesi 8/15\nWi-Fi: Ev"),
            speak=mock.Mock(),
            STREAMS={"müzik": "music", "alarm": "alarm", "zil": "ring", "bildirim": "notification"},
            _run=mock.Mock(return_value=(True, "")),
        )
        self.p = mock.patch.object(bridge, "_phone", return_value=self.fake)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        core._db.close()
        core._db = None
        core.DB_PATH = self.old_path
        self.tmp.cleanup()

    def test_actions_reuse_phone(self):
        want = {"notify", "alarm", "timer", "volume", "open_app", "brightness", "wifi", "tts", "vibrate",
                "open_url", "ring", "flashlight", "battery", "clipboard", "get_clipboard", "status"}
        self.assertEqual(set(bridge.ACTIONS), want)
        bridge.ACTIONS["alarm"]("07:30")
        self.fake.set_alarm.assert_called_with("07:30")
        bridge.ACTIONS["alarm"]("10:00|Sabah alarmı")
        self.fake.set_alarm.assert_called_with("10:00", "Sabah alarmı")
        bridge.ACTIONS["flashlight"]("off")
        self.fake.flashlight.assert_called_with(False)
        self.assertEqual(bridge.ACTIONS["battery"](""), "%80")
        bridge.ACTIONS["volume"]("")
        self.fake.volume.assert_called_with()
        bridge.ACTIONS["volume"]("alarm")
        self.fake.volume.assert_called_with("", "alarm")
        bridge.ACTIONS["volume"]("alarm|%80")
        self.fake.volume.assert_called_with("%80", "alarm")
        bridge.ACTIONS["volume"]("%50")
        self.fake.volume.assert_called_with("%50", "music")
        bridge.ACTIONS["open_app"]("spotify")
        self.fake.open_app.assert_called_with("spotify")
        bridge.ACTIONS["brightness"]("")
        self.fake.brightness.assert_called_with("auto")
        bridge.ACTIONS["brightness"]("%50")
        self.fake.brightness.assert_called_with("%50")
        self.assertEqual(bridge.ACTIONS["wifi"](""), "Wi-Fi: Ev, IP: 192.168.1.5")
        self.assertEqual(bridge.ACTIONS["tts"]("  "), "Metin boş.")
        self.fake.speak.assert_not_called()
        self.assertEqual(bridge.ACTIONS["tts"]("Merhaba"), "Seslendiriliyor.")
        self.fake.speak.assert_called_with("Merhaba")
        self.assertEqual(bridge.ACTIONS["vibrate"](""), "Titretildi.")
        self.fake._run.assert_called_with(["termux-vibrate", "-d", "400", "-f"])
        self.assertEqual(bridge.ACTIONS["vibrate"]("99999"), "Titretildi.")
        self.fake._run.assert_called_with(["termux-vibrate", "-d", "5000", "-f"])
        self.assertEqual(bridge.ACTIONS["vibrate"]("10"), "Titretildi.")
        self.fake._run.assert_called_with(["termux-vibrate", "-d", "50", "-f"])
        self.assertEqual(bridge.ACTIONS["vibrate"]("bozuk"), "Titretildi.")
        self.fake._run.assert_called_with(["termux-vibrate", "-d", "400", "-f"])
        self.fake._run.return_value = (False, "hata")
        self.assertIn("Titretilemedi", bridge.ACTIONS["vibrate"]("300"))
        self.assertEqual(bridge.ACTIONS["get_clipboard"](""), "pano")
        self.assertEqual(bridge.ACTIONS["status"](""), "%80\nmusic sesi 8/15\nWi-Fi: Ev")

    def test_sync_merge(self):
        core.add_fact("Kullanıcının adı Tuğra", "2026-01-01T00:00")
        n = bridge.apply_memory({"facts": [{"text": "kullanıcının adı tuğra", "ts": "2025"},
                                           {"text": "İstanbul'da yaşar", "ts": "2026-03-03T00:00"}],
                                 "episodes": [{"text": "Dün tez üzerinde çalıştık.", "ts": "2026-03-02T20:00"}]})
        self.assertEqual(n, (2, 0))
        out = bridge.export_memory()
        self.assertEqual({f["text"] for f in out["facts"]}, {"İstanbul'da yaşar", "Kullanıcının adı Tuğra"})
        self.assertEqual(out["episodes"][0]["text"], "Dün tez üzerinde çalıştık.")
        self.assertEqual(bridge.apply_memory(out), (0, 0))  # tekrar: hiçbir şey eklenmez

    def test_pc_do_end_to_end_loopback(self):
        calls = []
        srv = proto.serve(SECRET, {"status": lambda a: calls.append(a) or "PC açık."}, 0, "127.0.0.1", name="pc")
        try:
            peer = proto.Peer("pc", srv.server_address[1], "127.0.0.1")
            with mock.patch.dict(bridge.STATE, {"peer": peer, "secret": SECRET}):
                self.assertEqual(bridge.pc_do("status"), "PC açık.")
                self.assertIn("reddetti", bridge.pc_do("format_c"))
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertIn("pc_do", core.TOOLS)
        self.assertIn("pc", core.route("bilgisayarı kilitle"))

    def test_not_connected(self):
        with mock.patch.dict(bridge.STATE, {"peer": None, "secret": None}):
            self.assertIn("bağlı değil", bridge.pc_do("status"))


class PhoneControls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        saved = dict(core.TOOLS)
        import phone
        cls.phone = phone
        core.TOOLS.clear()
        core.TOOLS.update(saved)
        # phone'un araç kayıtları geri alındı; modül önbellekte kalırsa sonraki "import phone" (test_core) kaydı
        # yeniden yapmaz ve yönlendirme telefon araçlarını bulamaz (sıraya bağlı hata): önbellekten çıkar
        sys.modules.pop("phone", None)

    def test_brightness(self):
        with mock.patch.object(self.phone, "_run", return_value=(True, "")) as run:
            self.assertEqual(self.phone.brightness(), "Parlaklık otomatik yapıldı.")
            run.assert_called_with(["termux-brightness", "auto"])
            self.assertEqual(self.phone.brightness("otomatik"), "Parlaklık otomatik yapıldı.")
            self.assertEqual(self.phone.brightness(""), "Parlaklık otomatik yapıldı.")
            self.assertEqual(self.phone.brightness("%50"), "Parlaklık 128/255 yapıldı.")
            run.assert_called_with(["termux-brightness", "128"])
            self.assertEqual(self.phone.brightness("50%"), "Parlaklık 128/255 yapıldı.")
            self.assertEqual(self.phone.brightness("yüzde 100"), "Parlaklık 255/255 yapıldı.")
            self.assertEqual(self.phone.brightness("300"), "Parlaklık 255/255 yapıldı.")
            self.assertEqual(self.phone.brightness("42"), "Parlaklık 42/255 yapıldı.")
            self.assertIn("yüzdesi", self.phone.brightness("150%"))
            self.assertIn("anlaşılamadı", self.phone.brightness("çok"))
        with mock.patch.object(self.phone, "_run", return_value=(False, "yok")):
            self.assertIn("ayarlanamadı", self.phone.brightness("100"))

    def test_wifi_and_status(self):
        wifi_js = json.dumps({"ssid": "EvWifi", "ip": "192.168.1.184", "link_speed_mbps": 433,
                              "rssi": -54, "supplicant_state": "COMPLETED"})
        with mock.patch.object(self.phone, "_run", return_value=(True, wifi_js)):
            w = self.phone.wifi()
        self.assertIn("EvWifi", w)
        self.assertIn("192.168.1.184", w)
        self.assertIn("433 Mbps", w)
        self.assertIn("-54 dBm", w)

        with mock.patch.object(self.phone, "_run", return_value=(True, json.dumps({"supplicant_state": "DISCONNECTED"}))):
            self.assertIn("bağlı değil", self.phone.wifi())
        with mock.patch.object(self.phone, "_run", return_value=(False, "timeout")):
            self.assertIn("alınamadı", self.phone.wifi())

        with mock.patch.object(self.phone, "battery", return_value="Pil %80"), \
                mock.patch.object(self.phone, "volume", return_value="music sesi 5/15") as vol, \
                mock.patch.object(self.phone, "wifi", return_value="Wi-Fi: EvWifi"):
            st = self.phone.phone_status()
        vol.assert_called_once_with("", "music")
        self.assertEqual(st, "Pil %80\nmusic sesi 5/15\nWi-Fi: EvWifi")


if __name__ == "__main__":
    unittest.main()
