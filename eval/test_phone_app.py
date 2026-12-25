"""Telefon uygulaması (APK) komut kanalı + güncelleme bildirimi (ui.py /api/phone/*, bridge.phone_do yönlendirme,
updater.py). Ağ, gh ve GitHub asla gerçekten çağrılmaz."""
import http.client
import io
import json
import os
import subprocess
import sys
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
import bridge  # noqa: E402
import ui  # noqa: E402
import updater  # noqa: E402
import version  # noqa: E402

proto = bridge.proto


class _Server(unittest.TestCase):
    """Gerçek ui sunucusu (rastgele port); telefon durumu her testte sıfır."""

    def setUp(self):
        p = mock.patch.dict(os.environ, {"FRIDAY_REMOTE_HOSTS": "", "FRIDAY_PWA_HOSTS": ""})
        p.start()
        self.addCleanup(p.stop)
        ui.start(ports=[0])
        self.addCleanup(ui.stop)

    def post(self, path, body, token=None):
        c = http.client.HTTPConnection("127.0.0.1", ui._port, timeout=5)
        try:
            c.request("POST", path, json.dumps(body), {"Host": f"127.0.0.1:{ui._port}", "Content-Type": "application/json",
                                                       "X-Friday-Token": ui._token if token is None else token})
            r = c.getresponse()
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
        finally:
            c.close()

    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", ui._port, timeout=5)
        try:
            c.request("GET", path, headers={"Host": f"127.0.0.1:{ui._port}"})
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()


class PhoneChannel(_Server):
    def test_hello_requires_token_and_valid_cid(self):
        self.assertFalse(ui.phone_online())
        self.assertEqual(self.post("/api/phone/hello", {"cid": "apk-1"}, token="yanlis")[0], 403)
        self.assertFalse(ui.phone_online())
        self.assertEqual(self.post("/api/phone/hello", {"cid": ""})[0], 400)
        self.assertEqual(self.post("/api/phone/hello", {"cid": "x" * 65})[0], 400)
        self.assertEqual(self.post("/api/phone/hello", {"cid": "apk-1"})[0], 200)
        self.assertTrue(ui.phone_online())
        with mock.patch.object(ui, "PHONE_TTL", 0.0):  # kalp atışı eskidi -> çevrimdışı
            self.assertFalse(ui.phone_online())

    def test_result_for_unknown_command_is_404(self):
        self.assertEqual(self.post("/api/phone/result", {"id": "yok", "result": "x"})[0], 404)
        self.assertEqual(self.post("/api/phone/result", {"result": "x"})[0], 400)

    def test_apk_path_end_to_end(self):
        """Termux yok, APK çevrimiçi: phone_do -> phone_cmd olayı (hedef cid'li) -> HTTP result -> cevap."""
        self.post("/api/phone/hello", {"cid": "apk-7"})
        seen = []

        def fake_broadcast(ev):  # telefondaki sayfa gibi davran: olayı al, /api/phone/result ile cevapla
            seen.append(dict(ev))
            if ev.get("type") == "phone_cmd":
                threading.Thread(target=self.post, args=("/api/phone/result", {"id": ev["id"], "result": "%81 (şarjda)"}),
                                 daemon=True).start()

        with mock.patch.object(ui, "_broadcast", fake_broadcast), \
                mock.patch.dict(bridge.STATE, {"peer": None, "secret": None}):
            self.assertEqual(bridge.phone_do("battery"), "%81 (şarjda)")
        cmd = [e for e in seen if e.get("type") == "phone_cmd"]
        self.assertEqual(len(cmd), 1)
        self.assertEqual((cmd[0]["target"], cmd[0]["action"], cmd[0]["arg"]), ("apk-7", "battery", ""))
        self.assertEqual(ui._phone_wait, {})  # bekleyen komut kalmadı

    def test_apk_timeout(self):
        self.post("/api/phone/hello", {"cid": "apk-7"})
        with mock.patch.object(ui, "PHONE_TIMEOUT", 0.05), mock.patch.object(ui, "_broadcast", lambda ev: None), \
                mock.patch.dict(bridge.STATE, {"peer": None, "secret": None}):
            self.assertIn("cevap vermedi", bridge.phone_do("alarm", "07:30"))
        self.assertEqual(ui._phone_wait, {})

    def test_offline_message(self):
        with mock.patch.dict(bridge.STATE, {"peer": None, "secret": None}):
            self.assertEqual(bridge.phone_do("battery"), bridge.OFFLINE)
            self.assertIn("FRIDAY uygulaması açık olmalı", bridge.phone_do("open_app", "spotify"))


