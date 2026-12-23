"""Söz bitince hızlı cevap (endpoint.py + voice.record/listen/wait_for_wake). Mikrofon, VAD ve Whisper sahte:
ses blokları harflerle yazılır. S = kullanıcının sözü, t = arkadaki televizyon (insan sesi ama kısık), k = klavye
tıkı (yüksek ama konuşma değil), . = sessizlik; her harf 100 ms."""
import contextlib
import io
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import platform_stubs  # noqa: E402

platform_stubs.install()
import numpy as np  # noqa: E402

import endpoint  # noqa: E402
import voice  # noqa: E402

N = 1600
LEVEL = {"S": 2000, "s": 220, "t": 500, "k": 5000, ".": 20}


def block(ch):
    return np.full(N, LEVEL[ch], np.int16)


def spoken(audio):
    """Kayıttaki sözlü blok sayısı."""
    return int(np.sum(np.asarray(audio)[::N] == LEVEL["S"]))


def vad(audio):
    """Sahte Silero: S, s ve t insan sesi, k ve . değil."""
    v = np.round(np.asarray(audio)[N // 2::N] * 32768)
    out = []
    for i, x in enumerate(v):
        if x in (LEVEL["S"], LEVEL["s"], LEVEL["t"]):
            if out and out[-1]["end"] == i * N:
                out[-1]["end"] += N
            else:
                out.append({"start": i * N, "end": (i + 1) * N})
    return out


class Mic:
    """Sahte InputStream: senaryoyu okur, bitince hep son harfi verir. pace: blok başına gerçek süre."""
    script, pos, pace = "", 0, 0.004

    def __init__(self, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def read(self, n):
        time.sleep(Mic.pace)
        ch = Mic.script[Mic.pos] if Mic.pos < len(Mic.script) else "."
        Mic.pos += 1
        return block(ch).reshape(-1, 1), False


class Rig(unittest.TestCase):
    def setUp(self):
        Mic.pos = 0
        for p in (mock.patch.object(voice.sd, "InputStream", Mic), mock.patch.object(endpoint, "_vad", vad),
                  mock.patch.object(voice, "_noise", 20.0), mock.patch.object(voice, "_own_level", None),
                  mock.patch.object(voice, "FAST_END", True), mock.patch.object(endpoint, "FAST_WORDS", True),
                  mock.patch.object(voice, "_speaking", [False, -100.0]), mock.patch.object(voice, "last_speaker", None),
                  mock.patch.object(voice, "_tiny", None)):
            p.start()
            self.addCleanup(p.stop)

    def record(self, script, **k):
        Mic.script = script
        k.setdefault("adaptive", True)
        k.setdefault("wait_sec", 3)
        audio = voice.record(**k)
        return audio

    def ahead(self, quick="", full_blocks=3, **k):
        """Asıl yazımı full_blocks blok süren Ahead; kaç sözlü blok gördüğünü döndürür."""
        self.runs = []

        def full(audio, heard):
            self.runs.append(spoken(audio))
            time.sleep(full_blocks * Mic.pace)
            return spoken(audio)
        return endpoint.Ahead(full, quick=None if quick is None else (lambda a: quick), **k)


class TestRecord(Rig):
    def test_clicks_after_speech_do_not_hold_mic_open(self):
        # eskiden her tık sessizlik sayacını sıfırlıyor, mikrofon 30 sn açık kalıyordu
        self.record("....SSSSSS" + "..k" * 60)
        self.assertLess(Mic.pos, 26)
        Mic.pos = 0
        with mock.patch.object(voice, "FAST_END", False):
            self.record("....SSSSSS" + "..k" * 60)
        self.assertGreater(Mic.pos, 150)

    def test_background_tv_does_not_hold_mic_open(self):
        with mock.patch.object(voice, "_noise", 400.0):  # sürekli açık televizyon ortam gürültüsüne yansımıştır
            self.record("tttt" + "S" * 8 + "t" * 80)
        self.assertLess(Mic.pos, 30)

    def test_soft_sentence_ending_is_still_speech(self):
        audio = self.record("....SSSSSS" + "s" * 12 + "SS")  # eşiğin (300) altında kalan cümle sonu, sonra devam
        self.assertEqual(spoken(audio), 8)

    def test_pause_then_more_speech_is_one_utterance(self):
        ahead = self.ahead(full_blocks=6)
        audio = self.record("....SSSSSS" + "." * 8 + "SSSS", ahead=ahead)
        self.assertEqual(ahead.result(audio), (None, 10))  # yarım sözün yazımı atıldı
        self.assertEqual(self.runs, [6, 10])
        self.assertEqual((ahead.redone, ahead.hits), (1, 1))

    def test_unfinished_sentence_waits_longer(self):
        for quick, pause in (("yarın saat dokuzda", 14), ("Spotify'dan", 14)):
            Mic.pos = 0
            ahead = self.ahead(quick=quick, full_blocks=1)
            audio = self.record("....SSSSSS" + "." * pause + "SSSS", ahead=ahead)
            self.assertEqual(spoken(audio), 10, quick)

    def test_finished_sentence_ends_early(self):
        ahead = self.ahead(quick="ışığı kapat", full_blocks=1)
        audio = self.record("....SSSSSS", ahead=ahead)
        self.assertLessEqual(Mic.pos, 10 + 8)
        self.assertEqual(ahead.result(audio)[1], 6)
        self.assertEqual(self.runs, [6])  # kayıt sürerken yapılan yazım kullanıldı, ikinci kez yazılmadı

    def test_single_click_neither_resumes_nor_ends(self):
        ahead = self.ahead(quick="ışığı kapat", full_blocks=8)
        self.record("....SSSSSS....k....k", ahead=ahead)
        self.assertEqual(ahead.redone, 0)

    def test_speaking_at_once_is_heard(self):
        # "Efendim?"den hemen sonra konuşan: ilk yarım saniye atılmaz, sözün kendisi gürültü sayılmaz
        audio = self.record("SSSSSSSS", adaptive=False)
        self.assertEqual(spoken(audio), 8)
        Mic.pos = 0
        with mock.patch.object(voice, "FAST_END", False):
            self.assertIsNone(self.record("SSSSSSSS", adaptive=False, wait_sec=2))

    def test_tv_at_start_is_ambient_not_user(self):
        self.assertIsNone(self.record("t" * 40, adaptive=False, wait_sec=2))
        with mock.patch.object(voice, "_own_level", 2000.0):
            Mic.pos = 0
            self.assertIsNone(self.record("t" * 40, adaptive=False, wait_sec=2))

    def test_own_echo_ignored(self):
        with mock.patch.object(voice, "_speaking", [False, time.monotonic() + 1]):
            self.assertIsNone(self.record("SSS" + "." * 40, adaptive=False, wait_sec=2))

    def test_early_blip_goes_back_to_waiting(self):
        audio = self.record("k" + "." * 9 + "SSSSSS", adaptive=False)
        self.assertEqual(spoken(audio), 6)

    def test_music_raises_ambient_level(self):
        # müzik eşiği hep aşarsa mikrofon hiç 'boş' sayılmazdı: konuşma olmayan ses ortama eklenir
        self.record("k" * 200, max_sec=2)
        self.assertEqual(voice._noise, 500.0)

    def test_max_sec_while_speaking_uses_whole_audio(self):
        ahead = self.ahead()
        audio = self.record("....SSSS......" + "S" * 40, max_sec=3, ahead=ahead)
        self.assertEqual(ahead.result(audio)[1], spoken(audio))

    def test_stop_cancels(self):
        closed = []
        ahead = self.ahead(quick="ışığı kapat", full_blocks=500, on_closed=closed.append)
        self.assertIsNone(self.record("....SSSS", ahead=ahead, stop=lambda: Mic.pos > 20))
        self.assertEqual(closed, [True, False])
        self.assertIsNone(ahead.f)

    def test_vad_that_never_hears_user_falls_back_to_loudness(self):
        with mock.patch.object(endpoint, "_vad", lambda a: []):
            audio = self.record("....SSSSSSSSSSSSSSSS")
        self.assertEqual(spoken(audio), 16)

    def test_broken_or_missing_vad(self):
        def boom(a):
            raise RuntimeError("x")
        with mock.patch.object(endpoint, "_vad", boom):
            self.assertEqual(spoken(self.record("....SSSSSS")), 6)
            self.assertIs(endpoint._vad, False)
        with mock.patch.object(endpoint, "_vad", None), mock.patch.object(endpoint, "_load_vad", boom), \
                contextlib.redirect_stdout(io.StringIO()):
            Mic.pos = 0
            self.assertEqual(spoken(self.record("....SSSSSS")), 6)


class TestListen(Rig):
    def listen(self, script, text="yarın hava nasıl olacak", quick=None, verify=("owner", 0.8), **k):
        self.small = []

        def transcribe(audio, **kw):
            self.small.append(spoken(np.round(audio * 32768)))
            time.sleep(k.get("slow", 0))
            return [types.SimpleNamespace(text=text)], None
        Mic.script, Mic.pos = script, 0
        self.events = []
        with mock.patch.object(voice, "_load_whisper", lambda: types.SimpleNamespace(transcribe=transcribe)), \
                mock.patch.object(voice, "_tiny", None if quick is None else "tiny"), \
                mock.patch.object(voice, "_transcribe", lambda m, a, p, beam=1: quick), \
                mock.patch.object(voice, "_verify", lambda a: verify), \
                mock.patch.object(voice, "UI_EMIT", self.events.append), contextlib.redirect_stdout(io.StringIO()):
            return voice.listen(verify=True)

    def states(self):
        return [e["state"] for e in self.events if e["type"] == "state"]

    def test_ui_leaves_listening_while_transcribing(self):
        self.assertEqual(self.listen("....SSSSSS", slow=0.05), "yarın hava nasıl olacak")
        self.assertEqual(self.states(), ["thinking"])
        self.assertFalse([e for e in self.events if e["type"] == "mic_level"][-1]["listening"])
        self.assertEqual(voice.last_speaker, "owner")

    def test_ui_returns_to_listening_when_user_goes_on(self):
        self.listen("....SSSSSS" + "." * 8 + "SSSSSS", slow=0.05)
        self.assertEqual(self.states(), ["thinking", "listening", "thinking"])
        self.assertEqual(self.small[-1], 12)

    def test_short_command_skips_big_model(self):
        self.assertEqual(self.listen("....SSSSSS", quick="Saat kac?"), "saat kaç")
        self.assertEqual(self.small, [])
        self.assertEqual(self.listen("....SSSSSS", quick="Saat kaçta kalkıyor?"), "yarın hava nasıl olacak")

    def test_stranger_is_rejected_before_any_shortcut(self):
        self.assertEqual(self.listen("....SSSSSS", quick="saat kaç", verify=(None, 0.1)), "")
        self.assertEqual(self.small, [])
        self.assertIsNone(voice.last_speaker)


class TestWake(Rig):
    def wake(self, script, quick, small="", verify=("owner", 0.8), check=True):
        self.small, self.tiny = 0, 0

        def transcribe(model, audio, prompt, beam=1):
            if model == "tiny":
                self.tiny += 1
                return quick(audio)
            self.small += 1
            return small(audio) if callable(small) else small
        Mic.script = script
        stop = threading.Timer(3, voice.PAUSED.set)
        with mock.patch.object(voice, "_tiny", "tiny"), mock.patch.object(voice, "load_tiny", lambda: None), \
                mock.patch.object(voice, "_load_whisper", lambda: "small"), \
                mock.patch.object(voice, "_transcribe", transcribe), \
                mock.patch.object(voice, "_overhear", lambda *a: self.heard.append(a[1])), \
                mock.patch.object(voice, "_verify", lambda a: verify), contextlib.redirect_stdout(io.StringIO()):
            self.heard = []
            try:
                stop.start()
                return voice.wait_for_wake()
            finally:
                stop.cancel()

    def test_pause_after_name_keeps_command(self):
        # "Friday ... (1,1 sn) ... ışığı kapat": eskiden "Efendim?" denip komut kaçıyordu
        full = lambda a: "Friday, ışığı kapat" if spoken(a) > 5 else "Friday."  # noqa: E731
        with mock.patch.object(Mic, "pace", 0.01):
            got = self.wake("....SSSS" + "." * 11 + "SSSSSS", quick=full,
                            small=lambda a: (time.sleep(0.1), full(a))[1])
        self.assertEqual(got, "ışığı kapat")

    def test_instant_command(self):
        self.assertEqual(self.wake("....SSSSSS", quick=lambda a: "Friday saat kac"), "saat kaç")
        self.assertEqual(self.small, 0)

    def test_mention_never_takes_shortcut(self):
        texts = iter(["Friday'e saat kaç", "Friday, ışığı kapat"])
        got = self.wake("....SSSSSS" + "." * 20 + "SSSSSS", quick=lambda a: next(texts), small="Friday, ışığı kapat")
        self.assertEqual(got, "ışığı kapat")
        self.assertGreaterEqual(self.small, 1)

    def test_other_speech_never_reaches_big_model(self):
        texts = iter(["bugün hava güzel", "Friday saat kaç"])
        self.assertEqual(self.wake("....SSSSSS" + "." * 14 + "SSSSSS", quick=lambda a: next(texts)), "saat kaç")
        self.assertEqual((self.small, self.heard), (0, ["bugün hava güzel"]))


class TestFinished(unittest.TestCase):
    DONE = ["Friday saat kaç", "Yarın hava nasıl olacak", "Işığı kapat", "Yarın sabah yedide beni uyandır",
            "Ekranda ne yazıyor", "Ahmet'e geç kalacağımı yaz", "Dolar kaç lira", "Beni duyuyor musun",
            "Bugün çok yoruldum", "Yarın yağmur yağacak mı", "Saat kaç Friday?", "Euro ne kadar"]
    OPEN = ["Yarın saat dokuzda", "Spotify'dan", "Ahmet'e", "Işığı kapat ve", "Akşam yemeği için", "Eve gidince",
            "Eğer yağmur yağarsa", "Dosyayı açıp", "Bana kısa bir", "Mesela", "Işığı kapat...", "Yarın sabah,"]
    UNSURE = ["Friday", "Projelerim", "", "Hey Friday."]

    def test_lists(self):
        for want, items in ((True, self.DONE), (False, self.OPEN), (None, self.UNSURE)):
            for s in items:
                self.assertIs(endpoint.finished(s), want, s)

    def test_fast(self):
        t = time.perf_counter()
        for s in (self.DONE + self.OPEN) * 20:
            endpoint.finished(s)
        self.assertLess((time.perf_counter() - t) / 480, 0.005)


class TestInstantCommandsAreModelFree(unittest.TestCase):
    def test_each_has_a_quick_answer(self):
        if "friday" not in sys.modules:
            os.environ["FRIDAY_DB"] = os.path.join(tempfile.mkdtemp(prefix="friday_endpoint_test_"), "test.db")
        import friday
        with mock.patch.object(friday.desktop, "media", lambda a: a):
            for phrase in endpoint.INSTANT.values():
                self.assertTrue(friday.quick_command(phrase), phrase)

    def test_off_switch_and_near_misses(self):
        self.assertIsNone(endpoint.instant("saat kaçta"))
        self.assertIsNone(endpoint.instant("sesi kapat"))
        with mock.patch.object(endpoint, "FAST_WORDS", False):
            self.assertIsNone(endpoint.instant("saat kaç"))


class TestJobs(unittest.TestCase):
    def test_stale_queued_job_never_runs(self):
        lock, ran = threading.Lock(), []
        with lock:
            job = endpoint._Job(ran.append, lock, 1)
            job.stale = True
        job.done.wait(2)
        self.assertEqual(ran, [])

    def test_error_reaches_caller(self):
        def bad(a, h):
            raise ValueError("model")
        ahead = endpoint.Ahead(bad)
        ahead.step(lambda: np.zeros(1, np.int16), 0.9)
        with self.assertRaises(ValueError):
            ahead.result(np.zeros(1, np.int16))


if __name__ == "__main__":
    unittest.main()
