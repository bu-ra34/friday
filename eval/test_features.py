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



class TestBargeIn(unittest.TestCase):
    def setUp(self):
        try:
            import voice
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"voice yüklenemedi: {e}")
        self.voice = voice

    def run_detector(self, frames):
        det = self.voice.BargeDetector(factor=3.0, min_rms=900, hold=0.35)
        return [det.feed(mic, play, 0.05) for mic, play in frames]

    def test_echo_of_own_voice_does_not_interrupt(self):
        # öğrenme: hoparlör 4000 çalarken mikrofon 1600 duyuyor (yankı katsayısı 0.4); sonra yüksek cümleler
        frames = [(1600, 4000)] * 10 + [(3600, 9000)] * 40 + [(150, 0)] * 10 + [(3000, 7500)] * 20
        self.assertFalse(any(self.run_detector(frames)))

    def test_user_speaking_over_interrupts(self):
        frames = [(1600, 4000)] * 10 + [(1600, 4000)] * 5 + [(6000, 4000)] * 8
        got = self.run_detector(frames)
        self.assertTrue(got[-1])
        self.assertFalse(any(got[:16]))  # ilk 0,5 sn ve kısa bir patlama tetiklemez

    def test_speech_during_pause_between_sentences(self):
        frames = [(120, 0)] * 10 + [(2500, 0)] * 8  # FRIDAY sustuğu anda kullanıcı konuşuyor
        self.assertTrue(self.run_detector(frames)[-1])

    def test_playing_rms_follows_playback(self):
        a = np.full(16000, 3000, np.int16)
        with mock.patch.dict(self.voice._PLAYING, {"audio": a, "rate": 16000, "t0": time.monotonic()}):
            self.assertGreater(self.voice.playing_rms(), 2000)
        with mock.patch.dict(self.voice._PLAYING, {"audio": a, "rate": 16000, "t0": time.monotonic() - 5}):
            self.assertEqual(self.voice.playing_rms(), 0.0)
        with mock.patch.dict(self.voice._PLAYING, {"audio": None, "rate": 0, "t0": 0.0}):
            self.assertEqual(self.voice.playing_rms(), 0.0)

    def test_preroll_prepended_once_and_expires(self):
        heard = []

        class Seg:
            text = "toplantıyı iptal et"
        whisper = types.SimpleNamespace(transcribe=lambda audio, **k: (heard.append(len(audio)), ([Seg()], None))[1])
        pre = np.ones(24000, np.int16)
        with mock.patch.object(self.voice, "record", lambda **k: np.ones(8000, np.int16)), \
                mock.patch.object(self.voice, "_load_whisper", lambda: whisper):
            self.voice._BARGE_AUDIO.update(t=time.monotonic(), audio=pre)
            self.assertEqual(self.voice.listen(), "toplantıyı iptal et")
            self.assertEqual(heard[-1], 32000)  # 1,5 sn ön ses + kayıt
            self.voice.listen()
            self.assertEqual(heard[-1], 8000)  # bir kez kullanılır
            self.voice._BARGE_AUDIO.update(t=time.monotonic() - 10, audio=pre)
            self.voice.listen()
            self.assertEqual(heard[-1], 8000)  # bayat ön ses atılır
        with mock.patch.object(self.voice, "record", lambda **k: None), \
                mock.patch.object(self.voice, "_load_whisper", lambda: whisper):
            self.voice._BARGE_AUDIO.update(t=time.monotonic(), audio=pre)
            # kullanıcı konuşmadıysa ön ses tek başına mesaj sayılmaz (çoğu zaman FRIDAY'in kendi yankısıdır)
            self.assertEqual(self.voice.listen(), "")

    def test_two_empty_barges_turn_it_off(self):
        with mock.patch.object(self.voice, "BARGE_IN", True), mock.patch.object(self.voice, "_FALSE_BARGES", [0]), \
                mock.patch("builtins.print"):
            self.assertTrue(self.voice.barge_result(False))
            self.assertTrue(self.voice.barge_result(True))  # arada gerçek konuşma sayacı sıfırlar
            self.voice.barge_result(False)
            self.assertFalse(self.voice.barge_result(False))
            self.assertFalse(self.voice.BARGE_IN)


class TestPersona(unittest.TestCase):
    def setUp(self):
        import persona
        self.p = persona
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_persona_"))
        patcher = mock.patch.object(persona, "FILE", self.tmp / "kisilik.md")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_default_custom_and_off(self):
        with mock.patch.dict(os.environ, {"FRIDAY_KISILIK": "1", "FRIDAY_ESPRI": "1"}):
            b = self.p.block()
            self.assertIn("PERSONALITY", b)
            self.assertIn("dry remark", b)
            self.assertEqual(b, self.p.block())  # sabit: istem önbelleği bozulmaz
        with mock.patch.dict(os.environ, {"FRIDAY_ESPRI": "0"}):
            self.assertIn("Do not joke", self.p.block())
        (self.tmp / "kisilik.md").write_text("Daha resmi konuş.", encoding="utf-8")
        self.assertIn("Daha resmi konuş.", self.p.block())
        with mock.patch.dict(os.environ, {"FRIDAY_KISILIK": "0"}):
            self.assertEqual(self.p.block(), "")

    def test_in_system_prompt(self):
        self.assertIn("PERSONALITY", f.build_system())
        (self.tmp / "kisilik.md").write_text("Kısa konuş {süslü} parantez de olur.", encoding="utf-8")
        self.assertIn("{süslü}", f.build_system())  # kullanıcının { } yazması istemi bozmaz


