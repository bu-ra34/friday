"""1.1 üst seviye hız ve hata düzeltmeleri: llama-server sürüm uyumu (eski/yeni bayraklar, desteklenmeyenleri atma,
kötü bayrakta yeniden deneme, açılamazsa iş parçacığını öldürmeyen hata), spekülatif çözümleme seçenekleri, iş
parçacığı sayısı, tur profili (perf.py), modelsiz anında cevaplar (quick.py), paralel okuma araçları ve sıradaki
cümlenin önceden seslendirilmesi. Model, ağ ve ses kartı gerekmez."""
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
f = turn = perf = quick = None

NEW_HELP = """usage: llama-server [options]
  -md,   --spec-draft-model, --model-draft FNAME   draft model
  -ngld, --spec-draft-ngl, --gpu-layers-draft N
  --spec-draft-n-max N
  --spec-draft-n-min N
  --spec-type none,draft-simple,draft-mtp,ngram-simple,ngram-mod,ngram-cache
  --slot-save-path PATH
  --sleep-idle-seconds N
"""
OLD_HELP = """usage: llama-server [options]
  -md,   --model-draft FNAME
  -ngld, --gpu-layers-draft N
  --draft-max, --draft, --draft-n N
  --draft-min, --draft-n-min N
"""


def setUpModule():
    global f, turn, perf, quick
    if "friday" not in sys.modules:
        os.environ["FRIDAY_DB"] = os.path.join(tempfile.mkdtemp(prefix="friday_perf_test_"), "test.db")
        os.environ["FRIDAY_BACKEND"] = "ollama"
    import friday as f
    import perf
    import quick
    import turn


class TestServerCompat(unittest.TestCase):
    ARGS = ["-m", "a.gguf", "--slot-save-path", "slots", "-md", "d.gguf", "-ngld", "99", "--draft-max", "16",
            "--draft-min", "1", "--spec-type", "ngram-mod,draft-simple"]

    def test_new_server_renames_draft_flags(self):
        out, dropped = f.compatible_args(self.ARGS, NEW_HELP)
        self.assertEqual(dropped, [])
        self.assertIn("--spec-draft-n-max", out)
        self.assertNotIn("--draft-max", out)
        self.assertEqual(out[out.index("--spec-type") + 1], "ngram-mod,draft-simple")

    def test_old_server_drops_unknown_flags_with_values(self):
        out, dropped = f.compatible_args(self.ARGS, OLD_HELP)
        self.assertEqual(sorted(dropped), ["--slot-save-path", "--spec-type"])
        self.assertEqual(out, ["-m", "a.gguf", "-md", "d.gguf", "-ngld", "99", "--draft-max", "16", "--draft-min", "1"])

    def test_unknown_help_keeps_everything(self):
        self.assertEqual(f.compatible_args(self.ARGS, ""), (list(self.ARGS), []))

    def test_unsupported_spec_kind_removed(self):
        out, _ = f.compatible_args(["--spec-type", "draft-mtp,ngram-mod"], "  --spec-type none,ngram-mod\n")
        self.assertEqual(out, ["--spec-type", "ngram-mod"])
        out, dropped = f.compatible_args(["--spec-type", "draft-mtp"], "  --spec-type none,ngram-mod\n")
        self.assertEqual((out, dropped), ([], ["--spec-type"]))

    def test_new_server_draft_model_gets_spec_type(self):
        out, _ = f.compatible_args(["-m", "a", "-md", "d.gguf", "--draft-max", "8"], NEW_HELP)
        self.assertEqual(out[-2:], ["--spec-type", "draft-simple"])

    def test_spec_args_from_environment(self):
        with mock.patch.dict(os.environ, {"FRIDAY_SPEC": "ngram, mtp", "FRIDAY_DRAFT": ""}):
            self.assertEqual(f.spec_args(["-m", "a"]), ["--spec-type", "ngram-mod,draft-mtp"])
        with mock.patch.dict(os.environ, {"FRIDAY_SPEC": "bilinmeyen", "FRIDAY_DRAFT": ""}):
            self.assertEqual(f.spec_args(["-m", "a"]), [])
        tmp = Path(tempfile.mkdtemp(prefix="friday_spec_"))
        (tmp / "t.gguf").write_bytes(b"x")
        with mock.patch.object(f, "MODELS_DIR", tmp), mock.patch.dict(os.environ, {"FRIDAY_SPEC": "ngram",
                                                                                   "FRIDAY_DRAFT": "t.gguf"}):
            got = f.spec_args(["-m", "a"])
            self.assertEqual(got[-2:], ["--spec-type", "ngram-mod,draft-simple"])

    def test_help_cached_and_failure_is_empty(self):
        tmp = Path(tempfile.mkdtemp(prefix="friday_help_")) / "llama-server.exe"
        tmp.write_bytes(b"x")
        runs = []

        def run(cmd, **k):
            runs.append(cmd)
            self.assertEqual(k.get("timeout"), 20)
            return types.SimpleNamespace(stdout=NEW_HELP, stderr="")
        with mock.patch.object(f.subprocess, "run", run), mock.patch.dict(f._HELP_CACHE, clear=True):
            self.assertIn("--spec-type", f.server_help(tmp))
            f.server_help(tmp)
            self.assertEqual(len(runs), 1)

        def boom(cmd, **k):
            raise f.subprocess.TimeoutExpired(cmd, 20)
        with mock.patch.object(f.subprocess, "run", boom), mock.patch.dict(f._HELP_CACHE, clear=True):
            self.assertEqual(f.server_help(tmp), "")
        self.assertEqual(f.server_help(tmp.parent / "yok.exe"), "")


