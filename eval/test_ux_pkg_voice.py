import os
import queue
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import voice  # noqa: E402


def _speaker():
    sp = voice.Speaker.__new__(voice.Speaker)
    sp.q, sp.disabled = queue.Queue(), False
    sp._used, sp._cut, sp._last_say, sp._mon, sp.barged = 0, False, 0.0, None, False
    return sp


class SummaryTest(unittest.TestCase):
    def test_short_untouched(self):
        self.assertEqual(voice.summarize_for_speech("Tamam efendim."), "Tamam efendim.")

    def test_long_cut(self):
        out = voice.summarize_for_speech("Birinci cümle. " + "Uzun uzun anlatıyorum. " * 40)
        self.assertLessEqual(len(out), voice.SPEAK_MAX_CHARS)

    def test_budget_per_reply(self):
        sp = _speaker()
        long = "Merhaba dünya. " + "Bu uzun bir cümle. " * 30
        first = sp._budget(long)
        self.assertTrue(first.endswith("Devamı ekranda."))
        self.assertEqual(sp._budget("Bir cümle daha."), "")
        sp.new_reply()
        self.assertEqual(sp._budget("Kısa."), "Kısa.")

    def test_off(self):
        old = voice.SPEAK_SUMMARY
        voice.SPEAK_SUMMARY = False
        try:
            t = "Uzun cümle. " * 50
            self.assertEqual(_speaker()._budget(t), t)
        finally:
            voice.SPEAK_SUMMARY = old

    def test_barge_in_default_off_with_echo_guard(self):
        # 1.1: söz kesme gerçek hoparlörle denenene kadar varsayılan KAPALI (FRIDAY_BARGE_IN=1 açar); yankı çalınan
        # sesle karşılaştırılır (BargeDetector), boş yere iki kez susarsa oturumda kendini kapatır (barge_result).
        self.assertEqual(voice.BARGE_IN, os.environ.get("FRIDAY_BARGE_IN", "0") in ("1", "true", "on", "yes"))
        self.assertTrue(hasattr(voice, "BargeDetector") and hasattr(voice, "barge_result"))


class LauncherTest(unittest.TestCase):
    def test_version(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packaging"))
        import friday_launcher
        self.assertEqual(friday_launcher.main(["--version"]), 0)


if __name__ == "__main__":
    unittest.main()
