"""Telefonu Bağla (telefon.py + wizard /api/phone/connect + uibridge phone_pair).
Gerçek tailscale / winget / kayıt defteri asla çağrılmaz: hepsi taklit edilir."""
import contextlib
import http.client
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
import telefon  # noqa: E402
import ui  # noqa: E402
import wizard  # noqa: E402

HOST = "pc.tailtest.ts.net"
EXE = r"C:\fake\tailscale.exe"
UP = {"BackendState": "Running", "Self": {"DNSName": HOST + ".", "HostName": "PC"}}
SERVE_OK = {"TCP": {"443": {"HTTPS": True}},
            "Web": {f"{HOST}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8770"}}}}}


def _cp(stdout="", rc=0):
    return subprocess.CompletedProcess([], rc, stdout=stdout, stderr="")


def _decode_svg(svg):
    """SVG yolundan görüntü kurup OpenCV ile QR'ı okur (cv2 yoksa None)."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None
    n = int(re.search(r'viewBox="0 0 (\d+)', svg).group(1))
    img = np.full((n, n), 255, np.uint8)
    for x, y in re.findall(r"M(\d+) (\d+)h", svg):
        img[int(y), int(x)] = 0
    img = cv2.resize(img, (n * 8, n * 8), interpolation=cv2.INTER_NEAREST)
    return cv2.QRCodeDetector().detectAndDecode(img)[0]


class _Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_telefon_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.dict(os.environ, {"FRIDAY_REMOTE_HOSTS": "", "FRIDAY_PWA_HOSTS": ""})
        p.start()
        self.addCleanup(p.stop)
        for obj, name, val in ((ui, "TOKEN_FILE", self.tmp / "tok.txt"),
                               (telefon, "ENV_FILE", self.tmp / "servis_env.json"),
                               (telefon, "PAIR_FILE", self.tmp / "pair" / "eslestir.html"),
                               (telefon, "POLL_SEC", 0.01),
                               (telefon.webbrowser, "open", mock.Mock()),
                               (telefon, "write_user_env", mock.Mock(return_value=False))):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)


class TestTailscaleParsing(_Tmp):
    def test_status_dns_and_up(self):
        with mock.patch.object(telefon, "_run", return_value=_cp(json.dumps(UP))) as run:
            st = telefon.status(EXE)
        run.assert_called_once_with([EXE, "status", "--json"], timeout=10)
        self.assertTrue(telefon.is_up(st))
        self.assertEqual(telefon.dns_name(st), HOST)  # sondaki nokta atılır

    def test_in_use_by_parses_lock_owner(self):
        msg = "Error: Tailscale already in use by PC\\ali, pid 1234"
        for out, err, want in ((msg, "", "PC\\ali"), ("", msg, "PC\\ali"), ("100.1.2.3 pc user@ windows -", "", "")):
            cp = subprocess.CompletedProcess([], 1, stdout=out, stderr=err)
            with mock.patch.object(telefon, "_run", return_value=cp):
                self.assertEqual(telefon.in_use_by(EXE), want)
        with mock.patch.object(telefon, "_run", side_effect=OSError):
            self.assertEqual(telefon.in_use_by(EXE), "")

    def test_fix_multi_user_script_sanitizes_and_spares_self(self):
        if os.name != "nt":
            self.skipTest("Windows")
        tmp = Path(tempfile.mkdtemp(prefix="friday_fix_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(telefon.tempfile, "gettempdir", return_value=str(tmp)),                 mock.patch.object(telefon, "_run", return_value=_cp("", 1)) as run:
            self.assertFalse(telefon.fix_multi_user("PC\\ali'; del x #"))
            ps = (tmp / "friday_tailscale_fix.ps1").read_text(encoding="utf-8-sig")
            self.assertIn("$u = 'ali del x'", ps)
            self.assertIn("UnattendedMode", ps)
            self.assertIn("RunAs", run.call_args.args[0][-1])
            with mock.patch.dict(os.environ, {"USERNAME": "Ali"}):
                telefon.fix_multi_user("PC\\ali")
            self.assertIn("$u = ''", (tmp / "friday_tailscale_fix.ps1").read_text(encoding="utf-8-sig"))

    def test_status_not_logged_in_and_garbage(self):
        with mock.patch.object(telefon, "_run", return_value=_cp(json.dumps({"BackendState": "NeedsLogin"}), 1)):
            self.assertFalse(telefon.is_up(telefon.status(EXE)))
        with mock.patch.object(telefon, "_run", return_value=_cp("not json")):
            self.assertEqual(telefon.status(EXE), {})
        with mock.patch.object(telefon, "_run", side_effect=subprocess.TimeoutExpired("x", 10)):
            self.assertEqual(telefon.status(EXE), {})

    def test_serve_ok_matches_only_same_target(self):
        with mock.patch.object(telefon, "_run", return_value=_cp(json.dumps(SERVE_OK))):
            self.assertTrue(telefon.serve_ok(EXE, HOST, 8770))
            self.assertFalse(telefon.serve_ok(EXE, HOST, 8771))
            self.assertFalse(telefon.serve_ok(EXE, "other.ts.net", 8770))
        with mock.patch.object(telefon, "_run", return_value=_cp("{}")):
            self.assertFalse(telefon.serve_ok(EXE, HOST, 8770))

    def test_ensure_serve_is_idempotent(self):
        with mock.patch.object(telefon, "serve_ok", return_value=True), \
                mock.patch.object(telefon, "run_with_link") as rwl:
            self.assertTrue(telefon.ensure_serve(EXE, HOST, 8770))
        rwl.assert_not_called()
        with mock.patch.object(telefon, "serve_ok", return_value=False), \
                mock.patch.object(telefon, "run_with_link", return_value=True) as rwl,                 contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(telefon.ensure_serve(EXE, HOST, 8770))
        self.assertEqual(rwl.call_args[0][0], [EXE, "serve", "--bg", "http://127.0.0.1:8770"])


class _FakeProc:
    def __init__(self, lines, rc=None):
        self.stdout = iter(lines)
        self.rc = rc
        self.terminated = False

    def poll(self):
        return self.rc

    def terminate(self):
        self.terminated = True


class TestRunWithLinkAndLogin(_Tmp):
    def test_opens_login_link_and_waits_until_done(self):
        link = "https://login.tailscale.com/a/abc123"
        proc = _FakeProc([f"To authenticate, visit:\n", f"\t{link}\n"])
        calls = iter([False, False, True])
        with mock.patch.object(telefon.subprocess, "Popen", return_value=proc),                 contextlib.redirect_stdout(io.StringIO()):
            ok = telefon.run_with_link([EXE, "up"], lambda: next(calls, True), timeout=5)
        self.assertTrue(ok)
        telefon.webbrowser.open.assert_called_once_with(link)
        self.assertTrue(proc.terminated)

    def test_failed_command_without_link_returns_quickly(self):
        proc = _FakeProc(["error\n"], rc=1)
        with mock.patch.object(telefon.subprocess, "Popen", return_value=proc):
            self.assertFalse(telefon.run_with_link([EXE, "up"], lambda: False, timeout=60))
        telefon.webbrowser.open.assert_not_called()

    def test_login_runs_tailscale_up(self):
        with mock.patch.object(telefon, "run_with_link", return_value=True) as rwl, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(telefon.login(EXE))
        self.assertEqual(rwl.call_args[0][0], [EXE, "up"])


class TestInstall(_Tmp):
    def test_declined_install_runs_nothing(self):
        with mock.patch.object(telefon.subprocess, "run") as run, contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(telefon.install_tailscale(lambda q, d=True: False))
        run.assert_not_called()

    def test_accepted_install_uses_winget(self):
        with mock.patch.object(telefon.shutil, "which", return_value="winget.exe"), \
                mock.patch.object(telefon.subprocess, "run") as run, \
                mock.patch.object(telefon, "tailscale_exe", return_value=EXE), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(telefon.install_tailscale(lambda q, d=True: True), EXE)
        run.assert_called_once_with(["winget", "install", "-e", "--id", "Tailscale.Tailscale"])


class TestEnvAndToken(_Tmp):
    def test_merge_hosts(self):
        self.assertEqual(telefon.merge_hosts("", HOST), HOST)
        self.assertEqual(telefon.merge_hosts(f" {HOST.upper()} ", HOST), HOST.upper())
        self.assertEqual(telefon.merge_hosts("a.ts.net", HOST), f"a.ts.net,{HOST}")

    def test_env_file_merge_keeps_other_keys_and_is_idempotent(self):
        f = telefon.ENV_FILE
        f.write_text(json.dumps({"FRIDAY_X": "1", "FRIDAY_PWA_HOSTS": "old.ts.net"}), encoding="utf-8-sig")
        self.assertTrue(telefon.write_env_file(HOST))
        raw = f.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(data, {"FRIDAY_X": "1", "FRIDAY_PWA_HOSTS": f"old.ts.net,{HOST}",
                                "FRIDAY_REMOTE_HOSTS": HOST})
        self.assertFalse(telefon.write_env_file(HOST))

    def test_env_file_missing_or_corrupt(self):
        self.assertTrue(telefon.write_env_file(HOST))
        telefon.ENV_FILE.write_text("{bozuk", encoding="utf-8")
        self.assertTrue(telefon.write_env_file(HOST))
        self.assertEqual(json.loads(telefon.ENV_FILE.read_text(encoding="utf-8"))["FRIDAY_REMOTE_HOSTS"], HOST)

    def test_token_reuses_ui_token_file(self):
        tok = telefon.ensure_token(HOST)
        self.assertGreaterEqual(len(tok), 32)
        self.assertEqual(ui.TOKEN_FILE.read_text(encoding="utf-8"), tok)
        self.assertEqual(telefon.ensure_token(HOST), tok)
        self.assertEqual(ui._session_token(), tok)  # FRIDAY yeniden açılınca aynı anahtar
        self.assertEqual(telefon.pair_url(HOST, tok), f"https://{HOST}/?t={tok}")


class TestPairPage(_Tmp):
    URL = f"https://{HOST}/?t=" + "x" * 43

    def test_page_has_qr_copy_and_steps(self):
        page = telefon.write_pair_page(self.URL)
        html = page.read_text(encoding="utf-8")
        self.assertIn("<svg", html)
        self.assertIn(f'value="{self.URL}"', html)
        self.assertIn("Kopyala", html)
        for s in ("Tailscale", "aynı hesapla", "FRIDAY</b> uygulamasını kur", "QR tara"):
            self.assertIn(s, html)
        self.assertNotIn("http://", html.replace("http://www.w3.org/2000/svg", ""))  # dış kaynak yok

    def test_qr_decodes_to_url(self):
        svg = telefon.qr_svg(self.URL)
        if svg is None:
            self.skipTest("qrcode paketi yok")
        got = _decode_svg(svg)
        if got is None:
            self.skipTest("opencv yok")
        self.assertEqual(got, self.URL)

    def test_without_qrcode_package_page_still_has_link(self):
        with mock.patch.dict(sys.modules, {"qrcode": None}):
            self.assertIsNone(telefon.qr_svg(self.URL))
            html = telefon.pair_html(self.URL)
        self.assertNotIn("<svg", html)
        self.assertIn(self.URL, html)


class TestConnectFlow(_Tmp):
    def _patches(self, **kw):
        d = dict(tailscale_exe=EXE, status=UP, ensure_serve=True, ensure_qrcode=True,
                 friday_running=True, service_installed=True, sleep_ac_seconds=0, disable_sleep_ac=True,
                 in_use_by="", set_unattended=True, fix_multi_user=True)
        d.update(kw)
        stack = contextlib.ExitStack()
        mocks = {k: stack.enter_context(mock.patch.object(telefon, k, return_value=v)) for k, v in d.items()}
        return stack, mocks

    def test_happy_path_writes_everything_and_never_prints_token(self):
        out = io.StringIO()
        stack, m = self._patches()
        with stack, contextlib.redirect_stdout(out):
            rc = telefon.connect(8770, ask_fn=lambda q, d=True: self.fail("soru sorulmamalı"))
        self.assertEqual(rc, 0)
        m["ensure_serve"].assert_called_once_with(EXE, HOST, 8770)
        telefon.write_user_env.assert_called_once_with(HOST)
        tok = ui.TOKEN_FILE.read_text(encoding="utf-8")
        self.assertNotIn(tok, out.getvalue())
        self.assertIn("yeniden açın", out.getvalue())  # ayar değişti ve FRIDAY açık
        self.assertIn(f"https://{HOST}/?t={tok}", telefon.PAIR_FILE.read_text(encoding="utf-8"))
        telefon.webbrowser.open.assert_called_once_with(telefon.PAIR_FILE.as_uri())
        self.assertEqual(json.loads(telefon.ENV_FILE.read_text(encoding="utf-8"))["FRIDAY_PWA_HOSTS"], HOST)

    def test_second_run_no_restart_message(self):
        stack, _ = self._patches()
        with stack, contextlib.redirect_stdout(io.StringIO()):
            telefon.connect(8770)
        out = io.StringIO()
        stack, _ = self._patches()
        with stack, contextlib.redirect_stdout(out):
            self.assertEqual(telefon.connect(8770), 0)
        self.assertNotIn("yeniden açın", out.getvalue())
        self.assertIn("zaten vardı", out.getvalue())

    def test_friday_closed_offers_start(self):
        stack, m = self._patches(friday_running=False, start_friday=True)
        asked = []
        with stack, contextlib.redirect_stdout(io.StringIO()):
            telefon.connect(8770, ask_fn=lambda q, d=True: asked.append(q) or True)
        self.assertEqual(len(asked), 1)
        m["start_friday"].assert_called_once()

    def test_no_tailscale_and_declined(self):
        stack, m = self._patches(tailscale_exe=None, install_tailscale=None)
        with stack, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(telefon.connect(8770), 1)
        m["ensure_serve"].assert_not_called()
        self.assertFalse(telefon.ENV_FILE.exists())

    def test_not_logged_in_runs_login(self):
        stack, m = self._patches(login=True)
        m["status"].side_effect = [{"BackendState": "NeedsLogin"}, UP]
        with stack, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(telefon.connect(8770), 0)
        m["login"].assert_called_once_with(EXE)

    def test_login_failure_stops(self):
        stack, m = self._patches(status={"BackendState": "NeedsLogin"}, login=False)
        with stack, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(telefon.connect(8770), 1)
        m["ensure_serve"].assert_not_called()

    def test_sleep_on_ac_asks_and_only_changes_on_yes(self):
        for answer in (False, True):
            stack, m = self._patches(sleep_ac_seconds=1800)
            asked = []
            out = io.StringIO()
            with stack, contextlib.redirect_stdout(out):
                self.assertEqual(telefon.connect(8770, ask_fn=lambda q, d=True: asked.append(q) or answer), 0)
            self.assertEqual(len(asked), 1)
            self.assertIn("uyku", asked[0])
            self.assertEqual(m["disable_sleep_ac"].called, answer)
            self.assertIn("30 dk", out.getvalue())
            self.assertIn("Her zaman açık VPN", out.getvalue())

    def test_key_expiry_tip_printed(self):
        st = dict(UP, Self=dict(UP["Self"], KeyExpiry="2030-01-01T00:00:00Z"))
        stack, _ = self._patches(status=st)
        out = io.StringIO()
        with stack, contextlib.redirect_stdout(out):
            self.assertEqual(telefon.connect(8770), 0)
        self.assertIn("Disable key expiry", out.getvalue())

    def test_unattended_set_after_login(self):
        stack, m = self._patches()
        with stack, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(telefon.connect(8770), 0)
        m["set_unattended"].assert_called_once_with(EXE)
        m["fix_multi_user"].assert_not_called()

    def test_other_account_lock_asks_then_fixes(self):
        for answer in (False, True):
            stack, m = self._patches(in_use_by="PC\\ali")
            asked = []
            with stack, contextlib.redirect_stdout(io.StringIO()):
                rc = telefon.connect(8770, ask_fn=lambda q, d=True: asked.append(q) or answer)
            self.assertIn("ali", asked[0])
            self.assertEqual(rc, 0 if answer else 1)
            self.assertEqual(m["fix_multi_user"].called, answer)

    def test_other_account_lock_fix_fails_stops(self):
        stack, m = self._patches(in_use_by="PC\\ali", fix_multi_user=False)
        with stack, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(telefon.connect(8770, ask_fn=lambda q, d=True: True), 1)
        m["ensure_serve"].assert_not_called()

    def test_serve_failure_writes_nothing(self):
        stack, _ = self._patches(ensure_serve=False)
        with stack, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(telefon.connect(8770), 1)
        self.assertFalse(telefon.ENV_FILE.exists())
        self.assertFalse(ui.TOKEN_FILE.exists())


class TestWizardPhoneButton(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_wiz_phone_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_endpoint_in_test_mode_and_launch(self):
        srv = wizard.WizardServer(("127.0.0.1", 0), base=self.tmp, enable_launch=False)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("POST", "/api/phone/connect", b"{}", {"X-Wizard-Token": srv.token})
            r = conn.getresponse()
            body = json.loads(r.read().decode("utf-8"))
            conn.close()
            self.assertEqual(r.status, 200)
            self.assertFalse(body["ok"])
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("POST", "/api/phone/connect", b"{}")
            self.assertEqual(conn.getresponse().status, 403)
            conn.close()
        finally:
            srv.shutdown()
            srv.server_close()

        (self.tmp / "telefon_bagla.bat").write_text("@echo off\r\n", encoding="ascii")
        st = wizard.WizardState(base=self.tmp)
        with mock.patch.object(wizard.subprocess, "Popen") as popen:
            self.assertTrue(st.connect_phone()["ok"])
        args = popen.call_args[0][0]
        self.assertEqual(args[:3], ["cmd", "/c", "start"])
        self.assertEqual(args[-1], str(self.tmp / "telefon_bagla.bat"))

    def test_wizard_html_has_phone_button(self):
        html = (BASE / "ui" / "wizard.html").read_text(encoding="utf-8")
        self.assertIn('id="wizPhoneBtn"', html)
        self.assertIn("'/api/phone/connect'", html)


class TestUiPhonePair(_Tmp):
    def setUp(self):
        super().setUp()
        import uibridge
        self.ub = uibridge

    def test_not_configured(self):
        with mock.patch.object(ui, "_token", "t" * 43):
            r = self.ub.ui_action("phone_pair", {})
        self.assertTrue(r["ok"])
        self.assertFalse(r["data"]["configured"])
        self.assertIn("telefon_bagla.bat", r["message"])

    def test_configured_returns_url_and_qr(self):
        tok = "t" * 43
        with mock.patch.dict(os.environ, {"FRIDAY_REMOTE_HOSTS": HOST}), mock.patch.object(ui, "_token", tok):
            r = self.ub.ui_action("phone_pair", {})
        self.assertTrue(r["ok"])
        self.assertEqual(r["data"]["url"], f"https://{HOST}/?t={tok}")
        if telefon.qr_svg("x") is not None:
            self.assertTrue(r["data"]["svg"].startswith("<svg"))

    def test_refused_for_remote_request(self):
        with mock.patch.dict(os.environ, {"FRIDAY_REMOTE_HOSTS": HOST}), mock.patch.object(ui, "_token", "t" * 43), \
                mock.patch.object(ui, "is_remote_request", return_value=True):
            r = self.ub.ui_action("phone_pair", {})
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], 403)


if __name__ == "__main__":
    unittest.main()
