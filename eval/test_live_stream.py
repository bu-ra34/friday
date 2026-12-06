"""Canlı akış paneli: düşünce/araç çıktısı olayları ve gizleme."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import run  # noqa: E402

F = run.load_friday()
import uibridge  # noqa: E402


class TestLiveStream(unittest.TestCase):
    def test_live_text_keeps_lines_and_hides_secrets(self):
        t = uibridge.live_text("satır1\nsatır2 password: hunter2 https://x.com/a?token=abc")
        self.assertIn("satır1\nsatır2", t)
        self.assertNotIn("hunter2", t)
        self.assertNotIn("token=abc", t)

    def test_live_text_clips_middle(self):
        t = uibridge.live_text("a" * 50 + "b" * 50, limit=20)
        self.assertTrue(t.startswith("a" * 10) and t.endswith("b" * 10))

    def test_live_args_multiline_code(self):
        self.assertEqual(uibridge.live_args({"code": "x=1\nprint(x)"}), "code:\nx=1\nprint(x)")

    def test_run_streams_output_live(self):
        got = []
        F.LIVE_OUT = got.append
        try:
            out, code = F._run([sys.executable, "-c", "import time;print('bir',flush=True);time.sleep(0.6);print('iki')"], 20)
        finally:
            F.LIVE_OUT = None
        self.assertEqual(code, 0)
        self.assertEqual("".join(got).replace("\r", ""), out.replace("\r", ""))
        self.assertGreaterEqual(len(got), 2)  # parça parça geldi

    def test_tool_done_has_full_output_for_owner_only(self):
        ev = uibridge.tool_done("run_shell", "satır1\nsatır2", 5, owner=True)
        self.assertEqual(ev["output"], "satır1\nsatır2")
        self.assertNotIn("output", uibridge.tool_done("run_shell", "x", 5, owner=False))


if __name__ == "__main__":
    unittest.main()
