import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import codews  # noqa: E402

CALC = "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n"
TEST = ("import unittest\nfrom calc import add, mul\n\n\nclass T(unittest.TestCase):\n"
        "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n\n"
        "    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n")


class CodeWsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()
        self.proj = self.home / "proj"
        (self.proj / "tests").mkdir(parents=True)
        (self.proj / "node_modules").mkdir()
        (self.proj / "node_modules" / "x.js").write_text("add")
        (self.proj / "calc.py").write_text(CALC)
        (self.proj / "main.py").write_text("print(1)\n")
        (self.proj / "tests" / "test_calc.py").write_text(TEST)
        self.p = mock.patch.object(codews, "HOME", self.home)
        self.p.start()
        codews.STATE.update(root=None, readonly=False)
        self.out = codews.open_project(str(self.proj))

    def tearDown(self):
        self.p.stop()
        codews.STATE.update(root=None, readonly=False)
        self.tmp.cleanup()

    def test_open_map(self):
        self.assertIn("Python", self.out)
        self.assertIn("main.py", self.out)
        self.assertIn("unittest", self.out)
        self.assertNotIn("node_modules", self.out)

    def test_open_outside_profile_refused(self):
        self.assertIn("profil", codews.open_project(tempfile.gettempdir() + "/../.."))

    def test_search_and_read(self):
        out = codews.code_search(r"def add")
        self.assertIn("calc.py:1:", out)
        self.assertNotIn("node_modules", codews.code_search("add"))
        self.assertIn("2:     return a - b", codews.code_read("calc.py", 1, 3))

    def test_edit_outside_and_ambiguity(self):
        self.assertIn("aktif projenin", codews.code_edit(str(self.home / "x.py"), "", "x"))
        self.assertIn("2 kez", codews.code_edit("calc.py", "return a", "return b"))
        self.assertIn("bulunamadı", codews.code_edit("calc.py", "nope", "x"))

    def test_fail_then_fix_then_pass(self):
        out = codews.run_tests()
        self.assertIn("BAŞARISIZ", out)
        self.assertIn("test_add", out)
        diff = codews.code_edit("calc.py", "return a - b", "return a + b")
        self.assertIn("+    return a + b", diff)
        self.assertIn("Yedek", diff)
        self.assertIn("GEÇTİ", codews.run_tests())

    def test_destructive_and_injection(self):
        with mock.patch.object(codews, "CONFIRM", lambda k, t: False):
            self.assertIn("onay", codews.run_tests("rm -rf ."))
        self.assertIn("zincir", codews.run_tests("python -V & del x"))

    def test_task(self):
        out = codews.code_task("Toplama hatasını düzelt\nhatayı bul\ndüzelt\ntest et")
        self.assertIn("Sıradaki adım: 1. hatayı bul", out)
        out = codews.code_task(done="1")
        self.assertIn("Sıradaki adım: 2.", out)
        self.assertTrue((self.proj / ".friday_task.md").is_file())

    def test_friday_dir_readonly(self):
        with mock.patch.object(codews, "CODE_DIR", self.proj):
            codews.open_project(str(self.proj))
        self.assertIn("salt okunur", codews.code_edit("calc.py", "return a - b", "x"))


if __name__ == "__main__":
    unittest.main()
