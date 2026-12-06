"""phone.py / deploy.py / brain.sh testleri. Gerçek Termux/am komutu çalışmaz: subprocess taklit edilir."""
import importlib
import io
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

MOBILE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(MOBILE))

with mock.patch.dict(sys.modules, {"core": None}):  # core'suz yükle: yedek dekoratör devrede
    sys.modules.pop("phone", None)
    phone = importlib.import_module("phone")
import deploy  # noqa: E402


def done(stdout="", rc=0, stderr=""):
    return subprocess.CompletedProcess([], rc, stdout, stderr)


class Calls:
    """subprocess.run yerine: argv'leri kaydeder, komuta göre cevap verir."""
    def __init__(self, answers=None):
        self.argv, self.answers = [], answers or {}

    def __call__(self, argv, **kw):
        self.argv.append(list(argv))
        a = self.answers.get(argv[0], done())
        if isinstance(a, BaseException):
            raise a
        return a(argv) if callable(a) else a


def patched(answers=None):
    c = Calls(answers)
    return c, mock.patch.object(phone.subprocess, "run", c)


class AlarmTests(unittest.TestCase):
    def test_parse_formats(self):
        cases = {"7": [(7, 0)], "7:30": [(7, 30)], "07.30": [(7, 30)], "19:05": [(19, 5)], "0730": [(7, 30)],
                 "saat 6": [(6, 0)], "06:30, 06:40": [(6, 30), (6, 40)], "6:30 ve 7.15; 23:59": [(6, 30), (7, 15), (23, 59)],
                 "0:00": [(0, 0)], " 7 : 05 ": [(7, 5)]}
        for s, want in cases.items():
            self.assertEqual(phone.parse_times(s), want, s)

    def test_parse_invalid(self):
        for s in ["", "24:00", "7:60", "yarın", "25", "7:30:10", "-1", ", ,"]:
            with self.assertRaises(ValueError, msg=s):
                phone.parse_times(s)

    def test_exact_am_argv(self):
        c, p = patched()
        with p:
            r = phone.set_alarm("7:05", "Uyan")
        self.assertEqual(c.argv, [["am", "start", "-a", "android.intent.action.SET_ALARM",
                                   "--ei", "android.intent.extra.alarm.HOUR", "7", "--ei", "android.intent.extra.alarm.MINUTES", "5",
                                   "--es", "android.intent.extra.alarm.MESSAGE", "Uyan",
                                   "--ez", "android.intent.extra.alarm.SKIP_UI", "true"]])
        self.assertIn("07:05", r)

    def test_multiple_and_no_label(self):
        c, p = patched()
        with p:
            r = phone.set_alarm("06:30, 06:40")
        self.assertEqual(len(c.argv), 2)
        self.assertNotIn("--es", c.argv[0])
        self.assertEqual(c.argv[1][7:10], ["--ei", "android.intent.extra.alarm.MINUTES", "40"])
        self.assertIn("06:30, 06:40", r)

    def test_invalid_runs_nothing(self):
        c, p = patched()
        with p:
            r = phone.set_alarm("25:99")
        self.assertEqual(c.argv, [])
        self.assertIn("anlaşılamadı", r)

    def test_am_error_output(self):
        _, p = patched({"am": done("Error: Activity not started")})
        with p:
            self.assertIn("kurulamadı", phone.set_alarm("8"))

    def test_missing_and_timeout(self):
        _, p = patched({"am": FileNotFoundError()})
        with p:
            self.assertIn("komutu yok", phone.set_alarm("8"))
        _, p = patched({"termux-battery-status": subprocess.TimeoutExpired("x", 15)})
        with p:
            self.assertIn("cevap vermedi", phone.battery())

    def test_timer(self):
        c, p = patched()
        with p:
            r = phone.set_timer("2", "30")
        self.assertEqual(c.argv[0], ["am", "start", "-a", "android.intent.action.SET_TIMER",
                                     "--ei", "android.intent.extra.alarm.LENGTH", "150",
                                     "--ez", "android.intent.extra.alarm.SKIP_UI", "true"])
        self.assertIn("2 dk 30 sn", r)
        with p:
            self.assertIn("arasında", phone.set_timer("0"))
            self.assertIn("anlaşılamadı", phone.set_timer("beş"))
        self.assertEqual(len(c.argv), 1)


