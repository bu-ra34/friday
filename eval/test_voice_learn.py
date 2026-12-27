"""Ses profilinin kullandıkça öğrenmesi ve birden çok kişinin tanınması: geçici dosyalar ve sahte ses izleriyle
(mikrofon/model yok). Gerçek voices/ klasörüne yazılmaz."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import face  # noqa: E402
import voice  # noqa: E402

_guard = mock.patch.object(voice.sd, "InputStream", side_effect=AssertionError("testte gerçek mikrofon açılmamalı"))


def setUpModule():
    _guard.start()


def tearDownModule():
    _guard.stop()


def unit(v):
    v = np.asarray(v, dtype=np.float64)
    return v / np.linalg.norm(v)


class TestVoiceLearn(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.saved = (voice.PROFILE, voice.BANK, voice.LEARN_OK, voice._embed, voice._last_learn[0], voice.LEARN_MIN)
        voice.PROFILE = Path(self.dir.name, "sahip.npy")
        voice.BANK = Path(self.dir.name, "sahip_bank.npy")
        voice.LEARN_MIN = -1.0  # bu testler banka mekaniğini (sığdırma/hız sınırı) ölçer; kayma eşiği ayrı sınanır
        self.base = unit([1, 0, 0])
        np.save(voice.PROFILE, self.base)
        voice._last_learn[0] = -1e9

    def tearDown(self):
        voice.PROFILE, voice.BANK, voice.LEARN_OK, voice._embed, voice._last_learn[0], voice.LEARN_MIN = self.saved
        self.dir.cleanup()

    def test_base_always_kept_and_bank_capped(self):
        for i in range(100):
            self.assertTrue(voice.learn(unit([0, 1, 0]), now=i * 61.0))
        bank = np.load(voice.BANK)
        self.assertEqual(len(bank), voice.BANK_MAX)
        np.testing.assert_allclose(bank[:voice.BASE_N], np.repeat(self.base[None], voice.BASE_N, axis=0))
        profile = np.load(voice.PROFILE)
        self.assertAlmostEqual(float(np.linalg.norm(profile)), 1.0, places=6)
        self.assertGreater(float(profile @ self.base), 0.1)  # ilk kayıt profilde hep söz sahibi

    def test_rate_limited(self):
        self.assertTrue(voice.learn(unit([0, 1, 0]), now=1000.0))
        self.assertFalse(voice.learn(unit([0, 1, 0]), now=1030.0))
        self.assertTrue(voice.learn(unit([0, 1, 0]), now=1061.0))

    def test_owner_score_learns_only_when_allowed(self):
        voice._embed = lambda audio: unit([1, 0.2, 0])
        long_audio = np.zeros(voice.RATE * 2, dtype=np.int16)
        for allowed, audio, learned in ((None, long_audio, False), (lambda: False, long_audio, False),
                                        (lambda: True, np.zeros(voice.RATE, dtype=np.int16), False),
                                        (lambda: True, long_audio, True)):
            voice.LEARN_OK = allowed
            voice._last_learn[0] = -1e9
            voice.BANK.unlink(missing_ok=True)
            voice.owner_score(audio)
            self.assertEqual(voice.BANK.exists(), learned, (allowed, len(audio)))

    def test_rejected_voice_never_learned(self):
        voice._embed = lambda audio: unit([0, 0, 1])  # sahibe benzemiyor (skor < OWNER_MIN)
        voice.LEARN_OK = lambda: True
        voice.owner_score(np.zeros(voice.RATE * 2, dtype=np.int16))
        self.assertFalse(voice.BANK.exists())


class TestFaceCount(unittest.TestCase):
    def test_faces_tracks_last_frame(self):
        w = face.Watcher(source=lambda: np.zeros((10, 10, 3), np.uint8), clock=lambda: 0.0)
        for seen in ((2, {"owner"}), (1, {"owner"}), (0, set())):
            w._look = lambda frame, s=seen: s
            w._step()
            self.assertEqual(w.faces, seen[0])


OWNER, ALI, STRANGER, AYSE = 1, 2, 3, 4  # sesin ilk örneği kimin konuştuğunu taşır (sahte _embed)


def audio(who, sec=2.0):
    a = np.zeros(int(voice.RATE * sec), np.int16)
    a[0] = who
    return a


class Seg:
    def __init__(self, text):
        self.text = text


class VoiceRig(unittest.TestCase):
    """Geçici voices/: sahip [1,0,0], misafir ali [0,1,0]. Ali'nin sesi sahibe de eşiğin üstünde benzer (~0.51)
    ama kendi profiline daha çok (~0.86): asıl ayırt edilmesi gereken durum."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = Path(self.dir.name)
        self.embs = {OWNER: unit([1, 0.1, 0]), ALI: unit([0.6, 1, 0]), STRANGER: unit([0, 0, 1]),
                     AYSE: unit([0, 0.2, 1]), 5: unit([0.1, 0.1, 1]), 6: unit([0, 0.4, 1])}
        self.embedded = []
        self.records = []
        self.said = []

        def embed(a):
            self.embedded.append(int(a[0]))
            return self.embs[int(a[0])]
        for p in (mock.patch.object(voice, "PROFILE", d / "sahip.npy"),
                  mock.patch.object(voice, "BANK", d / "sahip_bank.npy"),
                  mock.patch.object(voice, "LEARN_OK", None),
                  mock.patch.object(voice, "last_speaker", None),
                  mock.patch.object(voice, "_last_learn", [-1e9]),
                  mock.patch.object(voice, "_embed", embed),
                  mock.patch.object(voice, "record", lambda *a, **k: self.records.pop(0)),
                  mock.patch.object(voice, "_load_whisper", lambda: self),
                  mock.patch("builtins.input", side_effect=AssertionError("input() çağrılmamalı"))):
            p.start()
            self.addCleanup(p.stop)
        np.save(voice.PROFILE, unit([1, 0, 0]))
        np.save(d / "ali.npy", unit([0, 1, 0]))
        self.owner_bytes = voice.PROFILE.read_bytes()

    def transcribe(self, *a, **k):  # sahte whisper modeli
        return [Seg("saat kaç")], None

    def listen(self, who, verify=True):
        self.records = [who if who is None else audio(who)]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            text = voice.listen(verify=verify)
        return text, out.getvalue()

    def assert_owner_untouched(self):
        self.assertEqual(voice.PROFILE.read_bytes(), self.owner_bytes)
        self.assertFalse(voice.BANK.exists())