class Routing(unittest.TestCase):
    def test_offline_when_ui_not_running(self):
        ui.stop()
        with mock.patch.dict(bridge.STATE, {"peer": None, "secret": None}):
            self.assertEqual(bridge.phone_do("battery"), bridge.OFFLINE)

    def test_app_preferred_over_termux_when_online(self):
        secret = b"k" * 64
        srv = proto.serve(secret, {"battery": lambda a: "%55 termux"}, 0, "127.0.0.1", name="phone")
        try:
            peer = proto.Peer("phone", srv.server_address[1], "127.0.0.1")
            with mock.patch.dict(bridge.STATE, {"peer": peer, "secret": secret}):
                with mock.patch.object(ui, "phone_online", return_value=True), \
                        mock.patch.object(ui, "phone_call", return_value="%80 app"):
                    self.assertEqual(bridge.phone_do("battery"), "%80 app")
                with mock.patch.object(ui, "phone_online", return_value=False), \
                        mock.patch.object(ui, "phone_call", side_effect=AssertionError("APK kapalı")):
                    self.assertEqual(bridge.phone_do("battery"), "%55 termux")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_sync_needs_termux(self):
        with mock.patch.dict(bridge.STATE, {"peer": None, "secret": None}), \
                mock.patch.object(ui, "phone_online", return_value=True), \
                mock.patch.object(ui, "phone_call", side_effect=AssertionError("sync APK'ya gitmemeli")):
            self.assertIn("Termux", bridge.phone_do("sync"))

    def test_ui_whitelist_has_new_events(self):
        html = (BASE / "ui" / "index.html").read_text(encoding="utf-8")
        for name in ("phone_cmd", "update_available"):
            self.assertIn(f"'{name}'", html)
            self.assertIn(f"case '{name}':", html)
        self.assertIn("/api/phone/result", html)
        self.assertIn("friday.update.dismissed", html)