class DeviceTests(unittest.TestCase):
    def test_battery(self):
        js = {"health": "GOOD", "percentage": 58, "plugged": "UNPLUGGED", "status": "DISCHARGING", "temperature": 33.2}
        _, p = patched({"termux-battery-status": done(json.dumps(js))})
        with p:
            self.assertEqual(phone.battery(), "Pil %58, şarjda değil, 33 °C")
        self.assertEqual(phone.format_battery({"percentage": 90, "plugged": "PLUGGED_AC", "status": "CHARGING"}),
                         "Pil %90, şarjda")
        self.assertIn("dolu", phone.format_battery({"percentage": 100, "status": "FULL", "plugged": "PLUGGED_USB"}))

    def test_volume_percent(self):
        self.assertEqual(phone.volume_level("50%", 15), 8)
        self.assertEqual(phone.volume_level("yüzde 100", 15), 15)
        self.assertEqual(phone.volume_level("7", 15), 7)
        self.assertEqual(phone.volume_level("60", 15), 9)   # max'tan büyük düz sayı = yüzde
        self.assertEqual(phone.volume_level("%0", 25), 0)
        for bad in ("150%", "çok", ""):
            with self.assertRaises(ValueError):
                phone.volume_level(bad, 15)

    def test_volume_tool(self):
        info = [{"stream": "music", "volume": 3, "max_volume": 15}, {"stream": "alarm", "volume": 5, "max_volume": 7}]
        c, p = patched({"termux-volume": lambda a: done(json.dumps(info)) if len(a) == 1 else done()})
        with p:
            self.assertIn("8/15", phone.volume("%50"))
            self.assertEqual(c.argv[-1], ["termux-volume", "music", "8"])
            phone.volume("100", "alarm")
            self.assertEqual(c.argv[-1], ["termux-volume", "alarm", "7"])
            self.assertIn("3/15", phone.volume(""))
            self.assertIn("kanal", phone.volume("5", "uzay"))

    def test_flashlight_notify_clipboard_url(self):
        c, p = patched({"termux-clipboard-get": done("merhaba")})
        with p:
            phone.flashlight(False)
            phone.flashlight("aç")
            phone.notify("Başlık", "Metin")
            self.assertEqual(phone.get_clipboard(), "merhaba")
            phone.set_clipboard("kopya")
            phone.open_url("example.com")
            self.assertIn("http(s)", phone.open_url("javascript:alert(1)"))
        self.assertEqual(c.argv[:4], [["termux-torch", "off"], ["termux-torch", "on"],
                                      ["termux-notification", "--title", "Başlık", "--content", "Metin"],
                                      ["termux-clipboard-get"]])
        self.assertEqual(c.argv[4], ["termux-clipboard-set"])
        self.assertEqual(c.argv[5], ["termux-open-url", "https://example.com"])
        self.assertEqual(len(c.argv), 6)


