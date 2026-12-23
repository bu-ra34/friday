"""1.1 öncesi bağımsız incelemenin (Opus 5.6) bulduğu hatalar: her biri burada yakalanır, geri gelmesin."""
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("FRIDAY_DB", str(Path(tempfile.mkdtemp(prefix="friday_rv_")) / "t.db"))
import friday as f  # noqa: E402
import herald  # noqa: E402
import modes  # noqa: E402
import organize  # noqa: E402
import quick  # noqa: E402


class OrgBase(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="friday_home_")).resolve()
        self.dl = self.home / "Downloads"
        self.dl.mkdir()
        old = time.time() - 3600
        for name in ("a.jpg", "b.pdf", "c.zip"):
            (self.dl / name).write_bytes(b"x")
            os.utime(self.dl / name, (old, old))
        self.asked = []
        for p in (mock.patch.object(organize, "HOME", self.home),
                  mock.patch.object(organize, "CONFIRM", lambda k, t: (self.asked.append(t), True)[1])):
            p.start()
            self.addCleanup(p.stop)


class TestOrganizeResolve(OrgBase):
    def test_alias_prefix_does_not_pick_wrong_folder(self):
        # eskiden "indirilenler_yedek" startswith ile Downloads'ı seçiyordu
        (self.home / "indirilenler_yedek").mkdir()
        p, err = organize._resolve("indirilenler_yedek")
        self.assertIsNone(err)
        self.assertEqual(p, self.home / "indirilenler_yedek")
        self.assertIn("bulunamadı", organize.organize_folder("downloads_yedek"))

    def test_alias_with_subpath_and_suffix(self):
        (self.dl / "Faturalar").mkdir()
        self.assertEqual(organize._resolve("indirilenler/Faturalar")[0], self.dl / "Faturalar")
        self.assertEqual(organize._resolve("İndirilenler klasörünü")[0], self.dl)

    def test_confirm_text_shows_full_path(self):
        organize.organize_folder("indirilenler", "evet")
        self.assertIn(str(self.dl), self.asked[0])

    def test_refuses_project_folders(self):
        proj = self.home / "kod" / "uygulama"
        proj.mkdir(parents=True)
        (proj / ".git").mkdir()
        (proj / "x.py").write_text("x")
        self.assertIn("proje", organize.organize_folder(str(proj)).lower())
        self.assertIn("proje", organize.organize_folder(str(proj), "evet").lower())
        self.assertEqual(self.asked, [])

    def test_onedrive_documents_found(self):
        od = self.home / "OneDrive" / "Belgeler"
        od.mkdir(parents=True)
        self.assertEqual(organize._resolve("belgeler")[0], od)


class TestOrganizeJournal(OrgBase):
    def test_log_written_before_moves_so_crash_is_undoable(self):
        real = os.rename
        calls = []

        def crash_on_second(src, dst):
            calls.append(src)
            if len(calls) == 2:
                raise KeyboardInterrupt  # güç kesildi / süreç öldü
            real(src, dst)
        with mock.patch.object(organize.os, "rename", crash_on_second):
            with self.assertRaises(KeyboardInterrupt):
                organize.organize_folder("indirilenler", "evet")
        log = json.loads((self.dl / organize.UNDO_FILE).read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(log[-1]["moves"]), 1)  # taşınan dosya kayıtta
        out = organize.undo_organize("indirilenler")
        self.assertIn("eski yerine döndü", out)
        for name in ("a.jpg", "b.pdf", "c.zip"):
            self.assertTrue((self.dl / name).exists(), name)

    def test_unwritable_log_aborts_before_any_move(self):
        with mock.patch.object(organize, "_write_log", side_effect=PermissionError("salt okunur")):
            out = organize.organize_folder("indirilenler", "evet")
        self.assertIn("düzenlenmedi", out)
        self.assertTrue((self.dl / "a.jpg").exists() and not (self.dl / "Resimler").exists())

    def test_locked_file_stays_and_no_copy_left(self):
        real = os.rename

        def locked(src, dst):
            if Path(src).name == "b.pdf":
                raise PermissionError("açık dosya")
            real(src, dst)
        with mock.patch.object(organize.os, "rename", locked):
            out = organize.organize_folder("indirilenler", "evet")
        self.assertIn("Taşınamayan 1", out)
        self.assertTrue((self.dl / "b.pdf").exists())
        self.assertFalse((self.dl / "Belgeler" / "b.pdf").exists())  # kopya bırakılmadı
        log = json.loads((self.dl / organize.UNDO_FILE).read_text(encoding="utf-8"))
        self.assertEqual([m for m in log[-1]["moves"] if m["from"].endswith("b.pdf")], [])  # kayıtta kalmadı

    def test_partial_undo_keeps_failed_entries(self):
        organize.organize_folder("indirilenler", "evet")
        (self.dl / "a.jpg").write_bytes(b"yeni")  # kullanıcı aynı adla yeni dosya koydu: geri dönemez
        out = organize.undo_organize("indirilenler")
        self.assertIn("Dönmeyen 1", out)
        self.assertIn("tekrar denenebilir", out)
        log = json.loads((self.dl / organize.UNDO_FILE).read_text(encoding="utf-8"))
        self.assertEqual([Path(m["from"]).name for m in log[-1]["moves"]], ["a.jpg"])
        (self.dl / "a.jpg").unlink()
        self.assertIn("1 dosya eski yerine döndü", organize.undo_organize("indirilenler"))
        self.assertFalse((self.dl / organize.UNDO_FILE).exists())

    def test_undo_asks_and_dotdot_paths_rejected(self):
        organize.organize_folder("indirilenler", "evet")
        with mock.patch.object(organize, "CONFIRM", lambda k, t: False):
            self.assertIn("reddetti", organize.undo_organize("indirilenler"))
        self.assertTrue((self.dl / "Resimler" / "a.jpg").exists())
        outside = self.home / "kurban.txt"
        outside.write_text("x")
        (self.dl / organize.UNDO_FILE).write_text(json.dumps([{"moves": [
            {"from": str(self.dl / "z.txt"), "to": str(self.dl / ".." / "kurban.txt")}]}]), encoding="utf-8")
        organize.undo_organize("indirilenler")
        self.assertTrue(outside.exists())
        self.assertFalse((self.dl / "z.txt").exists())


