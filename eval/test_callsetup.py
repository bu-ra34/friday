"""WhatsApp aramaları tek tık kurulumu (callsetup.py). Hiçbir şey gerçekten indirilmez / kurulmaz / ses ayarı
değişmez: tüm dış adımlar sahtedir (DOWNLOAD, VERIFY, RUN_ELEVATED, WINGET, POLICY ...)."""
import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
import bridge  # noqa: E402
import callsetup  # noqa: E402
import wacall  # noqa: E402

GUID = "{11111111-2222-3333-4444-555555555555}"


def make_zip(path, names=("VBCABLE_Setup_x64.exe", "readme.txt")):
    with zipfile.ZipFile(path, "w") as z:
        for n in names:
            z.writestr(n, b"MZ fake")
    return path


class FakePolicy:
    def __init__(self, current=None, accept=True):
        self.current = dict(current or {})  # pid -> aygıt kimliği
        self.accept = accept
        self.sets = []

    def get(self, pid, flow, role):
        if pid not in self.current:
            raise OSError("E_INVALIDARG")
        return self.current[pid]

    def set(self, pid, flow, dev):
        self.sets.append((pid, flow, dev))
        if not self.accept:
            raise OSError("reddedildi")
        self.current[pid] = dev


class FakeUia:
    def __init__(self, seq):
        self.seq = list(seq)

    def logged_in(self):
        return self.seq.pop(0) if len(self.seq) > 1 else self.seq[0]