class AppTests(unittest.TestCase):
    def test_aliases(self):
        self.assertEqual(phone.resolve_app("Spotify"), "com.spotify.music")
        self.assertEqual(phone.resolve_app("spotify'ı"), "com.spotify.music")
        self.assertEqual(phone.resolve_app("WhatsApp"), "com.whatsapp")
        self.assertEqual(phone.resolve_app("saat uygulaması"), "com.android.deskclock")
        self.assertEqual(phone.resolve_app("kamerayı"), ("intent", "android.media.action.STILL_IMAGE_CAMERA"))
        self.assertEqual(phone.resolve_app("ayarlar"), ("intent", "android.settings.SETTINGS"))
        self.assertEqual(phone.resolve_app("com.foo.bar"), "com.foo.bar")
        self.assertIsNone(phone.resolve_app("netflix"))

    def test_launch_argv_and_fallback(self):
        c, p = patched()
        with p:
            phone.open_app("youtube")
            phone.open_app("kamera")
        self.assertEqual(c.argv[0], ["am", "start", "-a", "android.intent.action.MAIN", "-c",
                                     "android.intent.category.LAUNCHER", "-p", "com.google.android.youtube"])
        self.assertEqual(c.argv[1], ["am", "start", "-a", "android.media.action.STILL_IMAGE_CAMERA"])
        c, p = patched({"am": done("Error: Activity not started, unable to resolve Intent")})
        with p:
            self.assertIn("açıldı", phone.open_app("instagram"))
        self.assertEqual(c.argv[1], ["monkey", "-p", "com.instagram.android", "-c", "android.intent.category.LAUNCHER", "1"])

    def test_package_search(self):
        c, p = patched({"pm": done("package:com.android.chrome\npackage:com.netflix.mediaclient\n")})
        with p:
            self.assertIn("açıldı", phone.open_app("Netflix"))
            self.assertIn("bulamadım", phone.open_app("yokboyle"))
        self.assertEqual(c.argv[1][-1], "com.netflix.mediaclient")


class RegistrationTests(unittest.TestCase):
    def test_fallback_shape(self):
        reg = phone.TOOLS_FALLBACK
        want = {"set_alarm", "set_timer", "notify", "battery", "flashlight", "volume", "open_url", "open_app",
                "get_clipboard", "set_clipboard"}
        self.assertEqual(set(reg), want)
        for name, t in reg.items():
            self.assertEqual(set(t), {"fn", "spec", "sections"})
            self.assertTrue(callable(t["fn"]))
            self.assertEqual(t["sections"], {"phone"})
            f = t["spec"]["function"]
            self.assertEqual(f["name"], name)
            self.assertLessEqual(len(f["description"].split()), 25, name)
            self.assertEqual(f["parameters"]["type"], "object")
            for r in f["parameters"]["required"]:
                self.assertIn(r, f["parameters"]["properties"])
        self.assertEqual(reg["set_alarm"]["spec"]["function"]["parameters"]["required"], ["time"])
        for banned in ("sms", "call", "contact", "location", "camera_photo"):
            self.assertFalse(any(banned in n for n in reg))


class FakeTTS:
    started = []

    def __init__(self, argv, **kw):
        self.argv, self.returncode, self.killed = argv, None, threading.Event()
        FakeTTS.started.append(self)

    def wait(self, timeout=None):
        self.killed.wait(0.3)
        if self.returncode is None:
            self.returncode = -9 if self.killed.is_set() else 0
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed.set()


class VoiceTests(unittest.TestCase):
    def test_speakable(self):
        s = phone.speakable("**Merhaba** Efendim!\n```py\nprint(1)\n```\n[link](https://a.b) bak: https://x.y/z # son")
        self.assertEqual(s, "Merhaba Efendim! Kodu ekrana yazdım. link bak: son")
        self.assertEqual(phone.speakable("<think>düşünce</think>Tamam"), "Tamam")

    def test_speak_nonblocking_and_stop(self):
        FakeTTS.started = []
        with mock.patch.object(phone.subprocess, "Popen", FakeTTS):
            t = time.monotonic()
            phone.speak("# Birinci cümle")
            phone.speak("İkinci")
            self.assertLess(time.monotonic() - t, 0.1)
            self.assertTrue(phone.speaking())
            time.sleep(0.05)
            phone.stop_speaking()
            phone.wait_speaking(5)
            self.assertFalse(phone.speaking())
        self.assertEqual(FakeTTS.started[0].argv, ["termux-tts-speak", "-l", "tr", "Birinci cümle"])
        self.assertEqual(len(FakeTTS.started), 1)  # ikincisi susturulunca atıldı
        phone.speak("")  # boş metin kuyruğa girmez
        self.assertFalse(phone.speaking())

    def test_listen(self):
        _, p = patched({"termux-speech-to-text": done("merha\nmerhaba Efendim\n")})
        with p:
            self.assertEqual(phone.listen(), "merhaba Efendim")
        c, p = patched({"termux-speech-to-text": subprocess.TimeoutExpired("x", 20)})
        with p:
            self.assertEqual(phone.listen(), "")
        _, p = patched({"termux-speech-to-text": FileNotFoundError()})
        with p:
            self.assertEqual(phone.listen(), "")