class TestHerald(unittest.TestCase):
    def setUp(self):
        import herald
        self.h = herald
        self.sent, self.events, self.sys = [], [], {}
        self.busy, self.mode = [False], [None]
        for p in (mock.patch.object(herald, "ON", True), mock.patch.object(herald, "DELIVER",
                                                                           lambda t, v: self.sent.append((t, v))),
                  mock.patch.object(herald, "EVENTS", lambda a, b: list(self.events)),
                  mock.patch.object(herald, "SYSTEM", lambda: dict(self.sys)),
                  mock.patch.object(herald, "BUSY", lambda: self.busy[0]),
                  mock.patch.object(herald, "MODE", lambda: self.mode[0]),
                  mock.patch.dict(herald._seen, clear=True), mock.patch.dict(herald._state, {"last": 0.0}),
                  mock.patch.dict(os.environ, {"FRIDAY_SESSIZ": "23:00-08:00"})):
            p.start()
            self.addCleanup(p.stop)
        self.now = __import__("datetime").datetime(2026, 12, 23, 14, 0)

    def test_meeting_heads_up_once(self):
        start = self.now + __import__("datetime").timedelta(minutes=10)
        self.events = [{"id": "e1", "start": start, "title": "Tasarım toplantısı", "location": "Zoom"}]
        self.assertEqual(self.h.check(self.now, mono=1000), ["10 dakika sonra: Tasarım toplantısı (Zoom)."])
        self.assertEqual(self.sent, [("10 dakika sonra: Tasarım toplantısı (Zoom).", True)])
        self.assertEqual(self.h.check(self.now, mono=1060), [])  # aynı toplantı bir kez

    def test_system_alerts_cooldown_gap_and_modes(self):
        self.sys = {"ram": 95, "top": "chrome.exe", "disk_free_gb": 3.2, "battery": 12, "plugged": False}
        first = self.h.check(self.now, mono=1000)
        self.assertEqual(len(first), 1)  # uyarılar arası en az 5 dk: biri şimdi
        self.assertIn("chrome.exe", first[0])
        self.assertEqual(len(self.h.check(self.now, mono=1000 + 6 * 60)), 1)
        self.assertEqual(len(self.h.check(self.now, mono=1000 + 12 * 60)), 1)
        self.assertEqual(self.h.check(self.now, mono=1000 + 20 * 60), [])  # saatlik bekleme
        self.mode[0] = "odak"
        self.assertEqual(self.h.check(self.now, mono=1000 + 70 * 60), [])  # odak modunda yalnız takvim

    def test_quiet_hours_and_busy(self):
        night = self.now.replace(hour=23, minute=30)
        self.events = [{"id": "e2", "start": night + __import__("datetime").timedelta(minutes=5), "title": "Uçuş"}]
        self.busy[0] = True
        self.assertEqual(self.h.check(night, mono=10), [])  # tur sürüyor: sonra
        self.busy[0] = False
        self.h.check(night, mono=70)
        self.assertEqual(self.sent, [("5 dakika sonra: Uçuş.", False)])  # gece: sesli değil, ekrana
        self.assertTrue(self.h.quiet(night.replace(hour=3)))
        self.assertFalse(self.h.quiet(self.now))

    def test_source_errors_are_silent(self):
        with mock.patch.object(self.h, "EVENTS", side_effect=OSError("ağ yok")), \
                mock.patch.object(self.h, "SYSTEM", side_effect=RuntimeError("psutil yok")):
            self.assertEqual(self.h.check(self.now, mono=5), [])

    def test_calendar_fetch_cached(self):
        calls = []
        dt = __import__("datetime")
        local = dt.datetime(2026, 12, 23, 14, 8).astimezone().isoformat()  # makinenin saat dilimiyle
        item = {"id": "x", "summary": "Görüşme", "start": {"dateTime": local}}
        allday = {"id": "y", "summary": "Tatil", "start": {"date": "2026-12-23"}}

        def api(method, url, **k):
            calls.append(k)
            return {"items": [item, allday]}
        tok = Path(tempfile.mkdtemp(prefix="friday_tok_")) / "token.json"
        tok.write_text("{}", encoding="utf-8")
        with mock.patch.object(f.gmail, "TOKEN_FILE", tok), mock.patch.object(f.gmail, "_api", api), \
                mock.patch.dict(f._HERALD_CACHE, {"ts": 0.0, "until": None, "items": []}):
            start = __import__("datetime").datetime(2026, 12, 23, 14, 0)
            got = f._herald_events(start, start + __import__("datetime").timedelta(minutes=10))
            self.assertEqual([e["title"] for e in got], ["Görüşme"])  # tüm gün etkinliği uyarılmaz
            f._herald_events(start, start + __import__("datetime").timedelta(minutes=10))
            self.assertEqual(len(calls), 1)  # 5 dk önbellek


if __name__ == "__main__":
    unittest.main()