class PollChannel(_Server):
    """APK arka plan servisi: GET /api/phone/poll uzun yoklama."""

    def poll(self, cid="svc-1", token=None, timeout=10):
        t = ui._token if token is None else token
        c = http.client.HTTPConnection("127.0.0.1", ui._port, timeout=timeout)
        try:
            c.request("GET", f"/api/phone/poll?t={t}&cid={cid}", headers={"Host": f"127.0.0.1:{ui._port}"})
            r = c.getresponse()
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
        finally:
            c.close()

    def start_poller(self, cid="svc-1", handle=None, rounds=1):
        """Telefondaki servis gibi: yoklar, gelen komutları çalıştırıp sonucu POST eder."""
        got = []

        def run():
            for _ in range(rounds):
                try:
                    status, body = self.poll(cid)
                except OSError:  # sunucu durduruldu
                    return
                for cmd in body.get("cmds", []):
                    got.append(cmd)
                    res = handle(cmd) if handle else "ok:" + cmd["action"]
                    self.post("/api/phone/result", {"id": cmd["id"], "result": res})
        th = threading.Thread(target=run, daemon=True)
        th.start()
        return th, got

    def wait_online(self):
        for _ in range(200):
            with ui._lock:
                live = ui._live_poller() is not None
            if live and ui.phone_online():
                return
            threading.Event().wait(0.01)
        self.fail("yoklayan servis çevrimiçi görünmedi")

    def test_poll_requires_token_and_cid(self):
        self.assertEqual(self.poll(token="yanlis")[0], 403)
        self.assertEqual(self.get("/api/phone/poll?cid=svc-1")[0], 403)
        self.assertEqual(self.poll(cid="")[0], 400)
        self.assertEqual(self.poll(cid="x" * 65)[0], 400)
        self.assertFalse(ui.phone_online())

    def test_poll_remote_host_needs_token(self):
        with mock.patch.dict(os.environ, {"FRIDAY_REMOTE_HOSTS": "pc.tail.ts.net"}), mock.patch.object(ui, "POLL_WAIT", 0.05):
            c = http.client.HTTPConnection("127.0.0.1", ui._port, timeout=5)
            try:
                c.request("GET", "/api/phone/poll?t=yanlis&cid=svc-1", headers={"Host": "pc.tail.ts.net"})
                self.assertEqual(c.getresponse().status, 403)
            finally:
                c.close()
            c = http.client.HTTPConnection("127.0.0.1", ui._port, timeout=5)
            try:
                c.request("GET", f"/api/phone/poll?t={ui._token}&cid=svc-1", headers={"Host": "pc.tail.ts.net"})
                r = c.getresponse()
                self.assertEqual((r.status, json.loads(r.read())["cmds"]), (200, []))
            finally:
                c.close()

    def test_poll_timeout_returns_empty_and_marks_online(self):
        with mock.patch.object(ui, "POLL_WAIT", 0.1):
            status, body = self.poll()
        self.assertEqual((status, body["ok"], body["cmds"]), (200, True, []))
        self.assertIn("Buraya yazabilir veya WhatsApp'tan arayabilirsiniz.", body["sms_text"])  # 1.6: SMS metni
        self.assertTrue(body["owner"])
        self.assertTrue(ui.phone_online())  # yoklama = çevrimiçi (WebView hello olmadan)
        with mock.patch.object(ui, "PHONE_TTL", 0.0):
            self.assertFalse(ui.phone_online())

    def test_poll_delivers_command_and_result(self):
        th, got = self.start_poller(handle=lambda c: "%81 (şarjda)")
        self.wait_online()
        seen = []
        with mock.patch.object(ui, "_broadcast", lambda ev: seen.append(ev)), \
                mock.patch.dict(bridge.STATE, {"peer": None, "secret": None}):
            self.assertEqual(bridge.phone_do("battery"), "%81 (şarjda)")
        th.join(5)
        self.assertEqual([(c["action"], c["arg"]) for c in got], [("battery", "")])
        self.assertEqual([e for e in seen if e.get("type") == "phone_cmd"], [])  # SSE'ye gitmedi
        self.assertEqual(ui._phone_wait, {})

    def test_service_preferred_over_webview_no_double_execution(self):
        self.post("/api/phone/hello", {"cid": "apk-web"})  # WebView de çevrimiçi
        th, got = self.start_poller()
        self.wait_online()
        sse = []
        with mock.patch.object(ui, "_broadcast", lambda ev: sse.append(ev)):
            self.assertEqual(ui.phone_call("vibrate", "300"), "ok:vibrate")
        th.join(5)
        self.assertEqual(len(got), 1)
        self.assertEqual([e for e in sse if e.get("type") == "phone_cmd"], [])

    def test_two_concurrent_polls_same_cid_only_one_gets_command(self):
        with mock.patch.object(ui, "POLL_WAIT", 1.5):
            t1, g1 = self.start_poller()
            t2, g2 = self.start_poller()
            self.wait_online()
            threading.Event().wait(0.2)  # ikisi de beklemede
            self.assertEqual(ui.phone_call("ring"), "ok:ring")
            t1.join(5)
            t2.join(5)
        self.assertEqual([c["action"] for c in g1 + g2], ["ring"])

    def test_undelivered_command_is_withdrawn_after_timeout(self):
        with mock.patch.object(ui, "POLL_WAIT", 0.05):
            self.poll()  # çevrimiçi, ama şu an bekleyen yoklama yok
        self.assertIsNone(ui.phone_call("open_app", "spotify", timeout=0.05))
        with mock.patch.object(ui, "POLL_WAIT", 0.05):
            self.assertEqual(self.poll()[1]["cmds"], [])  # süresi geçen komut sonradan çalışmaz

    def test_blocked_poll_does_not_starve_other_requests(self):
        th, _ = self.start_poller()
        self.wait_online()
        t0 = __import__("time").monotonic()
        self.assertEqual(self.post("/api/phone/result", {"id": "yok", "result": "x"})[0], 404)
        self.assertEqual(self.post("/api/phone/hello", {"cid": "apk-web"})[0], 200)
        self.assertLess(__import__("time").monotonic() - t0, 2.0)
        ui.phone_call("vibrate")  # yoklayıcıyı bitir
        th.join(5)

    def test_stop_releases_waiting_poll(self):
        th, _ = self.start_poller()
        self.wait_online()
        ui.stop()
        th.join(3)
        self.assertFalse(th.is_alive())

    def test_whatsapp_gets_longer_timeout(self):
        with mock.patch.object(ui, "POLL_WAIT", 0.05):
            self.poll()
        with mock.patch.object(ui.threading.Event, "wait", return_value=False) as w:
            ui.phone_call("whatsapp", "Efe|selam")
        self.assertGreaterEqual(w.call_args[0][0], 20)