class DeployTests(unittest.TestCase):
    def _dry(self, *extra):
        buf = io.StringIO()
        with redirect_stdout(buf), mock.patch.object(deploy.subprocess, "run") as run:
            self.assertEqual(deploy.main(["--key", "yok_anahtar", "--dry-run", *extra]), 0)
            run.assert_not_called()
        return buf.getvalue()

    def test_dry_run_list(self):
        out = self._dry()
        for want in ("~/friday/phone.py", "~/friday/brain.sh", "~/friday/ui.py", "~/friday/ui/index.html",
                     "~/friday/spotify.py", "~/friday/gmail.py", "~/friday/reminders.py"):
            self.assertIn(want, out)
        self.assertNotIn("deploy.py ->", out)
        for tok in deploy.TOKENS:
            self.assertNotIn(tok, out)
        self.assertIn("192.168.1.184:8022", out)

    def test_tokens_only_with_flag(self):
        self.assertFalse(any(l.name in deploy.TOKENS for l, _ in deploy.plan()))
        self.assertEqual({l.name for l, _ in deploy.plan(tokens=True)} & set(deploy.TOKENS), set(deploy.TOKENS))
        out = self._dry("--tokens", "--facts", "--host", "10.0.0.5")
        for tok in deploy.TOKENS:
            self.assertIn(f"~/friday/{tok}", out)
        self.assertIn("pc_facts.db", out)
        self.assertIn("10.0.0.5", out)

    def test_key_required(self):
        with mock.patch.dict(deploy.os.environ, {}, clear=False) as env, redirect_stdout(io.StringIO()):
            env.pop("FRIDAY_PHONE_KEY", None)
            with self.assertRaises(SystemExit), mock.patch("sys.stderr", io.StringIO()):
                deploy.main(["--dry-run"])

    def test_export_facts_temp_db(self):
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d) / "memory.db", Path(d) / "pc_facts.db"
            db = sqlite3.connect(src)
            db.execute("CREATE TABLE facts (id INTEGER PRIMARY KEY, ts TEXT, text TEXT, source TEXT)")
            db.execute("CREATE INDEX facts_ts ON facts(ts)")
            db.execute("CREATE TABLE secrets (x TEXT)")
            db.execute("INSERT INTO secrets VALUES ('gizli')")
            db.executemany("INSERT INTO facts (ts, text, source) VALUES (?, ?, ?)",
                           [("2026-11-01", "Efendim kahveyi sade içer", "user"), ("2026-11-02", "Kedi: Duman", "user")])
            db.commit()
            db.close()
            before = src.read_bytes()
            self.assertEqual(deploy.export_facts(src, out), 2)
            self.assertEqual(src.read_bytes(), before)  # kaynak değişmedi
            o = sqlite3.connect(out)
            names = {r[0] for r in o.execute("SELECT name FROM sqlite_master")}
            self.assertEqual(names, {"facts", "facts_ts"})
            self.assertEqual(o.execute("SELECT text FROM facts ORDER BY id").fetchall(),
                             [("Efendim kahveyi sade içer",), ("Kedi: Duman",)])
            o.close()


def _bash():
    # Önce Git Bash: Windows'taki System32\bash.exe (WSL) Windows yolunu anlamaz
    for b in ("C:/Program Files/Git/usr/bin/bash.exe", "C:/Program Files/Git/bin/bash.exe", "/usr/bin/bash", shutil.which("bash")):
        if b and Path(b).exists():
            return b
    return None


class BrainTests(unittest.TestCase):
    def test_lf_line_endings(self):
        self.assertNotIn(b"\r", (MOBILE / "brain.sh").read_bytes())

    @unittest.skipUnless(_bash(), "bash yok")
    def test_bash_syntax(self):
        r = subprocess.run([_bash(), "-n", str(MOBILE / "brain.sh")], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
