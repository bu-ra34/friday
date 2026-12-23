"""Jarvis/Ultron projelerinden esinlenen özellikler: çalışma modları (modes.py), klasör düzenleme (organize.py),
bas-konuş dikte (dictate.py) ve anında sistem durumu (quick.py). Model, ağ, mikrofon ve Windows gerekmez."""
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
f = modes = organize = dictate = quick = None


def setUpModule():
    global f, modes, organize, dictate, quick
    if "friday" not in sys.modules:
        os.environ["FRIDAY_DB"] = os.path.join(tempfile.mkdtemp(prefix="friday_feat_test_"), "test.db")
        os.environ["FRIDAY_BACKEND"] = "ollama"
    import dictate
    import friday as f
    import modes
    import organize
    import quick


class TestModes(unittest.TestCase):
    def setUp(self):
        self.log, self.volume = [], [55]

        def set_volume(level):
            self.log.append(("ses", level))
            self.volume[0] = int(level)
            return f"Ses seviyesi şimdi %{level}"
        acts = {"open_app": lambda n: (self.log.append(("app", n)), f"{n} açıldı")[1],
                "open_url": lambda u: (self.log.append(("url", u)), u)[1],
                "get_volume": lambda: self.volume[0], "set_volume": set_volume,
                "play_music": lambda q: (self.log.append(("müzik", q)), "çalıyor")[1],
                "pause_music": lambda: (self.log.append(("dur",)), "durdu")[1],
                "remind": lambda m, t: (self.log.append(("hatırlat", m)), "kuruldu")[1]}
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_modes_"))
        for p in (mock.patch.dict(modes.ACTIONS, acts, clear=True),
                  mock.patch.dict(modes.STATE, {"active": None, "prev_volume": None}),
                  mock.patch.object(modes, "MODES_FILE", self.tmp / "modes.json")):
            p.start()
            self.addCleanup(p.stop)

    def test_parse_short_commands_only(self):
        self.assertEqual(modes.parse("kodlama modu"), ("aç", "kodlama", None))
        self.assertEqual(modes.parse("odak modu 25 dakika"), ("aç", "odak", 25))
        self.assertEqual(modes.parse("oyun moduna geç"), ("aç", "oyun", None))
        self.assertEqual(modes.parse("toplantı modunu aç"), ("aç", "toplantı", None))
        self.assertEqual(modes.parse("modu kapat"), ("kapat", None, None))
        for text in ("mod nedir", "uçak modu nasıl açılır telefonda söyler misin", "karanlık mod", ""):
            self.assertIsNone(modes.parse(text), text)

    def test_coding_mode_then_stop_restores_volume(self):
        out = modes.work_mode("kodlama")
        self.assertIn("Kodlama modu açık", out)
        self.assertEqual(self.log[:3], [("app", "Visual Studio Code"), ("app", "Terminal"), ("ses", "30")])
        self.assertIn(("müzik", "lofi beats"), self.log)
        self.assertEqual(modes.STATE["active"], "kodlama")
        modes.work_mode("toplantı")  # ikinci mod: dönülecek ses ilk modun öncesi kalır
        self.assertIn(("dur",), self.log)
        self.assertEqual(modes.stop_mode(), "Toplantı modu kapandı: ses %55 seviyesine döndü.")
        self.assertEqual(self.volume[0], 55)
        self.assertEqual(modes.stop_mode(), "Açık bir mod yok.")

    def test_focus_timer_and_failures_reported(self):
        modes.ACTIONS["play_music"] = lambda q: 1 / 0
        out = modes.work_mode("odak", "50")
        self.assertIn(("hatırlat", "50"), self.log)
        self.assertIn("Yapılamayan: müzik: deep focus", out)
        self.assertIn("50 dk sonra hatırlatma", out)

    def test_custom_mode_from_json_and_unknown(self):
        (self.tmp / "modes.json").write_text(json.dumps({"yayın": {"label": "Yayın", "triggers": ["yayın", "stream"],
                                                                   "apps": ["OBS Studio"], "volume": 50}}),
                                             encoding="utf-8")
        self.assertEqual(modes.parse("stream modu"), ("aç", "yayın", None))
        self.assertIn("OBS Studio", modes.work_mode("yayın"))
        self.assertIn("Bilinmeyen mod", modes.work_mode("uzay"))
        (self.tmp / "modes.json").write_text("{bozuk", encoding="utf-8")
        self.assertIn("kodlama", modes.load())  # bozuk dosya varsayılanları bozmaz

    def test_quick_command_runs_mode_without_model(self):
        with mock.patch.object(f, "media_shortcut", lambda u: None), mock.patch.object(f.bridge, "call_intent",
                                                                                       lambda u: None):
            self.assertTrue(f.quick_command("oyun modu").startswith("Efendim, oyun modu açık"))
        self.assertIn(("app", "Steam"), self.log)

    def test_registered_and_routed(self):
        self.assertIn("work_mode", f.TOOLS)
        self.assertIn("work_mode", f.toolroute.SECTIONS.get("modes", []))