class WhatsAppSpec(unittest.TestCase):
    def test_spec_and_actions_mention_whatsapp(self):
        self.assertIn("whatsapp", bridge.PHONE_ACTIONS.split(" | "))
        fn = bridge.TOOL_SPECS[0]["function"]
        self.assertIn("action='whatsapp'", fn["description"])
        self.assertIn("kişi|mesaj", fn["description"])
        self.assertIn("reddetme", fn["description"])

    def test_phone_do_always_routed(self):
        import toolroute
        import re
        self.assertEqual(bridge.SECTION, "phone")
        hint = re.compile(toolroute.fold(bridge.HINTS))
        for text in ("WhatsApp'tan Efem'e 'başarıcaz' yaz", "efeye whatsappdan geliyorum yaz", "vatsaptan anneme yaz"):
            self.assertTrue(hint.search(toolroute.fold(text)), text)
        if "phone" not in toolroute.SECTIONS:
            toolroute.register_module(bridge)
        specs = [{"type": "function", "function": {"name": n, "description": ""}} for n in ("phone_do", "telegram_send")]
        chosen, _ = toolroute.select("WhatsApp'tan Efem'e 'başarıcaz' yaz", [], specs, mode="turn")
        self.assertIn("phone_do", [s["function"]["name"] for s in chosen])

    def test_whatsapp_forwarded_to_app(self):
        with mock.patch.dict(bridge.STATE, {"peer": None, "secret": None}), \
                mock.patch.object(ui, "phone_online", return_value=True), \
                mock.patch.object(ui, "phone_call", return_value="Mesaj gönderildi: Efe Yılmaz") as call:
            self.assertEqual(bridge.phone_do("whatsapp", "Efe|başarıcaz"), "Mesaj gönderildi: Efe Yılmaz")
        call.assert_called_once_with("whatsapp", "Efe|başarıcaz")

    def test_android_sources(self):
        src = BASE / "packaging" / "android" / "app" / "src" / "main"
        pa = (src / "java" / "com" / "friday" / "app" / "PhoneActions.java").read_text(encoding="utf-8")
        self.assertIn('case "whatsapp"', pa) if 'case "whatsapp"' in pa else self.assertIn('a.equals("whatsapp")', pa)
        self.assertIn("api.whatsapp.com/send", pa)
        man = (src / "AndroidManifest.xml").read_text(encoding="utf-8")
        for perm in ("READ_CONTACTS", "SYSTEM_ALERT_WINDOW", "FOREGROUND_SERVICE_SPECIAL_USE", "RECEIVE_BOOT_COMPLETED"):
            self.assertIn(perm, man)
        cfg = (src / "res" / "xml" / "friday_access.xml").read_text(encoding="utf-8")
        self.assertNotIn("android:packageNames", cfg)  # tüm uygulamalar (ekran kontrolü)
        self.assertIn('android:canPerformGestures="true"', cfg)
        self.assertIn("flagReportViewIds", cfg)
        self.assertIn('android:canTakeScreenshot="true"', cfg)