class TestIdentify(VoiceRig):
    def test_best_profile_wins(self):
        pid, score = voice.identify(audio(OWNER))
        self.assertEqual(pid, "owner")
        self.assertAlmostEqual(score, float(self.embs[OWNER][0]), places=6)
        pid, score = voice.identify(audio(ALI))
        self.assertEqual(pid, "ali")
        self.assertAlmostEqual(score, float(self.embs[ALI][1]), places=6)
        self.assertGreaterEqual(float(self.embs[ALI][0]), voice.OWNER_MIN)  # sahibe de benziyordu
        self.assertEqual(voice.identify(audio(STRANGER)), (None, 0.0))

    def test_none_cases(self):
        self.assertEqual(voice.identify(audio(OWNER, sec=0.4)), (None, None))
        self.assertEqual(voice.identify(None), (None, None))
        voice.PROFILE.unlink()
        (voice.PROFILE.parent / "ali.npy").unlink()
        self.assertEqual(voice.identify(audio(OWNER)), (None, None))
        self.assertEqual(self.embedded, [])  # profil yokken ses izi boşuna hesaplanmaz

    def test_bank_and_bad_files_are_not_profiles(self):
        d = voice.PROFILE.parent
        np.save(voice.BANK, np.ones((7, 3)))
        np.save(d / "tablo.npy", np.ones((2, 3)))
        (d / "bozuk.npy").write_bytes(b"bozuk")
        self.assertEqual(set(voice._profiles()), {"owner", "ali"})
        self.assertEqual(voice.identify(audio(ALI))[0], "ali")

    def test_profile_path(self):
        self.assertEqual(voice.profile_path("owner"), voice.PROFILE)
        self.assertEqual(voice.profile_path("ali"), voice.PROFILE.parent / "ali.npy")
        self.assertEqual(voice.profile_path("çağrı"), voice.PROFILE.parent / "çağrı.npy")
        for pid in ("sahip", "sahip_bank", "../x", "a/b", "a b", "", None):
            with self.assertRaises(ValueError, msg=pid):
                voice.profile_path(pid)