class TestOrganize(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="friday_home_")).resolve()
        self.dl = self.home / "Downloads"
        self.dl.mkdir()
        old = time.time() - 3600
        for name in ("tatil.jpg", "fatura.pdf", "kurulum.exe", "şarkı.mp3", "arşiv.zip", "garip.xyz", "not.txt"):
            (self.dl / name).write_bytes(b"x")
            os.utime(self.dl / name, (old, old))
        (self.dl / "yeni.pdf").write_bytes(b"x")  # az önce indi: dokunulmaz
        (self.dl / "film.mp4.crdownload").write_bytes(b"x")
        os.utime(self.dl / "film.mp4.crdownload", (old, old))
        (self.dl / "Belgeler").mkdir()
        (self.dl / "Belgeler" / "not.txt").write_bytes(b"eski")  # ad çakışması
        (self.dl / "altklasör").mkdir()
        self.asked = []
        for p in (mock.patch.object(organize, "HOME", self.home),
                  mock.patch.object(organize, "CONFIRM", lambda k, t: (self.asked.append(t), True)[1])):
            p.start()
            self.addCleanup(p.stop)

    def test_preview_moves_nothing(self):
        out = organize.organize_folder("indirilenler")
        self.assertIn("7 dosya", out)
        self.assertIn("apply='evet'", out)
        self.assertTrue((self.dl / "tatil.jpg").exists())
        self.assertEqual(self.asked, [])

    def test_apply_confirm_collision_and_undo(self):
        out = organize.organize_folder("İndirilenler'i", "evet")
        self.assertIn("7 dosya taşındı", out)
        self.assertEqual(len(self.asked), 1)
        self.assertTrue((self.dl / "Resimler" / "tatil.jpg").exists())
        self.assertTrue((self.dl / "Belgeler" / "fatura.pdf").exists())
        self.assertTrue((self.dl / "Belgeler" / "not (2).txt").exists())  # üzerine yazılmadı
        self.assertEqual((self.dl / "Belgeler" / "not.txt").read_bytes(), b"eski")
        self.assertTrue((self.dl / "Diğer" / "garip.xyz").exists())
        self.assertTrue((self.dl / "yeni.pdf").exists())
        self.assertTrue((self.dl / "film.mp4.crdownload").exists())
        back = organize.undo_organize("indirilenler")
        self.assertIn("7 dosya eski yerine döndü", back)
        self.assertTrue((self.dl / "tatil.jpg").exists() and (self.dl / "not.txt").exists())
        self.assertFalse((self.dl / "Resimler").exists())  # boş kalan kategori klasörü silindi
        self.assertTrue((self.dl / "Belgeler" / "not.txt").exists())  # kullanıcının kendi dosyası yerinde
        self.assertIn("bulunamadı", organize.undo_organize("indirilenler"))

    def test_denied_and_outside_home(self):
        with mock.patch.object(organize, "CONFIRM", lambda k, t: False):
            self.assertTrue(organize.organize_folder("indirilenler", "evet").startswith("Kullanıcı reddetti"))
        self.assertTrue((self.dl / "tatil.jpg").exists())
        self.assertIn("ev klasörünüzün", organize.organize_folder(str(self.home)))
        self.assertIn("ev klasörünüzün", organize.organize_folder(tempfile.gettempdir()))
        self.assertIn("ev klasörünüzün", organize.organize_folder(str(self.dl / ".." / "..")))
        self.assertIn("bulunamadı", organize.organize_folder("belgeler"))

    def test_tampered_undo_log_cannot_move_outside(self):
        outside = Path(tempfile.mkdtemp(prefix="friday_out_")) / "kurban.txt"
        outside.write_bytes(b"x")
        (self.dl / organize.UNDO_FILE).write_text(json.dumps([{"moves": [
            {"from": str(self.dl / "a.txt"), "to": str(outside)}]}]), encoding="utf-8")
        out = organize.undo_organize("indirilenler")
        self.assertTrue(outside.exists())
        self.assertIn("Dönmeyen 1", out)

    def test_owner_only_and_gated(self):
        self.assertIn("organize_folder", f.OWNER_ONLY)
        import guard
        self.assertIsNotNone(guard.sink("organize_folder", {"folder": "x"}))