class ScreenControl(unittest.TestCase):
    """Genel ekran kontrolü (FridayAccess) + instagram kısayolu: araç tanımı, yönlendirme, zaman aşımları, Android kaynağı."""
    NEW = ("instagram", "screen", "tap", "type", "back", "home", "recents", "scroll", "wait")

    def test_actions_and_spec(self):
        actions = bridge.PHONE_ACTIONS.split(" | ")
        for a in self.NEW:
            self.assertIn(a, actions)
        self.assertEqual(len(actions), len(set(actions)))
        desc = bridge.TOOL_SPECS[0]["function"]["description"]
        for frag in ("action='instagram'", "kullanıcıadı|mesaj", "action='screen'", "action='tap'", "action='type'",
                     "'N|metin'", "open_app → screen → tap/type → screen", "GÖRMEDEN", "elle yapın", "tam kontrolünü"):
            self.assertIn(frag, desc)
        arg = bridge.TOOL_SPECS[0]["function"]["parameters"]["properties"]["arg"]["description"]
        self.assertIn("kullanıcıadı|mesaj", arg)

    def test_routing_hints(self):
        import re
        import toolroute
        hint = re.compile(toolroute.fold(bridge.HINTS))
        for text in ("Instagram'dan efe.yilmaz'a selam yaz", "instadan efeye dm at", "efeye dm'den yaz", "insta dm gönder",
                     "telefonda ekrana bak", "telefonda ayarlar'a tıkla", "telefonda tamam'a bas",
                     "ekrandaki gönder'e bas telefonda", "telefona merhaba yaz", "mobilde aşağı kaydır"):
            self.assertTrue(hint.search(toolroute.fold(text)), text)
        for text in ("python paketini install et", "sayfadaki butona tıkla", "rapor yaz"):
            self.assertFalse(hint.search(toolroute.fold(text)), text)
        if "phone" not in toolroute.SECTIONS:
            toolroute.register_module(bridge)
        specs = [{"type": "function", "function": {"name": n, "description": ""}} for n in ("phone_do", "telegram_send")]
        chosen, _ = toolroute.select("instagramdan efe.yilmaz'a selam yaz", [], specs, mode="turn")
        self.assertIn("phone_do", [s["function"]["name"] for s in chosen])

    def test_timeouts(self):
        self.assertGreaterEqual(ui.PHONE_SLOW["instagram"], 30)
        for a in ("screen", "tap", "type", "back", "scroll", "wait"):
            self.assertGreaterEqual(ui.PHONE_SLOW[a], 15, a)
        self.assertGreaterEqual(ui.PHONE_SLOW["whatsapp"], 20)
        ui._phone_wait["x"] = [threading.Event(), None]
        try:
            ui.phone_result("x", "a" * 9000)
            self.assertEqual(len(ui._phone_wait["x"][1]), 7000)  # ~6000 karakterlik ekran dökümü kesilmez
        finally:
            ui._phone_wait.pop("x", None)

    def test_instagram_forwarded_to_app(self):
        with mock.patch.dict(bridge.STATE, {"peer": None, "secret": None}), \
                mock.patch.object(ui, "phone_online", return_value=True), \
                mock.patch.object(ui, "phone_call", return_value="Mesaj gönderildi: @efe") as call:
            self.assertEqual(bridge.phone_do("Instagram", "efe|selam"), "Mesaj gönderildi: @efe")
        call.assert_called_once_with("instagram", "efe|selam")

    def test_android_sources(self):
        src = BASE / "packaging" / "android" / "app" / "src" / "main"
        app = src / "java" / "com" / "friday" / "app"
        pa = (app / "PhoneActions.java").read_text(encoding="utf-8")
        fa = (app / "FridayAccess.java").read_text(encoding="utf-8")
        for a in self.NEW:
            self.assertIn(f'"{a}"', pa, a)
        for frag in ("https://ig.me/m/", "instagram://user?username=", "Mesaj gönderildi: @", "isKeyguardLocked",
                     "NO_OVERLAY", "ACCESS_HOWTO", "Math.min(5000"):
            self.assertIn(frag, pa)
        self.assertEqual(pa.count("Kısıtlanmış ayarlara izin ver"), 1)  # tek talimat metni, whatsapp ve ekran ortak
        for frag in ("ACTION_SET_TEXT", "ACTION_CLICK", "dispatchGesture", "GLOBAL_ACTION_BACK", "GLOBAL_ACTION_HOME",
                     "GLOBAL_ACTION_RECENTS", "ACTION_SCROLL_FORWARD", "ACTION_SCROLL_BACKWARD", "getViewIdResourceName",
                     "SystemClock.sleep(700)", "screen(15,", "6000", "AsistanActivity.hide(true)", "AsistanActivity.stepAside()"):
            self.assertIn(frag, fa + pa, frag)
        # pasif kalır: olay işleyici bekleyen gönderim yoksa hemen döner
        self.assertIn("if (latch == null || SystemClock.elapsedRealtime() > pendingUntil) return;", fa)
        man = (src / "AndroidManifest.xml").read_text(encoding="utf-8")
        self.assertIn('<package android:name="com.instagram.android" />', man)
        self.assertIn("BIND_ACCESSIBILITY_SERVICE", man)


