"""Telefon bağlantısı sağlık izleyicisi (remote_health.py) ve telefon_bagla.bat --kontrol (telefon.check).
Gerçek tailscale / sc / powercfg asla çağrılmaz: telefon._run sahte bir Tailscale'e bağlanır."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
import remote_health  # noqa: E402
import telefon  # noqa: E402

HOST = "pc.tailtest.ts.net"
NEW_HOST = "yeni-pc.tailtest.ts.net"
EXE = r"C:\fake\tailscale.exe"
TARGET = "http://127.0.0.1:8770"
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


def _cp(stdout="", rc=0):
    return subprocess.CompletedProcess([], rc, stdout=stdout, stderr="")


class FakeTailscale:
    """telefon._run yerine: `tailscale status/serve/up` ve `sc query/start` komutlarına durumdan cevap verir."""

    def __init__(self):
        self.backend = "Running"
        self.dns = HOST
        self.key_expiry = "0001-01-01T00:00:00Z"  # süre kapalı
        self.expired = False
        self.proxy = TARGET
        self.service = "RUNNING"
        self.service_startable = True
        self.up_works = True
        self.serve_works = True
        self.owner = ""  # Tailscale'i kilitleyen diğer Windows hesabı
        self.calls = []

    def __call__(self, args, timeout=20):
        self.calls.append(list(args))
        if args[0] == "sc":
            if args[1] == "query":
                code = {"RUNNING": 4, "STOPPED": 1}[self.service]
                return _cp(f"SERVICE_NAME: Tailscale\n        STATE              : {code}  {self.service}\n")
            if args[1] == "start":
                if self.service_startable:
                    self.service = "RUNNING"
                    return _cp("")
                return _cp("Access is denied.", 5)
        cmd = args[1:]
        if cmd == ["status"]:
            if self.owner:
                return _cp(f"Tailscale already in use by {self.owner}, pid 4242", 1)
            return _cp("100.64.0.1  pc  user@  windows  -")
        if cmd == ["status", "--json"]:
            if self.service != "RUNNING":
                return _cp("", 1)
            return _cp(json.dumps({"BackendState": self.backend, "Self": {
                "DNSName": self.dns + ".", "KeyExpiry": self.key_expiry, "Expired": self.expired}}))
        if cmd == ["serve", "status", "--json"]:
            if not self.proxy:
                return _cp("{}")
            return _cp(json.dumps({"TCP": {"443": {"HTTPS": True}},
                                   "Web": {f"{self.dns}:443": {"Handlers": {"/": {"Proxy": self.proxy}}}}}))
        if cmd[:2] == ["serve", "--bg"]:
            if self.serve_works:
                self.proxy = cmd[2]
            return _cp("")
        if cmd == ["up", "--timeout=20s"]:
            if self.backend == "Stopped" and self.up_works:
                self.backend = "Running"
                return _cp("")
            return _cp("", 1)
        raise AssertionError(f"beklenmeyen komut: {args}")

    def ran(self, *prefix):
        return [c for c in self.calls if c[1:1 + len(prefix)] == list(prefix) or c[:len(prefix)] == list(prefix)]


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_rh_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ts = FakeTailscale()
        self.user_env = mock.Mock(return_value=True)
        for p in (mock.patch.dict(os.environ, {"FRIDAY_REMOTE_HOSTS": HOST, "FRIDAY_PWA_HOSTS": ""}),
                  mock.patch.object(telefon, "_run", self.ts),
                  mock.patch.object(telefon, "tailscale_exe", return_value=EXE),
                  mock.patch.object(telefon, "ENV_FILE", self.tmp / "servis_env.json"),
                  mock.patch.object(telefon, "write_user_env", self.user_env),
                  mock.patch.object(telefon, "read_user_env", return_value=[]),
                  mock.patch.object(remote_health, "SERVICE_WAIT", 0)):
            p.start()
            self.addCleanup(p.stop)
        remote_health._health.clear()
        remote_health._health["configured"] = True
        remote_health._notified.clear()
        self.addCleanup(remote_health._health.clear)
        self.addCleanup(remote_health._notified.clear)
        self.emit = mock.Mock()
        self.notify = mock.Mock()

    def tick(self):
        hosts = {h for h in os.environ["FRIDAY_REMOTE_HOSTS"].split(",") if h}
        self.emit.reset_mock()
        self.notify.reset_mock()
        return remote_health.tick(hosts, self.emit, self.notify, now=NOW)

    def emitted(self):
        return [c.args[0]["text"] for c in self.emit.call_args_list]


class TestMonitor(_Base):
    def test_healthy_says_nothing(self):
        snap = self.tick()
        self.assertTrue(snap["ok"])
        self.assertEqual(snap["host"], HOST)
        self.assertIn(HOST, snap["summary"])
        self.emit.assert_not_called()
        self.notify.assert_not_called()
        self.assertFalse(self.ts.ran("up"))
        self.assertFalse(self.ts.ran("serve", "--bg"))

    def test_needs_login_warns_once_then_recovers_once(self):
        self.ts.backend = "NeedsLogin"
        snap = self.tick()
        self.assertFalse(snap["ok"])
        self.assertEqual(len(self.emitted()), 1)
        self.assertIn("telefon_bagla.bat", self.emitted()[0])
        self.notify.assert_called_once()
        self.assertFalse(self.ts.ran("up"), "giriş gerekirken `tailscale up` çağrılmamalı")
        for _ in range(3):  # aynı durum: spam yok
            self.tick()
            self.emit.assert_not_called()
            self.notify.assert_not_called()
        self.ts.backend = "Running"
        snap = self.tick()
        self.assertTrue(snap["ok"])
        self.assertEqual(self.emitted(), [remote_health.OK_AGAIN])
        self.notify.assert_not_called()  # iyi haber yalnız arayüzde
        self.tick()
        self.emit.assert_not_called()

    def test_expired_key_login_message_has_disable_tip(self):
        self.ts.backend, self.ts.expired = "NeedsLogin", True
        self.tick()
        self.assertIn("Disable key expiry", self.emitted()[0])
        self.assertIn("süresi doldu", self.emitted()[0])

    def test_stopped_is_brought_up_without_login(self):
        self.ts.backend = "Stopped"
        snap = self.tick()
        self.assertTrue(snap["ok"])
        self.assertEqual(self.ts.ran("up"), [[EXE, "up", "--timeout=20s"]])
        self.assertTrue(any("yeniden açıldı" in t for t in self.emitted()))
        self.notify.assert_not_called()

    def test_stopped_and_up_fails_warns(self):
        self.ts.backend, self.ts.up_works = "Stopped", False
        snap = self.tick()
        self.assertFalse(snap["ok"])
        self.assertIn("Connect", self.emitted()[0])
        self.notify.assert_called_once()

    def test_starting_is_not_notified(self):
        self.ts.backend = "Starting"
        snap = self.tick()
        self.assertFalse(snap["ok"])
        self.emit.assert_not_called()
        self.notify.assert_not_called()

    def test_missing_serve_is_repaired(self):
        self.ts.proxy = ""
        snap = self.tick()
        self.assertTrue(snap["ok"])
        self.assertEqual(self.ts.ran("serve", "--bg"), [[EXE, "serve", "--bg", TARGET]])
        self.assertEqual(self.ts.proxy, TARGET)
        self.assertTrue(any("yeniden kuruldu" in t for t in self.emitted()))
        self.tick()
        self.emit.assert_not_called()

    def test_serve_repair_failure_and_foreign_target_warn(self):
        self.ts.proxy, self.ts.serve_works = "", False
        self.assertFalse(self.tick()["ok"])
        self.assertIn("telefon_bagla.bat", self.emitted()[0])
        self.ts.proxy = "http://127.0.0.1:3000"  # başka bir uygulama: dokunulmaz
        self.ts.calls.clear()
        self.assertFalse(self.tick()["ok"])
        self.assertFalse(self.ts.ran("serve", "--bg"))
        self.emit.assert_not_called()  # aynı sorun kodu ("serve"): yeniden söylenmez

    def test_key_expiring_soon_warns_once(self):
        self.ts.key_expiry = (NOW + timedelta(days=5, hours=3)).isoformat().replace("+00:00", "Z")
        snap = self.tick()
        self.assertFalse(snap["ok"])
        self.assertEqual(len(self.emitted()), 1)
        self.assertIn("6 gün", self.emitted()[0])
        self.assertIn("Disable key expiry", self.emitted()[0])
        self.tick()
        self.emit.assert_not_called()

    def test_key_far_away_is_fine(self):
        self.ts.key_expiry = (NOW + timedelta(days=60)).isoformat()
        self.assertTrue(self.tick()["ok"])
        self.emit.assert_not_called()

    def test_dns_change_accepts_new_host_and_asks_repair(self):
        self.ts.dns = NEW_HOST
        snap = self.tick()
        self.assertTrue(snap["ok"])
        self.assertEqual(snap["renamed"], (HOST, NEW_HOST))
        self.assertIn("yeniden eşleştir", snap["summary"])
        self.assertIn(NEW_HOST, os.environ["FRIDAY_REMOTE_HOSTS"].split(","))
        self.assertIn(HOST, os.environ["FRIDAY_REMOTE_HOSTS"].split(","))  # eskisi de kalır
        data = json.loads(telefon.ENV_FILE.read_text(encoding="utf-8"))
        self.assertIn(NEW_HOST, data["FRIDAY_REMOTE_HOSTS"])
        self.user_env.assert_called_once_with(NEW_HOST)
        self.assertEqual(len(self.emitted()), 1)
        self.assertIn("QR", self.emitted()[0])
        self.notify.assert_called_once()
        self.assertEqual(remote_health.current_host(), NEW_HOST)
        self.tick()  # yeni ad artık listede: tekrar söylenmez
        self.emit.assert_not_called()

    def test_stopped_service_is_started(self):
        if os.name != "nt":
            self.skipTest("Windows hizmeti")
        self.ts.service = "STOPPED"
        snap = self.tick()
        self.assertTrue(snap["ok"])
        self.assertTrue(self.ts.ran("sc", "start"))
        self.assertTrue(any("hizmeti" in t for t in self.emitted()))

    def test_service_cannot_start_warns(self):
        if os.name != "nt":
            self.skipTest("Windows hizmeti")
        self.ts.service, self.ts.service_startable = "STOPPED", False
        snap = self.tick()
        self.assertFalse(snap["ok"])
        self.assertIn("hizmeti çalışmıyor", self.emitted()[0])
        self.notify.assert_called_once()

    def test_other_account_lock_warns_with_fix_hint(self):
        self.ts.owner = "PC\\ali"
        snap = self.tick()
        self.assertFalse(snap["ok"])
        self.assertIn("PC\\ali", self.emitted()[0])
        self.assertIn("--duzelt", self.emitted()[0])
        self.assertFalse(self.ts.ran("sc", "start"))  # kilitliyken hizmeti kurcalama
        self.notify.assert_called_once()
        self.ts.owner = ""
        self.tick()
        self.assertIn(remote_health.OK_AGAIN, self.emitted())

    def test_tailscale_missing(self):
        with mock.patch.object(telefon, "tailscale_exe", return_value=None):
            snap = self.tick()
        self.assertFalse(snap["ok"])
        self.assertIn("bulunamadı", self.emitted()[0])

    def test_problem_change_is_reported(self):
        self.ts.backend = "NeedsLogin"
        self.tick()
        self.ts.backend = "NeedsMachineAuth"
        self.tick()
        self.assertEqual(len(self.emitted()), 1)
        self.assertIn("onay", self.emitted()[0])

    def test_check_without_repair_changes_nothing(self):
        self.ts.backend = "Stopped"
        res = remote_health.check({HOST}, repair=False, now=NOW)
        self.assertEqual([i["code"] for i in res["issues"]], ["down"])
        self.assertFalse(self.ts.ran("up"))

    def test_emit_failure_does_not_break(self):
        self.ts.backend = "NeedsLogin"
        snap = remote_health.tick({HOST}, mock.Mock(side_effect=RuntimeError), mock.Mock(side_effect=OSError), now=NOW)
        self.assertFalse(snap["ok"])


class TestStart(unittest.TestCase):
    def tearDown(self):
        remote_health.stop()
        remote_health._health.clear()

    def test_not_started_without_hosts_or_when_disabled(self):
        self.assertIsNone(remote_health.start(hosts_fn=lambda: set()))
        with mock.patch.dict(os.environ, {"FRIDAY_REMOTE_MONITOR": "0"}):
            self.assertIsNone(remote_health.start(hosts_fn=lambda: {HOST}))
        self.assertFalse(remote_health.snapshot()["configured"])

    def test_started_thread_ticks_and_stops(self):
        seen = []
        with mock.patch.object(remote_health, "START_DELAY", 0), \
                mock.patch.object(remote_health, "tick", side_effect=lambda *a, **k: seen.append(a)):
            t = remote_health.start(hosts_fn=lambda: {HOST}, interval=0.01)
            self.assertIsNotNone(t)
            self.assertTrue(remote_health.snapshot()["configured"])
            for _ in range(200):
                if len(seen) >= 2:
                    break
                t.join(0.01)
            remote_health.stop()
            t.join(2)
        self.assertGreaterEqual(len(seen), 2)
        self.assertFalse(t.is_alive())


class TestCheckCommand(_Base):
    def run_check(self, probes=None, sleep=0):
        probes = probes or {}
        out = io.StringIO()

        def fake_probe(url, timeout=5.0):
            return probes.get(url, (200, None))
        with mock.patch.object(telefon, "probe", side_effect=fake_probe), \
                mock.patch.object(telefon, "sleep_ac_seconds", return_value=sleep), \
                contextlib.redirect_stdout(out):
            rc = telefon.check(8770, now=NOW)
        return rc, out.getvalue()

    def test_all_good(self):
        rc, out = self.run_check()
        self.assertEqual(rc, 0)
        self.assertNotIn("✗", out)
        self.assertIn(f"✓ Tailscale bağlı (durum: Running), adres: {HOST}", out)
        self.assertIn(f"https://{HOST} → {TARGET}", out)
        self.assertIn("Her şey yolunda", out)
        self.assertFalse(self.ts.ran("up") or self.ts.ran("serve", "--bg"), "--kontrol hiçbir şeyi değiştirmez")

    def test_problems_have_hints(self):
        self.ts.proxy = ""
        rc, out = self.run_check({f"http://127.0.0.1:8770/": (None, "bağlantı reddedildi"),
                                  f"https://{HOST}/": (502, None)}, sleep=1800)
        self.assertEqual(rc, 1)
        self.assertIn("✗ HTTPS yönlendirmesi", out)
        self.assertIn("✗ FRIDAY bu bilgisayarda cevap veriyor", out)
        self.assertIn("start_friday.bat", out)
        self.assertIn("HTTP 502", out)
        self.assertIn("! Bilgisayar prizdeyken 30 dk", out)
        self.assertIn("3 sorun bulundu", out)
        self.assertFalse(self.ts.ran("serve", "--bg"))

    def test_needs_login_and_unknown_host(self):
        self.ts.backend = "NeedsLogin"
        rc, out = self.run_check()
        self.assertEqual(rc, 1)
        self.assertIn("✗ Tailscale bağlı (durum: NeedsLogin)", out)
        self.assertIn("yeniden giriş", out)

    def test_host_not_configured_and_key_expiring(self):
        os.environ["FRIDAY_REMOTE_HOSTS"] = "eski.tailtest.ts.net"
        self.ts.key_expiry = (NOW + timedelta(days=3)).isoformat()
        rc, out = self.run_check()
        self.assertEqual(rc, 1)
        self.assertIn(f"✗ FRIDAY_REMOTE_HOSTS bu adresi içeriyor ({HOST})", out)
        self.assertIn("✗ Tailscale anahtarı 3 gün", out)
        self.assertIn("Disable key expiry", out)

    def test_main_kontrol_flag(self):
        with mock.patch.object(telefon, "check", return_value=0) as chk, \
                mock.patch.object(sys, "argv", ["telefon.py", "--kontrol"]):
            self.assertEqual(telefon.main(), 0)
        chk.assert_called_once()


class TestUiIntegration(unittest.TestCase):
    def test_head_probe_needs_no_token_and_checks_host(self):
        import http.client
        import ui
        with mock.patch.dict(os.environ, {"FRIDAY_REMOTE_HOSTS": "", "FRIDAY_PWA_HOSTS": ""}):
            ui.start(ports=[0])
            try:
                got = []
                for host, path in ((f"127.0.0.1:{ui._port}", "/"), (f"127.0.0.1:{ui._port}", "/api/x"),
                                   ("evil.example", "/")):
                    c = http.client.HTTPConnection("127.0.0.1", ui._port, timeout=5)
                    c.request("HEAD", path, headers={"Host": host})
                    r = c.getresponse()
                    got.append((r.status, r.read()))
                    c.close()
            finally:
                ui.stop()
        self.assertEqual(got, [(200, b""), (404, b""), (403, b"")])

    def test_remote_url_prefers_live_host(self):
        import ui
        with mock.patch.dict(os.environ, {"FRIDAY_REMOTE_HOSTS": f"aaa.tailtest.ts.net,{NEW_HOST}"}),                 mock.patch.object(ui, "_token", "x" * 40),                 mock.patch.dict(remote_health._health, {"configured": True, "host": NEW_HOST}):
            self.assertTrue(ui.remote_url().startswith(f"https://{NEW_HOST}/?t="))
        with mock.patch.dict(os.environ, {"FRIDAY_REMOTE_HOSTS": f"aaa.tailtest.ts.net,{NEW_HOST}"}),                 mock.patch.object(ui, "_token", "x" * 40),                 mock.patch.dict(remote_health._health, {"configured": True, "host": "baska.ts.net"}):
            self.assertTrue(ui.remote_url().startswith("https://aaa.tailtest.ts.net/?t="))

    def test_uibridge_action(self):
        import uibridge
        with mock.patch.dict(remote_health._health, {"configured": True, "ok": True, "summary": "hazır"}, clear=True):
            r = uibridge._act_remote_health("remote_health", {})
        self.assertEqual(r["data"]["summary"], "hazır")
        self.assertIn("remote_health", uibridge._ACTION_ROUTES)


if __name__ == "__main__":
    unittest.main()