class TestLastSpeaker(VoiceRig):
    def test_listen_sets_speaker(self):
        self.assertEqual(self.listen(ALI), ("saat kaç", ""))
        self.assertEqual(voice.last_speaker, "ali")
        self.assertEqual(self.listen(OWNER)[0], "saat kaç")
        self.assertEqual(voice.last_speaker, "owner")
        text, log = self.listen(STRANGER)
        self.assertEqual(text, "")
        self.assertIn("tanımadığım ses, yok sayıldı — benzerlik 0.00", log)
        self.assertIsNone(voice.last_speaker)

    def test_none_without_verification_or_profiles(self):
        self.listen(ALI)
        self.assertEqual(self.listen(ALI, verify=False)[0], "saat kaç")
        self.assertIsNone(voice.last_speaker)
        self.listen(ALI)
        self.assertEqual(self.listen(None)[0], "")  # hiç ses gelmedi
        self.assertIsNone(voice.last_speaker)
        voice.PROFILE.unlink()
        (voice.PROFILE.parent / "ali.npy").unlink()
        self.assertEqual(self.listen(STRANGER), ("saat kaç", ""))  # doğrulama kapalı: eskisi gibi kabul
        self.assertIsNone(voice.last_speaker)

    def test_guest_profile_alone_does_not_lock_out(self):
        voice.PROFILE.unlink()  # sahibin ses profili yok: eskisi gibi doğrulama kapalı
        self.assertEqual(self.listen(STRANGER)[0], "saat kaç")
        self.assertEqual(self.listen(ALI)[0], "saat kaç")
        self.assertEqual(voice.last_speaker, "ali")

    def test_wake_sets_speaker_and_logs_pid(self):
        self.records = [audio(STRANGER), audio(ALI)]
        beams = []

        def transcribe(model, a, prompt, beam=1):
            beams.append(beam)
            return "Friday saat kaç"
        with mock.patch.object(voice, "load_tiny", lambda: None), \
                mock.patch.object(voice.endpoint, "FAST_WORDS", False), \
                mock.patch.object(voice, "_transcribe", transcribe), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(voice.wait_for_wake(), "saat kaç")
        self.assertEqual(beams, [1, 1, 5])  # iki tiny taraması beam 1; komut yeniden yazımı (kabul edilen ses) beam 5
        log = out.getvalue()
        self.assertIn("tanımadığım bir ses 'Friday' dedi, yok sayıldı — benzerlik 0.00", log)
        self.assertIn(f"ses tanındı — benzerlik {self.embs[ALI][1]:.2f}, kişi: ali", log)
        self.assertEqual(voice.last_speaker, "ali")
        self.assertEqual(self.embedded, [STRANGER, ALI])  # konuşma başına tek ses izi


class TestWhisperFallback(unittest.TestCase):
    """FRIDAY_WHISPER yüklenemezse 'small'a düşülür; gerçek model yüklenmez (sahte WhisperModel)."""

    def run_load(self, configured, failing):
        made = []

        class Fake:
            def __init__(self, name, **kw):
                if name in failing:
                    raise RuntimeError(f"{name} bulunamadı")
                made.append(name)
        fake_mod = mock.MagicMock(WhisperModel=Fake)
        with mock.patch.dict(sys.modules, {"faster_whisper": fake_mod}), \
                mock.patch.object(voice, "_whisper", None), mock.patch.object(voice, "WHISPER_MODEL", configured), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            model = voice._load_whisper()
        return model, made, out.getvalue()

    def test_bad_value_falls_back_to_small_with_warning(self):
        model, made, log = self.run_load("buyuk-yanlis", {"buyuk-yanlis"})
        self.assertEqual(made, ["small"])
        self.assertIsNotNone(model)
        self.assertIn("FRIDAY_WHISPER='buyuk-yanlis'", log)
        self.assertIn("'small'", log)

    def test_good_value_used_without_warning(self):
        _, made, log = self.run_load("large-v3-turbo", set())
        self.assertEqual((made, log), (["large-v3-turbo"], ""))

    def test_small_failure_still_raises(self):
        with self.assertRaises(RuntimeError):
            self.run_load("small", {"small"})