# --- updater ---------------------------------------------------------------------------------------------------
class _Resp(io.BytesIO):
    def __init__(self, data, headers=None):
        super().__init__(data)
        self.headers = headers or {}


RELEASE = {"tag_name": "v1.7", "body": "Yeni: telefon komutları", "html_url": "https://github.com/x/y/releases/tag/v1.7",
           "assets": [{"name": "notes.txt", "url": "https://api.github.com/a/1", "size": 3},
                      {"name": "FRIDAY.apk", "url": "https://api.github.com/a/2", "size": 1500000}]}


class Versions(unittest.TestCase):
    def test_single_source_of_truth(self):
        self.assertEqual(version.VERSION, "1.1")
        gradle = (BASE / "packaging" / "android" / "app" / "build.gradle").read_text(encoding="utf-8")
        self.assertIn("versionCode 19 ", gradle)
        self.assertIn("version.py", gradle)

    def test_compare(self):
        self.assertEqual(updater.parse_version("v1.10.2"), (1, 10, 2))
        self.assertEqual(updater.parse_version("yok"), ())
        self.assertTrue(updater.newer("v1.3", "1.2"))
        self.assertTrue(updater.newer("1.10", "1.9"))
        self.assertTrue(updater.newer("1.2.1", "1.2"))
        self.assertFalse(updater.newer("1.2.0", "1.2"))
        self.assertFalse(updater.newer("1.1", "1.2"))
        self.assertFalse(updater.newer("", "1.2"))


class Token(unittest.TestCase):
    def test_env_first(self):
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "env-tok"}), \
                mock.patch.object(updater.subprocess, "run", side_effect=AssertionError("gh çağrılmamalı")):
            self.assertEqual(updater.token(), "env-tok")

    def test_gh_fallback(self):
        cp = subprocess.CompletedProcess([], 0, stdout="gh-tok\n", stderr="")
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": ""}), \
                mock.patch.object(updater.subprocess, "run", return_value=cp) as run:
            self.assertEqual(updater.token(), "gh-tok")
        self.assertEqual(run.call_args[0][0], ["gh", "auth", "token"])

    def test_no_token(self):
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": ""}):
            with mock.patch.object(updater.subprocess, "run", side_effect=FileNotFoundError):
                self.assertIsNone(updater.token())
            with mock.patch.object(updater.subprocess, "run",
                                   return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="not logged in")):
                self.assertIsNone(updater.token())
            with mock.patch.object(updater.subprocess, "run", side_effect=subprocess.TimeoutExpired("gh", 10)):
                self.assertIsNone(updater.token())