class Base(unittest.TestCase):
    def setUp(self):
        self.st = {"cable": False, "installed": True, "running": True, "mods": set(), "pids": {101, 102}}
        self.calls = []
        self.policy = FakePolicy()
        self.uia = FakeUia([True])
        tmp = Path(tempfile.mkdtemp(prefix="friday_cs_test_"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        self.tmp = tmp

        def download(url, dest):
            self.calls.append(("download", url))
            return make_zip(dest)

        def elevated(exe):
            self.calls.append(("elevated", Path(exe).name))
            self.st["cable"] = True
            return "EXIT:0"

        def pip(pkgs):
            self.calls.append(("pip", tuple(pkgs)))
            self.st["mods"].clear()
            return True, ""

        patches = {
            "DOWNLOAD": download, "ZIP_URL": lambda: callsetup.VBC_FALLBACK,
            "VERIFY": lambda exe: (True, "CN=Vincent Burel"), "RUN_ELEVATED": elevated,
            "WINGET": lambda: self.calls.append(("winget",)) or self.st.update(installed=True) or True,
            "OPEN_STORE": lambda: self.calls.append(("store",)),
            "START_APP": lambda: self.calls.append(("start",)) or self.st.update(running=True),
            "PIP": pip, "POLICY": self.policy,
            "CABLE_PRESENT": lambda: self.st["cable"], "CABLE_GUID": lambda: GUID if self.st["cable"] else None,
            "SLEEP": lambda s: None, "CABLE_WAIT": 0, "INSTALL_WAIT": 0, "START_WAIT": 0, "LOGIN_WAIT": 0,
            "_refresh_sounddevice": lambda: None,
        }
        for k, v in patches.items():
            p = mock.patch.object(callsetup, k, v)
            p.start()
            self.addCleanup(p.stop)
        for k, v in {"_has": lambda m: m not in self.st["mods"], "_installed": lambda: self.st["installed"],
                     "_running": lambda: self.st["running"], "_pids": lambda: set(self.st["pids"]),
                     "UIA": self.uia, "readiness": lambda force=False: {"ready": True}}.items():
            p = mock.patch.object(wacall, k, v)
            p.start()
            self.addCleanup(p.stop)

    def run_setup(self):
        log, qr = [], []
        r = callsetup.ensure_ready(log.append, qr.append)
        return r, log, qr, {s["id"]: s["state"] for s in r["steps"]}


class EnsureReady(Base):
    def test_full_install_one_uac(self):
        self.st.update(mods={"soundcard", "psutil"}, installed=False, running=False)
        r, log, qr, states = self.run_setup()
        self.assertTrue(r["ok"], r["text"])
        self.assertEqual(states, {"deps": "fixed", "cable": "fixed", "app": "fixed", "login": "ok", "mic": "fixed"})
        self.assertEqual([c for c in self.calls if c[0] == "elevated"], [("elevated", "VBCABLE_Setup_x64.exe")])
        self.assertIn(("winget",), self.calls)
        self.assertNotIn(("store",), self.calls)
        self.assertEqual(self.calls[0][0], "pip")
        # yalnız WhatsApp süreçleri, yalnız kayıt (CAPTURE) yönü; varsayılan mikrofon hiç değişmez
        self.assertTrue(self.policy.sets)
        for pid, flow, dev in self.policy.sets:
            self.assertIn(pid, (101, 102))
            self.assertEqual(flow, callsetup.CAPTURE)
            self.assertIn(GUID, dev)
        self.assertIn("HAZIR", r["text"])

    def test_idempotent_when_ready(self):
        self.st["cable"] = True
        self.policy.current = {101: callsetup.device_id(GUID, callsetup.CAPTURE)}
        r, _, _, states = self.run_setup()
        self.assertTrue(r["ok"])
        self.assertEqual(set(states.values()), {"ok"})
        self.assertEqual(self.calls, [])
        self.assertEqual(self.policy.sets, [])

    def test_bad_signature_aborts(self):
        with mock.patch.object(callsetup, "VERIFY", lambda exe: (False, "CN=Evil")):
            r, _, _, states = self.run_setup()
        self.assertEqual(states["cable"], "failed")
        self.assertEqual(states["mic"], "skipped")
        self.assertNotIn("elevated", [c[0] for c in self.calls])
        self.assertIn("imzası doğrulanamadı", r["text"])
        self.assertFalse(r["ok"])

    def test_uac_declined(self):
        with mock.patch.object(callsetup, "RUN_ELEVATED", lambda exe: "CANCELLED"):
            r, _, _, states = self.run_setup()
        self.assertEqual(states["cable"], "failed")
        self.assertIn("UAC", r["text"])

    def test_reboot_needed(self):
        with mock.patch.object(callsetup, "RUN_ELEVATED", lambda exe: "EXIT:0"):
            r, _, _, states = self.run_setup()
        self.assertEqual(states["cable"], "manual")
        self.assertTrue(r["reboot"])
        self.assertIn("yeniden başlat", r["text"])

    def test_store_fallback(self):
        self.st["installed"] = False
        with mock.patch.object(callsetup, "WINGET", lambda: False):
            r, _, _, states = self.run_setup()
        self.assertIn(("store",), self.calls)
        self.assertEqual(states["app"], "failed")
        self.assertEqual(states["login"], "skipped")

    def test_qr_then_login(self):
        self.st["cable"] = True
        self.uia.seq = [False, False, False, True]
        with mock.patch.object(callsetup, "LOGIN_WAIT", 60):  # SLEEP sahte: beklemeden yoklar
            r, log, qr, states = self.run_setup()
        self.assertEqual(states["login"], "fixed")
        self.assertEqual(qr, [callsetup.QR_TEXT, None])
        self.assertIn(callsetup.QR_TEXT, log)

    def test_qr_timeout(self):
        self.st["cable"] = True
        self.uia.seq = [False]
        r, _, qr, states = self.run_setup()
        self.assertEqual(states["login"], "failed")
        self.assertEqual(qr[-1], None)

    def test_mic_policy_refused_falls_back_to_manual(self):
        self.st["cable"] = True
        self.policy.accept = False
        r, _, _, states = self.run_setup()
        self.assertEqual(states["mic"], "manual")
        self.assertIn("Ses karıştırıcısı", r["text"])

    def test_step_exception_does_not_stop_setup(self):
        with mock.patch.object(callsetup, "step_deps", side_effect=RuntimeError("boom")):
            r, _, _, states = self.run_setup()
        self.assertEqual(states["deps"], "failed")
        self.assertIn("cable", states)


class Helpers(unittest.TestCase):
    def test_unsafe_zip_rejected(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        for bad in ("../evil.exe", "/abs.exe", "C:/x.exe"):
            z = make_zip(d / "bad.zip", (bad, "VBCABLE_Setup_x64.exe"))
            with self.assertRaises(callsetup.SetupError):
                callsetup._extract(z, d / "out")
        z = make_zip(d / "missing.zip", ("readme.txt",))
        with self.assertRaises(callsetup.SetupError):
            callsetup._extract(z, d / "out2")
        exe = callsetup._extract(make_zip(d / "ok.zip"), d / "out3")
        self.assertEqual(exe.name, "VBCABLE_Setup_x64.exe")

    def test_safe_url_only_vb_audio_https(self):
        self.assertTrue(callsetup._safe_url("https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack46.zip"))
        for bad in ("http://vb-audio.com/Cable/", "https://evil.com/x.zip", "https://vb-audio.com.evil.com/x"):
            self.assertFalse(callsetup._safe_url(bad), bad)

    def test_zip_url_picks_newest(self):
        html = ('<a href="https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack43.zip">'
                '<a href="https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack45.zip">').encode()
        with mock.patch.object(callsetup, "_fetch", return_value=html):
            self.assertTrue(callsetup.cable_zip_url().endswith("Pack45.zip"))
        with mock.patch.object(callsetup, "_fetch", side_effect=OSError):
            self.assertEqual(callsetup.cable_zip_url(), callsetup.VBC_FALLBACK)

    def test_verify_signer_rules(self):
        for out, ok in (('{"status":"Valid","signer":"CN=Vincent Burel, O=VB-Audio"}', True),
                        ('{"status":"Valid","signer":"CN=BUREL VINCENT Entrepreneur individuel, O=BUREL VINCENT, L=Eymet, C=FR"}', True),
                        ('{"status":"Valid","signer":"CN=Evil, STREET=Vincent Burel sok."}', False),
                        ('{"status":"HashMismatch","signer":"CN=BUREL VINCENT"}', False),
                        ('{"status":"Valid","signer":"CN=Someone Else"}', False),
                        ('{"status":"NotSigned","signer":""}', False), ("garbage", False)):
            with mock.patch.object(callsetup, "_ps", return_value=out):
                self.assertEqual(callsetup._verify("x.exe")[0], ok, out)

    def test_device_id_format(self):
        d = callsetup.device_id(GUID, callsetup.CAPTURE)
        self.assertTrue(d.startswith("\\\\?\\SWD#MMDEVAPI#{0.0.1.00000000}." + GUID))
        self.assertTrue(d.endswith(callsetup.EP_CAPTURE))
        self.assertEqual(callsetup._guid_in(d), GUID)

    def test_policy_never_uses_clearall(self):
        self.assertEqual((callsetup._AudioPolicy.SET, callsetup._AudioPolicy.GET), (25, 26))
        src = (BASE / "callsetup.py").read_text(encoding="utf-8")
        self.assertNotIn("27)", src.replace("(27) ASLA", ""))
        self.assertFalse(list(BASE.glob("**/VBCABLE_Setup*.exe")), "sürücü ikili dosyası depoya konmamalı")


class Job(Base):
    def test_start_status_and_no_double_start(self):
        self.st["cable"] = True
        callsetup._job["running"] = False
        notes = []
        self.assertTrue(callsetup.start(notify=lambda t, m: notes.append(t), wait=True))
        s = callsetup.status()
        self.assertTrue(s["done"] and s["ok"] and not s["running"])
        self.assertTrue(s["log"])
        self.assertEqual(notes[-1], "WhatsApp aramaları")
        with mock.patch.dict(callsetup._job, {"running": True}):
            self.assertFalse(callsetup.start(notify=lambda *a: None))


class BridgeOffer(unittest.TestCase):
    def test_call_setup_action(self):
        with mock.patch.object(callsetup, "start", return_value=True):
            self.assertIn("kurulumunu başlattım", bridge._call_setup())
        with mock.patch.object(callsetup, "start", return_value=False):
            self.assertIn("zaten sürüyor", bridge._call_setup())

    def test_not_ready_offers_setup(self):
        r = {"ready": False}
        with mock.patch.object(wacall, "settings", return_value={"mode": "auto"}), \
                mock.patch.object(wacall, "readiness", return_value=r), \
                mock.patch.object(wacall, "missing_names", return_value=["Sanal ses kablosu"]):
            out = bridge._wa_route("call", "Annem|selam")
        self.assertIn("Sanal ses kablosu", out)
        self.assertIn("'aramaları kur'", out)


if __name__ == "__main__":
    unittest.main()