class TestGuestNeverLearned(VoiceRig):
    def setUp(self):
        super().setUp()
        voice.LEARN_OK = lambda: True  # kamera "sahip tek başına" dese bile

    def test_listen_and_wake(self):
        self.listen(ALI)
        self.records = [audio(ALI)]
        with mock.patch.object(voice, "load_tiny", lambda: None), \
                mock.patch.object(voice, "_transcribe", lambda model, a, prompt, beam=1: "Friday"), \
                contextlib.redirect_stdout(io.StringIO()):
            voice.wait_for_wake()
        self.assertGreaterEqual(voice.owner_score(audio(ALI)), voice.OWNER_MIN)
        self.assert_owner_untouched()

    def test_owner_still_learned_once_per_utterance(self):
        self.listen(OWNER)
        self.assertTrue(voice.BANK.exists())
        self.assertEqual(self.embedded, [OWNER])  # doğrulama ve öğrenme aynı ses izini kullanır


class TestEnrollPerson(VoiceRig):
    def say(self, text):
        self.said.append(text)

    def test_saves_profile_skipping_silence(self):
        self.records = [audio(AYSE), None, audio(5, sec=0.3), audio(5), audio(6)]
        with contextlib.redirect_stdout(io.StringIO()):
            ok, low = voice.enroll_person("ayse", self.say)
        self.assertTrue(ok)
        self.assertEqual(self.said, [f"Lütfen şu cümleyi okuyun: {line}" for line in voice.LINES[:5]])
        self.assertEqual(self.records, [])
        self.assertEqual(self.embedded, [AYSE, 5, 6])
        profile = np.load(voice.profile_path("ayse"))
        self.assertAlmostEqual(float(np.linalg.norm(profile)), 1.0, places=6)
        mean = unit(np.mean([self.embs[k] for k in (AYSE, 5, 6)], axis=0))
        np.testing.assert_allclose(profile, mean)
        self.assertAlmostEqual(low, min(float(self.embs[k] @ mean) for k in (AYSE, 5, 6)), places=6)
        self.assert_owner_untouched()
        self.assertEqual(voice.identify(audio(AYSE))[0], "ayse")

    def test_needs_three_recordings(self):
        self.records = [audio(AYSE), None, None, audio(AYSE), None]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(voice.enroll_person("ayse", self.say, n=5), (False, None))
        self.assertFalse(voice.profile_path("ayse").exists())
        self.assert_owner_untouched()

    def test_never_owner(self):
        for pid in ("owner", "sahip", "sahip_bank", "../x"):
            with self.assertRaises(ValueError, msg=pid):
                voice.enroll_person(pid, self.say)
        self.assertEqual(self.said, [])
        self.assert_owner_untouched()


class TestRemoveProfile(VoiceRig):
    def test_remove(self):
        self.assertFalse(voice.remove_profile("owner"))
        self.assertFalse(voice.remove_profile("sahip"))
        self.assertFalse(voice.remove_profile("../sahip"))
        self.assertTrue(voice.remove_profile("ali"))
        self.assertFalse((voice.PROFILE.parent / "ali.npy").exists())
        self.assertFalse(voice.remove_profile("ali"))
        self.assertEqual(voice.PROFILE.read_bytes(), self.owner_bytes)