class Fetch(unittest.TestCase):
    def setUp(self):
        saved = dict(updater._cache)
        self.addCleanup(updater._cache.update, saved)
        updater._cache.update(latest=None, notes="", url="", apk_url=None, apk_name=None, apk_size=0, checked=0.0)

    def test_fetch_with_token(self):
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(req)
            return _Resp(json.dumps(RELEASE).encode())

        with mock.patch.object(updater, "token", return_value="tok"), \
                mock.patch.object(updater.urllib.request, "urlopen", fake_urlopen):
            got = updater.fetch()
        self.assertEqual(got["latest"], "1.7")
        self.assertEqual((got["apk_name"], got["apk_url"], got["apk_size"]), ("FRIDAY.apk", "https://api.github.com/a/2", 1500000))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].unredirected_hdrs.get("Authorization"), "Bearer tok")
        self.assertNotIn("Authorization", calls[0].headers)  # yönlendirmede taşınmaz

    def test_rejected_token_falls_back_to_anonymous(self):
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(req.unredirected_hdrs.get("Authorization"))
            if len(calls) == 1:
                raise urllib.error.HTTPError(req.full_url, 401, "Bad credentials", {}, None)
            return _Resp(json.dumps(RELEASE).encode())

        with mock.patch.object(updater, "token", return_value="kotu"), \
                mock.patch.object(updater.urllib.request, "urlopen", fake_urlopen):
            self.assertEqual(updater.fetch()["latest"], "1.7")
        self.assertEqual(calls, ["Bearer kotu", None])

    def test_offline_is_silent(self):
        with mock.patch.object(updater, "token", return_value=None), \
                mock.patch.object(updater.urllib.request, "urlopen", side_effect=urllib.error.URLError("offline")):
            self.assertIsNone(updater.fetch())
            emit = mock.Mock()
            self.assertIsNone(updater.check(emit))
            emit.assert_not_called()

    def test_check_emits_event(self):
        emit = mock.Mock()
        with mock.patch.object(updater, "token", return_value=None), \
                mock.patch.object(updater.urllib.request, "urlopen", return_value=_Resp(json.dumps(RELEASE).encode())):
            ev = updater.check(emit)
        emit.assert_called_once_with(ev)
        self.assertEqual(ev["type"], "update_available")
        self.assertEqual(ev["version"], "1.7")
        self.assertTrue(ev["apk"])
        self.assertTrue(ev["pc"])  # 1.7 > 1.6
        self.assertNotIn("apk_url", ev)  # GitHub asset adresi telefona gitmez
        self.assertNotIn("tok", json.dumps(ev))
        info = updater.info()
        self.assertEqual((info["current"], info["latest"]), (version.VERSION, "1.7"))

    def test_same_version_not_pc_update(self):
        rel = dict(RELEASE, tag_name="v" + version.VERSION, assets=[])
        with mock.patch.object(updater, "token", return_value=None), \
                mock.patch.object(updater.urllib.request, "urlopen", return_value=_Resp(json.dumps(rel).encode())):
            ev = updater.check()
        self.assertFalse(ev["pc"])
        self.assertFalse(ev["apk"])


class UpdateServer(_Server):
    def setUp(self):
        super().setUp()
        saved = dict(updater._cache)
        self.addCleanup(updater._cache.update, saved)
        updater._cache.update(latest=None, notes="", url="", apk_url=None, apk_name=None, apk_size=0, checked=0.0)

    def test_event_reaches_ui_state(self):
        with mock.patch.object(updater, "token", return_value=None), \
                mock.patch.object(updater.urllib.request, "urlopen", return_value=_Resp(json.dumps(RELEASE).encode())):
            updater.check(ui.emit)
        self.assertEqual(ui._now["update"]["version"], "1.7")  # sonradan bağlanan pencereye tekrar oynatılır

    def test_api_update_requires_token(self):
        self.assertEqual(self.get("/api/update")[0], 403)
        updater._cache.update(latest="1.7", notes="n", url="u", apk_url="https://api.github.com/a/2")
        status, body = self.get(f"/api/update?t={ui._token}")
        self.assertEqual(status, 200)
        info = json.loads(body)
        self.assertEqual((info["latest"], info["current"], info["apk"], info["pc"]), ("1.7", version.VERSION, True, True))
        self.assertNotIn("api.github.com", body.decode())

    def test_api_update_apk_streams_asset(self):
        self.assertEqual(self.get("/api/update/apk")[0], 403)
        apk = b"PK" + b"\0" * 20000
        with mock.patch.object(updater, "open_apk", return_value=(_Resp(apk), "FRIDAY.apk", len(apk))):
            status, body = self.get(f"/api/update/apk?t={ui._token}")
        self.assertEqual((status, body), (200, apk))
        with mock.patch.object(updater, "open_apk", return_value=None):
            self.assertEqual(self.get(f"/api/update/apk?t={ui._token}")[0], 404)


if __name__ == "__main__":
    unittest.main()