class TestConfirmGates(unittest.TestCase):
    def test_background_job_does_not_auto_approve_when_auto_run_off(self):
        with mock.patch.object(f, "AUTO_RUN", False), mock.patch.object(f.BG, "quiet", True, create=True):
            self.assertFalse(f.confirm("powershell", "Get-Date"))
        with mock.patch.object(f, "AUTO_RUN", True), mock.patch.object(f.BG, "quiet", True, create=True):
            self.assertTrue(f.confirm("powershell", "Get-Date"))
            self.assertFalse(f.confirm("powershell", "Remove-Item C:\\x -Recurse"))

    def test_organize_uses_always_confirm(self):
        seen = []
        with mock.patch.object(f, "confirm_always", lambda *a: (seen.append(a), False)[1]), \
                mock.patch.object(f, "AUTO_RUN", True):
            self.assertFalse(organize.CONFIRM("klasör düzenleme", "x"))
        self.assertEqual(len(seen), 1)

    def test_confirm_always_is_serialized(self):
        inside, peak = [0], [0]

        def slow(*a):
            inside[0] += 1
            peak[0] = max(peak[0], inside[0])
            time.sleep(0.05)
            inside[0] -= 1
            return False
        with mock.patch.object(f, "_confirm_always", slow):
            ts = [threading.Thread(target=f.confirm_always, args=("k", "t")) for _ in range(3)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual(peak[0], 1)


class TestBargeFixes(unittest.TestCase):
    def setUp(self):
        try:
            import voice
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"voice yüklenemedi: {e}")
        self.v = voice

    def test_default_off(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FRIDAY_BARGE_IN", None)
            self.assertFalse(self.v._env_flag("FRIDAY_BARGE_IN", False))

    def test_no_learning_or_decision_before_playback_starts(self):
        # sentez gecikti: ilk 1 sn hoparlör sessiz, mikrofon ortam sesi; sonra FRIDAY'in kendi yüksek sesi
        det = self.v.BargeDetector(factor=3.0, min_rms=900, hold=0.35)
        frames = [(150, 0)] * 20 + [(3000, 7500)] * 40
        self.assertFalse(any(det.feed(m, p, 0.05) for m, p in frames))
        self.assertAlmostEqual(det.learned, 0.4, places=2)

    def test_own_words_stripped_from_preroll_transcript(self):
        with mock.patch.object(self.v, "_SPOKEN", ["Efendim, yarın saat onda toplantınız var."]):
            self.assertEqual(self.v.strip_own_words("yarın saat onda toplantınız iptal et"), "iptal et")
            self.assertEqual(self.v.strip_own_words("toplantıyı iptal et"), "toplantıyı iptal et")
            self.assertEqual(self.v.strip_own_words("yarın sabah"), "yarın sabah")  # 3 kelimeden az: dokunma

    def test_preroll_taken_before_recording(self):
        order = []
        with mock.patch.object(self.v, "take_preroll", lambda: (order.append("pre"), None)[1]), \
                mock.patch.object(self.v, "record", lambda **k: (order.append("rec"), None)[1]):
            self.v.listen()
        self.assertEqual(order, ["pre", "rec"])

    def test_confirm_listen_ignores_preroll(self):
        class Seg:
            text = "evet"
        whisper = types.SimpleNamespace(transcribe=lambda audio, **k: ([Seg()], None))
        heard = []
        whisper.transcribe = lambda audio, **k: (heard.append(len(audio)), ([Seg()], None))[1]
        with mock.patch.object(self.v, "record", lambda **k: np.ones(8000, np.int16)), \
                mock.patch.object(self.v, "_load_whisper", lambda: whisper), \
                mock.patch.object(self.v, "_verify", lambda a: (None, None)):
            self.v._BARGE_AUDIO.update(t=time.monotonic(), audio=np.ones(24000, np.int16))
            self.v.listen(preroll=False)
        self.assertEqual(heard[-1], 8000)
        self.assertIsNone(self.v.take_preroll())  # atıldı, sonraki dinlemeye kalmadı

    def test_new_reply_clears_stale_barge_flag(self):
        sp = self.v.Speaker.__new__(self.v.Speaker)
        sp.barged = True
        sp._used, sp._cut = 5, True
        sp.new_reply()
        self.assertFalse(sp.barged)


class TestQuickFixes(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(quick, "ON", True)
        p.start()
        self.addCleanup(p.stop)

    def test_lowercase_city_is_used(self):
        got = []
        with mock.patch.object(quick.hud, "cached", lambda key, ttl, fn, wait=0: (got.append(key), None)[1]):
            quick.answer("ankara hava nasıl")
            quick.answer("izmirde hava nasıl")
        self.assertEqual(got, ["weather:ankara", "weather:izmir"])

    def test_unknown_place_goes_to_model(self):
        self.assertIsNone(quick.answer("Narnia'da hava nasıl"))

    def test_action_sentences_go_to_model(self):
        with mock.patch.object(quick.hud, "cached", lambda *a, **k: {"USD": 35.0}):
            for t in ("excel dosyasına dolar kuru yaz", "dolar kuru alarmı kur", "namaz vakti hatırlatıcı kur",
                      "hava durumu sitesini aç", "disk nasıl temizlenir", "RAM kaç GB takmalıyım"):
                self.assertIsNone(quick.answer(t), t)

    def test_stale_cache_not_reported_as_now(self):
        old = {"ts": time.monotonic() - 5 * 3600, "data": {"USD": 1.0}}
        with mock.patch.dict(quick.hud._cache, {"fx:USD": old}), \
                mock.patch.object(quick.hud, "cached", lambda *a, **k: {"USD": 1.0}):
            self.assertIsNone(quick._fx("dolar kaç"))

    def test_warm_keys_match_question_keys(self):
        keys = []
        with mock.patch.object(quick.hud, "cached", lambda key, *a, **k: keys.append(key)), \
                mock.patch.object(quick, "_times", lambda *a, **k: None):
            quick.warm()
        self.assertIn("fx:USD", keys)
        self.assertIn("fx:EUR", keys)


class TestModesFixes(unittest.TestCase):
    def test_non_commands_do_not_open_modes(self):
        for t in ("oyun modu nedir", "oyun modu kapansın", "odak modu istemiyorum", "toplantı modu iptal",
                  "karanlık mod nasıl açılır"):
            self.assertIsNone(modes.parse(t), t)
        self.assertEqual(modes.parse("odak modu 25 dakika"), ("aç", "odak", 25))

    def test_modes_json_with_bom(self):
        tmp = Path(tempfile.mkdtemp(prefix="friday_modes_")) / "modes.json"
        tmp.write_bytes("\ufeff".encode("utf-8") + json.dumps({"okuma": {"volume": 20}}).encode("utf-8"))
        with mock.patch.object(modes, "MODES_FILE", tmp):
            self.assertIn("okuma", modes.load())


class TestSmallFixes(unittest.TestCase):
    def test_herald_bad_lead_env_does_not_crash(self):
        with mock.patch.dict(os.environ, {"X_DK": "10dk"}):
            self.assertEqual(herald._int_env("X_DK", 10), 10)
        with mock.patch.dict(os.environ, {"X_DK": "500"}):
            self.assertEqual(herald._int_env("X_DK", 10), 120)

    def test_no_ram_alert_for_own_brain(self):
        with mock.patch.object(herald, "SYSTEM", lambda: {"ram": 95, "top": "llama-server.exe", "own_brain": True}):
            self.assertFalse([a for a in herald._system() if a[0] == "sys:ram"])
        with mock.patch.object(herald, "SYSTEM", lambda: {"ram": 95, "top": "chrome.exe"}):
            self.assertTrue([a for a in herald._system() if a[0] == "sys:ram"])

    def test_herald_system_flags_own_brain(self):
        fake = types.SimpleNamespace(
            virtual_memory=lambda: types.SimpleNamespace(percent=95.0),
            disk_usage=lambda p: types.SimpleNamespace(free=50 * 2**30),
            process_iter=lambda attrs: [types.SimpleNamespace(info={"name": "llama-server.exe",
                                                                    "memory_info": types.SimpleNamespace(rss=99)})],
            sensors_battery=lambda: None)
        with mock.patch.dict(sys.modules, {"psutil": fake}):
            self.assertTrue(f._herald_system().get("own_brain"))

    def test_calendar_error_backs_off(self):
        calls = []

        def boom(*a, **k):
            calls.append(1)
            raise OSError("ağ yok")
        tok = Path(tempfile.mkdtemp()) / "token.json"
        tok.write_text("{}")
        from datetime import datetime, timedelta
        now = datetime.now()
        with mock.patch.object(f.gmail, "TOKEN_FILE", tok), mock.patch.object(f.gmail, "_api", boom), \
                mock.patch.dict(f._HERALD_CACHE, {"ts": 0.0, "until": None, "items": [], "retry": 0}):
            for _ in range(3):
                try:
                    f._herald_events(now, now + timedelta(minutes=10))
                except OSError:
                    pass
        self.assertEqual(len(calls), 1)

    def test_persona_file_with_bom_and_ansi(self):
        import persona
        tmp = Path(tempfile.mkdtemp()) / "kisilik.md"
        tmp.write_bytes("\ufeffDaha resmi konuş.".encode("utf-8"))
        with mock.patch.object(persona, "FILE", tmp), mock.patch.dict(os.environ, {"FRIDAY_KISILIK": "1"}):
            b = persona.block()
            self.assertIn("Daha resmi konuş.", b)
            self.assertNotIn("\ufeff", b)
            tmp.write_bytes("Kısa konuş".encode("cp1254"))
            self.assertIn("Kısa konuş", persona.block())  # Türkçe ANSI
            tmp.write_bytes("Şakacı ol".encode("utf-16"))  # PowerShell 5: echo ... > kisilik.md
            self.assertIn("Şakacı ol", persona.block())

    def test_prefix_save_skipped_with_mmproj(self):
        with mock.patch.object(f, "PREFIX_SAVE", True), mock.patch.object(f, "BACKEND", "llamacpp"), \
                mock.patch.object(f, "LLAMA_ARGS", ["-m", "x.gguf", "--mmproj", "mm.gguf"]):
            self.assertFalse(f._prefix_ok())
        with mock.patch.object(f, "PREFIX_SAVE", True), mock.patch.object(f, "BACKEND", "llamacpp"), \
                mock.patch.object(f, "LLAMA_ARGS", ["-m", "x.gguf"]):
            self.assertTrue(f._prefix_ok())

    def test_dictate_paste_error_is_reported(self):
        import dictate
        events = []
        with mock.patch.object(dictate, "PASTE", lambda t: "Hata: pencere yok"), \
                mock.patch.object(dictate, "TRANSCRIBE", lambda a: "merhaba dünya"), \
                mock.patch.object(dictate, "_emit", events.append), \
                mock.patch.object(dictate, "capture", lambda k, r: ([np.ones(16000, np.int16)], 1.0)), \
                mock.patch.object(dictate, "KEY_DOWN", lambda k: False):
            self.assertIsNone(dictate.once([0x11], None))
        self.assertTrue(any("yapıştırılamadı" in e.get("text", "") for e in events))

    def test_profile_env_does_not_clash_with_perf_mode(self):
        import perf
        src = Path(perf.__file__).read_text(encoding="utf-8")
        self.assertIn('"FRIDAY_PROFIL"', src)
        self.assertNotIn('environ.get("FRIDAY_PERF"', src)


if __name__ == "__main__":
    unittest.main()