class TestAntiDrift(unittest.TestCase):
    """learn() yeni örneği ancak DEĞİŞMEZ TEMELE (bankanın ilk BASE_N örneği) yeterince benziyorsa alır: ev halkının
    sesi, kaymış ortalamaya benzese bile profili kendine çekemesin."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = Path(self.dir.name)
        self.saved = (voice.PROFILE, voice.BANK, voice._last_learn[0], voice.LEARN_MIN)
        voice.PROFILE, voice.BANK = d / "sahip.npy", d / "sahip_bank.npy"
        voice._last_learn[0] = -1e9
        self.base = unit([1, 0, 0])

    def tearDown(self):
        voice.PROFILE, voice.BANK, voice._last_learn[0], voice.LEARN_MIN = self.saved

    def test_far_from_base_rejected_even_if_profile_drifted(self):
        base = np.repeat(self.base[None], voice.BASE_N, axis=0)
        drift = np.repeat(unit([0.2, 1, 0])[None], voice.BANK_MAX - voice.BASE_N, axis=0)
        bank = np.vstack([base, drift])
        np.save(voice.BANK, bank)
        mean = bank.mean(axis=0)
        np.save(voice.PROFILE, mean / np.linalg.norm(mean))
        before = voice.BANK.read_bytes()
        emb = unit([0.2, 1, 0])  # kaymış ortalamaya yakın ama temele uzak
        self.assertLess(float(emb @ self.base), voice.LEARN_MIN)
        self.assertFalse(voice.learn(emb, now=1e6))
        self.assertEqual(voice.BANK.read_bytes(), before)  # banka hiç değişmedi

    def test_near_base_learned_and_base_unchanged(self):
        np.save(voice.PROFILE, self.base)
        emb = unit([1, 0.3, 0])
        self.assertGreaterEqual(float(emb @ self.base), voice.LEARN_MIN)
        self.assertTrue(voice.learn(emb, now=1e6))
        bank = np.load(voice.BANK)
        np.testing.assert_allclose(bank[:voice.BASE_N], np.repeat(self.base[None], voice.BASE_N, axis=0))

    def test_threshold_configurable(self):
        np.save(voice.PROFILE, self.base)
        emb = unit([0.2, 1, 0])
        self.assertFalse(voice.learn(emb, now=1e6))  # varsayılan eşik: temele uzak, reddedilir
        voice.LEARN_MIN = 0.1  # FRIDAY_LEARN_MIN ile gevşetilince öğrenir
        self.assertTrue(voice.learn(emb, now=2e6))


class TestOwnerMargin(unittest.TestCase):
    """_identify sahibi kabul ederken owner skoru en yakın misafir profilini OWNER_MARGIN payla geçmeli."""

    def setUp(self):
        self.saved = (voice._embed, voice._profiles, voice.OWNER_MARGIN)
        voice._profiles = lambda: {"owner": np.array([1.0, 0, 0]), "anne": np.array([0, 1.0, 0])}

    def tearDown(self):
        voice._embed, voice._profiles, voice.OWNER_MARGIN = self.saved

    def ident(self, owner_score, guest_score):
        voice._embed = lambda a: np.array([owner_score, guest_score, 0.0])  # dot: owner=1. ekseni, anne=2. eksen
        return voice.identify(np.zeros(voice.RATE, np.int16))

    def test_owner_rejected_without_margin(self):
        self.assertEqual(self.ident(0.50, 0.47), (None, 0.50))  # misafire de bu kadar benziyor
        self.assertEqual(self.ident(0.50, 0.40), ("owner", 0.50))  # pay yeterli

    def test_below_threshold_is_none(self):
        self.assertEqual(self.ident(0.40, 0.10), (None, 0.40))

    def test_guest_best_unaffected_by_margin(self):
        self.assertEqual(self.ident(0.50, 0.80), ("anne", 0.80))  # en yakın misafir: pay aranmaz

    def test_margin_configurable(self):
        voice.OWNER_MARGIN = 0.0  # FRIDAY_OWNER_MARGIN=0: pay aranmaz
        self.assertEqual(self.ident(0.50, 0.47), ("owner", 0.50))

    def test_margin_reject_sets_reason(self):
        self.assertEqual(self.ident(0.50, 0.47), (None, 0.50))
        near, gap = voice.last_reject
        self.assertEqual(near, "anne")
        self.assertAlmostEqual(gap, 0.03)
        hint = voice.reject_hint(0.50)
        self.assertIn("ses sahibe ve anne'e benziyor, sahip sayılmadı — fark 0.03 < 0.06", hint)
        self.assertIn("FRIDAY_OWNER_MARGIN", hint)
        self.assertEqual(self.ident(0.50, 0.40), ("owner", 0.50))  # kabul: neden sıfırlanır
        self.assertIsNone(voice.last_reject)

    def test_plain_unknown_voice_has_no_reason(self):
        self.ident(0.50, 0.47)
        self.assertEqual(self.ident(0.40, 0.10), (None, 0.40))  # eşik altı: pay yüzünden değil
        self.assertIsNone(voice.last_reject)
        self.assertIn("tanımadığım ses, yok sayıldı — benzerlik 0.40", voice.reject_hint(0.40))
        self.assertIn("tanımadığım bir ses 'Friday' dedi", voice.reject_hint(0.40, wake=True))

    def test_listen_prints_margin_hint(self):
        with tempfile.TemporaryDirectory() as d:
            profile = Path(d, "sahip.npy")  # PROFILE yoksa doğrulama kapalı olur
            np.save(profile, np.array([1.0, 0, 0]))
            voice._embed = lambda a: np.array([0.50, 0.47, 0.0])
            with mock.patch.object(voice, "PROFILE", profile), \
                    mock.patch.object(voice, "record", lambda *a, **k: np.zeros(voice.RATE, np.int16)), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(voice.listen(verify=True), "")
        self.assertIn("sahip sayılmadı", out.getvalue())


class TestVoiceHardening(unittest.TestCase):
    def test_identify_rejects_nan_zero_norm_and_wrong_shape(self):
        with tempfile.TemporaryDirectory() as d:
            dp = Path(d)
            np.save(dp / "sahip.npy", unit([1, 0, 0]))
            np.save(dp / "wrong_shape.npy", unit([1, 0, 0, 0, 0]))
            np.save(dp / "nan_guest.npy", np.array([np.nan, 0.0, 0.0]))
            with mock.patch.object(voice, "PROFILE", dp / "sahip.npy"), \
                    mock.patch.object(voice, "BANK", dp / "sahip_bank.npy"):
                self.assertEqual(set(voice._profiles()), {"owner"})
                with mock.patch.object(voice, "_embed", lambda a: np.array([np.nan, 0.0, 0.0])):
                    self.assertEqual(voice.identify(np.zeros(voice.RATE, np.int16)), (None, None))
                with mock.patch.object(voice, "_embed", lambda a: np.array([0.0, 0.0, 0.0])):
                    self.assertEqual(voice.identify(np.zeros(voice.RATE, np.int16)), (None, None))
                with mock.patch.object(voice, "_embed", lambda a: unit([1, 0, 0])):
                    self.assertEqual(voice.identify(np.zeros(voice.RATE, np.int16))[0], "owner")

    def test_turkish_hallucination_and_fillers_and_audio_guards(self):
        self.assertTrue(voice.is_overhear_noise("Allah'ım ya"))
        self.assertTrue(voice.is_overhear_noise("Iıı"))
        self.assertTrue(voice.is_overhear_noise("Eee hmm"))
        self.assertEqual(voice._rms(np.array([], dtype=np.int16)), 0.0)
        self.assertEqual(voice._transcribe(mock.MagicMock(), None, "p"), "")
        self.assertEqual(voice._transcribe(mock.MagicMock(), b"", "p"), "")

        fake_whisper = mock.MagicMock()
        fake_whisper.transcribe.return_value = ([Seg("İZLEDİĞİNİZ İÇİN TEŞEKKÜR EDERİM.")], None)
        with mock.patch.object(voice, "record", lambda *a, **k: np.zeros(voice.RATE, np.int16)), \
                mock.patch.object(voice, "_load_whisper", lambda: fake_whisper):
            self.assertEqual(voice.listen(verify=False), "")

    def test_warmup_independent_and_no_mic_fallback(self):
        loaded = []
        with mock.patch.object(voice, "_load_piper", side_effect=FileNotFoundError("no onnx.json")), \
                mock.patch.object(voice, "_load_whisper", lambda: loaded.append("whisper")), \
                contextlib.redirect_stdout(io.StringIO()):
            voice.warm_up()
        self.assertEqual(loaded, ["whisper"])

        with mock.patch.object(voice, "record", side_effect=OSError("no mic")), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(voice.listen(verify=False), "")


if __name__ == "__main__":
    unittest.main()