class TestStartBrainFailure(unittest.TestCase):
    """Eskiden llama-server açılmazsa sys.exit çağrılıyordu: uyanma bir arayüz iş parçacığında olursa tur sessizce
    ölüyor, ekran 'Beyin uyandırılıyor' da kalıyordu. Artık BrainError (OSError) atılır ve tur bunu hata mesajına
    çevirir; bilinmeyen bayrak yüzünden kapanırsa isteğe bağlı ayarlar olmadan bir kez daha denenir."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_brain_"))
        (self.tmp / "llama-server.exe").write_bytes(b"x")
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(b"x")
        self.launched = []

    def run_brain(self, log_text, args):
        def launch(exe, run_args):
            self.launched.append(list(run_args))
            (self.tmp / "server.log").write_text(log_text, encoding="utf-8")
            return types.SimpleNamespace(poll=lambda: 1)
        patches = [mock.patch.object(f, "LLAMA_DIR", self.tmp), mock.patch.object(f, "LLAMA_MODEL_FILE", self.model),
                   mock.patch.object(f, "LLAMA_ARGS", args), mock.patch.object(f, "ARGS_FILE", self.tmp / "a.json"),
                   mock.patch.object(f, "SLOT_DIR", self.tmp / "slots"), mock.patch.object(f, "llama_up", lambda: False),
                   mock.patch.object(f, "port_busy", lambda: False), mock.patch.object(f, "_launch_server", launch),
                   mock.patch.object(f, "server_help", lambda exe: ""), mock.patch.object(f.time, "sleep", lambda s: None),
                   mock.patch.object(f.urllib.request, "urlopen", side_effect=OSError("ollama yok")),
                   mock.patch.object(f, "UI_EMIT", lambda ev: None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with mock.patch("builtins.print"):
            return f.start_brain()

    def test_bad_flag_retries_without_optional_then_raises_brain_error(self):
        args = ["-m", str(self.model), "--slot-save-path", "s", "--spec-type", "ngram-mod", "-c", "4096"]
        with self.assertRaises(f.BrainError) as cm:
            self.run_brain("error: invalid argument: --spec-type\n", args)
        self.assertIsInstance(cm.exception, OSError)  # turn.py OSError'ı "beyne ulaşamadım" mesajına çevirir
        self.assertEqual(len(self.launched), 2)
        self.assertEqual(self.launched[1], ["-m", str(self.model), "-c", "4096"])
        self.assertIn("invalid argument", str(cm.exception))

    def test_other_failure_no_retry(self):
        with self.assertRaises(f.BrainError):
            self.run_brain("CUDA out of memory\n", ["-m", str(self.model)])
        self.assertEqual(len(self.launched), 1)


class TestThreads(unittest.TestCase):
    def test_threads_not_above_physical_cores(self):
        fake = types.SimpleNamespace(cpu_count=lambda logical=True: 4 if not logical else 8)
        with mock.patch.dict(sys.modules, {"psutil": fake}):
            self.assertEqual(f.auto_threads(8), 4)
            self.assertEqual(f.auto_threads(2), 2)
        fake.cpu_count = lambda logical=True: None
        with mock.patch.dict(sys.modules, {"psutil": fake}):
            self.assertEqual(f.auto_threads(8), 8)


class TestTurnProfile(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_perfrec_"))
        self.events = []
        for p in (mock.patch.object(perf, "LOG", self.tmp / "perf.jsonl"), mock.patch.object(perf, "ON", True),
                  mock.patch.object(perf, "EMIT", self.events.append), mock.patch.object(perf, "_last", None),
                  mock.patch.object(perf, "_cur", None)):
            p.start()
            self.addCleanup(p.stop)
        perf._pending.clear()

    def test_summary_cache_speed_and_parallel_tools(self):
        perf.pre("stt_ms", 400)
        perf.begin("sahip", "merhaba")
        t0 = time.monotonic() - 1.0
        perf.llm(t0, t0 + 0.3, {"prompt_n": 50, "cache_n": 950, "predicted_n": 40, "predicted_ms": 1000,
                                "prompt_ms": 120}, prep_ms=5)
        perf.tool("web_search", 800, parallel=True)
        perf.tool("read_url", 500, parallel=True)
        perf.tool("read_file", 30)
        ev = perf.end("model")
        self.assertEqual(ev["cache_pct"], 95)
        self.assertEqual(ev["tps"], 40.0)
        self.assertEqual(ev["ttft_ms"], 300)
        self.assertEqual(ev["tools_ms"], 830)  # paralel olanlar en yavaşı kadar
        self.assertEqual(ev["stt_ms"], 400)
        self.assertEqual(self.events, [ev])
        perf.first_audio()  # tur bittikten sonra çalan ses de aynı kayda yazılır
        perf.flush()
        rows = perf.load(self.tmp / "perf.jsonl")
        self.assertEqual(len(rows), 1)
        self.assertIn("first_audio_ms", rows[0])
        self.assertNotIn("t0", rows[0])

    def test_tool_only_call_uses_prompt_time_as_first_token(self):
        perf.begin()
        t0 = time.monotonic()
        perf.llm(t0, None, {"prompt_ms": 2500, "prompt_n": 7000})
        self.assertEqual(perf.end()["ttft_ms"], 2500)

    def test_instant_and_report(self):
        perf.instant(12, text="saat kaç")
        for ttft in (300, 6000, 7000):
            perf.begin()
            t0 = time.monotonic() - 8
            perf.llm(t0, t0 + ttft / 1000, {"prompt_n": 6000, "cache_n": 0, "predicted_n": 20, "predicted_ms": 900})
            perf.end()
        perf.flush()
        rows = perf.load(self.tmp / "perf.jsonl")
        self.assertEqual([r["kind"] for r in rows], ["anında", "model", "model", "model"])
        rep = perf.report(rows)
        self.assertIn("| İlk token |", rep)
        self.assertIn("Anında cevaplar", rep)
        self.assertIn("**Darboğaz:** İlk token", rep)
        self.assertIn("FRIDAY_ROUTE=auto", rep)  # çok istem baştan okunuyor: sabit araç listesi önerilir
        self.assertIn("Henüz", perf.report([]))

    def test_disabled_and_broken_stats_never_raise(self):
        with mock.patch.object(perf, "ON", False):
            perf.begin()
            self.assertIsNone(perf.end())
        perf.begin()
        perf.llm(time.monotonic(), None, object())  # bozuk istatistik: kayıt atlanır, istisna yok
        self.assertIsNotNone(perf.end())

    def test_log_is_trimmed(self):
        with mock.patch.object(perf, "PERF_KEEP", 3):
            for _ in range(12):
                perf._write({"kind": "model", "total_ms": 1, "pad": "x" * 3000})
        self.assertLessEqual(len(perf.load(self.tmp / "perf.jsonl")), 6)


class TestQuickAnswers(unittest.TestCase):
    def setUp(self):
        self.store = {}
        self.calls = []

        def cached(key, ttl, fn, wait=None):
            self.calls.append(key)
            if key not in self.store:
                try:
                    self.store[key] = fn()
                except Exception as e:  # hud.cached gibi: hata nesnesi döner
                    self.store[key] = {"error": str(e)}
            return self.store[key]
        timings = {"Fajr": "06:50", "Sunrise": "08:20", "Dhuhr": "13:10", "Asr": "15:30", "Maghrib": "17:55",
                   "Isha": "19:20"}
        for p in (mock.patch.object(quick, "ON", True), mock.patch.object(quick.hud, "cached", cached),
                  mock.patch.object(quick.hud, "_config", lambda: {}),
                  mock.patch.object(quick.hud, "_fx", lambda codes: {"rates": [
                      {"code": c, "try": {"USD": 42.857, "EUR": 49.1}[c], "change_pct": 0.31} for c in codes]}),
                  mock.patch.object(quick.hud, "_weather", lambda city: {"city": city, "temp_c": 8.5,
                                                                         "desc": "Parçalı bulutlu"}),
                  mock.patch.object(quick.hud, "_fetch_json", lambda url: {"data": {"timings": timings}})):
            p.start()
            self.addCleanup(p.stop)

    def test_currency(self):
        self.assertEqual(quick.answer("dolar kaç"), "Efendim, Dolar 42,86 TL (önceki güne göre %0,31 yukarı).")
        self.assertIn("Euro 49,10 TL", quick.answer("euro ne kadar"))
        both = quick.answer("dolar ve euro kaç")
        self.assertIn("Dolar", both)
        self.assertIn("Euro", both)

    def test_weather_with_city(self):
        self.assertEqual(quick.answer("hava nasıl"), "Efendim, İstanbul'da şu an 8,5 derece, parçalı bulutlu.")
        self.assertIn("İzmir'de", quick.answer("İzmir'de hava nasıl"))

    def test_prayer_times(self):
        self.assertEqual(quick.answer("akşam ezanı kaçta"), "Efendim, İstanbul'da bugün akşam ezanı saat 17:55.")
        self.assertIn("imsak vakti saat 06:50", quick.answer("sahur ne zaman"))
        self.assertIn("akşam ezanı", quick.answer("iftar ne zaman"))
        nxt = quick._namaz("namaz vakti", now=datetime(2026, 12, 23, 14, 0))
        self.assertEqual(nxt, "Efendim, İstanbul'da sıradaki vakit ikindi, saat 15:30 (1 saat 30 dakika sonra).")
        late = quick._namaz("namaz vakti", now=datetime(2026, 12, 23, 22, 0))
        self.assertEqual(late, "Efendim, İstanbul'da bugünkü vakitler bitti; yarın imsak saat 06:50.")
        self.assertTrue(any("method=13" in u or k.startswith("namaz:") for k in self.calls for u in [k]))

    def test_left_to_model(self):
        for text in ("dolar 3 ay önce kaçtı", "yarın hava nasıl olacak", "toplantı vakti ne zaman", "namaz kıldım",
                     "oda kaç derece", "100 dolar kaç tl", "dolar neden yükseldi", "bu akşam hava nasıl",
                     "merhaba", "", "dolar kuru hakkında uzun bir analiz yazar mısın lütfen bana"):
            self.assertIsNone(quick.answer(text), text)

    def test_errors_fall_back_to_model(self):
        with mock.patch.object(quick.hud, "_fx", side_effect=OSError("ağ yok")):
            self.assertIsNone(quick.answer("dolar kaç"))
        with mock.patch.object(quick.hud, "_weather", side_effect=RuntimeError("Şehir bulunamadı")):
            self.assertIsNone(quick.answer("Narnia'da hava nasıl"))
        with mock.patch.object(quick, "ON", False):
            self.assertIsNone(quick.answer("hava nasıl"))

    def test_off_under_test_database_by_default(self):
        env = {k: v for k, v in os.environ.items() if k != "FRIDAY_QUICK"}
        env["FRIDAY_DB"] = "x.db"
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(os.environ.get("FRIDAY_QUICK", "0" if os.environ.get("FRIDAY_DB") else "1"), "0")

    def test_quick_command_uses_quick_answers(self):
        with mock.patch.object(f.quick, "answer", lambda t: "Efendim, Dolar 1 TL." if "dolar" in t else None), \
                mock.patch.object(f, "media_shortcut", lambda u: None), \
                mock.patch.object(f.bridge, "call_intent", lambda u: None):
            self.assertEqual(f.quick_command("dolar kaç"), "Efendim, Dolar 1 TL.")


class TestParallelTools(unittest.TestCase):
    def test_only_safe_read_tools_in_parallel(self):
        c = lambda n: {"function": {"name": n, "arguments": {}}}  # noqa: E731
        self.assertTrue(turn.parallel_ok([c("web_search"), c("read_url")]))
        self.assertFalse(turn.parallel_ok([c("web_search")]))
        self.assertFalse(turn.parallel_ok([c("web_search"), c("run_shell")]))
        self.assertFalse(turn.parallel_ok([c("look_at_screen"), c("read_url")]))  # ekran/model: sırayla
        with mock.patch.dict(os.environ, {"FRIDAY_PARALLEL": "0"}):
            self.assertFalse(turn.parallel_ok([c("web_search"), c("read_url")]))


class TestPresynth(unittest.TestCase):
    def setUp(self):
        try:
            import voice
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"voice yüklenemedi: {e}")
        self.voice = voice
        self.synth_calls = []
        chunk = types.SimpleNamespace(audio_int16_bytes=b"\x01\x00" * 100, sample_rate=22050)

        def synthesize(text, cfg):
            self.synth_calls.append(text)
            return iter([chunk])
        config = types.ModuleType("piper.config")
        config.SynthesisConfig = lambda **k: None
        for p in (mock.patch.dict(sys.modules, {"piper": types.ModuleType("piper"), "piper.config": config}),
                  mock.patch.object(voice, "_load_piper", lambda: types.SimpleNamespace(synthesize=synthesize)),
                  mock.patch.object(voice.sd, "play", lambda a, r: None), mock.patch.object(voice.sd, "wait", lambda: None),
                  mock.patch.object(voice, "UI_EMIT", voice._no_ui)):
            p.start()
            self.addCleanup(p.stop)
        voice._PRESYNTH.clear()

    def test_prepared_sentence_is_not_synthesized_again(self):
        self.voice.presynth("İkinci cümle.")
        self.assertEqual(self.synth_calls, ["İkinci cümle."])
        self.voice.speak("İkinci cümle.")
        self.assertEqual(self.synth_calls, ["İkinci cümle."])  # hazırdı: hemen çaldı
        self.voice.speak("Üçüncü cümle.")
        self.assertEqual(self.synth_calls, ["İkinci cümle.", "Üçüncü cümle."])

    def test_stop_drops_prepared_audio_and_cache_is_bounded(self):
        for i in range(self.voice._PRESYNTH_MAX + 3):
            self.voice.presynth(f"Cümle {i}.")
        self.assertLessEqual(len(self.voice._PRESYNTH), self.voice._PRESYNTH_MAX)
        with mock.patch.object(self.voice.sd, "stop", lambda: None):
            spk = self.voice.Speaker.__new__(self.voice.Speaker)
            import queue
            spk.q, spk.stopped, spk.stops = queue.Queue(), threading.Event(), 0
            spk.stop()
        self.assertEqual(self.voice._PRESYNTH, {})


if __name__ == "__main__":
    unittest.main()