class TestDictate(unittest.TestCase):
    def setUp(self):
        self.pressed = {0x11, 0x12, 0x20}
        self.pasted, self.events = [], []
        self.reads = 0

        def read_block():
            self.reads += 1
            if self.reads >= 12:  # ~0.6 sn sonra kullanıcı bırakır
                self.pressed.clear()
            time.sleep(0.05)
            return np.ones(800, np.int16)
        self.read_block = read_block
        for p in (mock.patch.object(dictate, "KEY_DOWN", lambda vk: vk in self.pressed),
                  mock.patch.object(dictate, "TRANSCRIBE", lambda a: f"  Merhaba dünya   Altyazı M.K. ({len(a)})"),
                  mock.patch.object(dictate, "PASTE", self.pasted.append),
                  mock.patch.object(dictate, "EMIT", self.events.append)):
            p.start()
            self.addCleanup(p.stop)

    def test_hold_speak_release_pastes(self):
        got = dictate.once(dictate.hotkey(), self.read_block)
        self.assertEqual(got, "Merhaba dünya (9600)")
        self.assertEqual(self.pasted, ["Merhaba dünya (9600)"])
        self.assertEqual([e.get("state") for e in self.events], ["listening", "transcribing", "idle"])

    def test_short_tap_ignored(self):
        self.pressed.clear()
        self.assertIsNone(dictate.once(dictate.hotkey(), self.read_block))
        self.assertEqual(self.pasted, [])

    def test_transcribe_error_is_notice(self):
        with mock.patch.object(dictate, "TRANSCRIBE", side_effect=RuntimeError("model yok")):
            self.assertIsNone(dictate.once(dictate.hotkey(), self.read_block))
        self.assertTrue(any(e["type"] == "notice" for e in self.events))
        self.assertEqual(self.pasted, [])

    def test_hotkey_config(self):
        with mock.patch.dict(os.environ, {"FRIDAY_DIKTE_TUS": "ctrl+shift+space"}):
            self.assertEqual(dictate.hotkey(), [0x11, 0x10, 0x20])
        with mock.patch.dict(os.environ, {"FRIDAY_DIKTE_TUS": "ctrl+bilinmeyen"}):
            self.assertEqual(dictate.hotkey(), [0x11, 0x12, 0x20])
        with mock.patch.dict(os.environ, {"FRIDAY_DIKTE_TUS": "f9"}):
            self.assertEqual(dictate.hotkey(), [0x78])

    def test_start_only_on_windows_with_engines(self):
        if os.name != "nt":
            self.assertFalse(dictate.start())
        with mock.patch.object(dictate, "ON", False):
            self.assertFalse(dictate.start())


class TestSystemStatus(unittest.TestCase):
    def test_system_answer_without_model(self):
        fake = types.SimpleNamespace(
            cpu_percent=lambda interval=None: 37.0,
            virtual_memory=lambda: types.SimpleNamespace(percent=86.0, available=2.5 * 2**30),
            disk_usage=lambda p: types.SimpleNamespace(percent=71.0, free=120 * 2**30),
            process_iter=lambda attrs: [types.SimpleNamespace(info={"name": "chrome.exe",
                                                                    "memory_info": types.SimpleNamespace(rss=9)}),
                                        types.SimpleNamespace(info={"name": "llama-server.exe",
                                                                    "memory_info": types.SimpleNamespace(rss=99)})])
        with mock.patch.dict(sys.modules, {"psutil": fake}), mock.patch.object(quick, "ON", True):
            out = quick.answer("bilgisayar nasıl")
            self.assertEqual(out, "Efendim, işlemci %37, bellek %86 dolu (2,5 GB boş), disk %71 dolu (120 GB boş). "
                                  "Belleği en çok llama-server.exe kullanıyor.")
            self.assertIsNotNone(quick.answer("RAM ne durumda"))
            self.assertIsNone(quick.answer("bilgisayar almak istiyorum hangisi iyi"))


if __name__ == "__main__":
    unittest.main()
