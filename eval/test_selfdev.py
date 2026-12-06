"""selfdev.py + idle öneri hattı: sahte beyin ve geçici git reposuyla. Gerçek FRIDAY reposuna, memory.db'ye ve jetonlara
dokunulmaz."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.environ.setdefault("FRIDAY_DB", str(Path(tempfile.gettempdir()) / "friday_test_selfdev.db"))
os.environ["FRIDAY_IDLE"] = "1"
import idle  # noqa: E402
import selfdev  # noqa: E402

M_PY = "def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n"
TEST_PY = ("import sys, unittest\nsys.path.insert(0, '.')\nimport m\n\n\nclass T(unittest.TestCase):\n"
           "    def test_add(self):\n        self.assertEqual(m.add(2, 3), 5)\n")
GOOD = "--- a/m.py\n+++ b/m.py\n@@ -4,2 +4,3 @@\n \n def mul(a, b):\n+    \"\"\"Çarpım.\"\"\"\n     return a * b\n"
BAD = "--- a/m.py\n+++ b/m.py\n@@ -1,3 +1,3 @@\n def add(a, b):\n-    return a + b\n+    return a - b\n \n"


def sh(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_selfdev_"))
        self.repo = self.tmp / "repo"
        (self.repo / "eval").mkdir(parents=True)
        (self.repo / "m.py").write_text(M_PY, encoding="utf-8")
        (self.repo / "eval" / "test_m.py").write_text(TEST_PY, encoding="utf-8")
        (self.repo / ".gitignore").write_text("*token*.json\n", encoding="utf-8")
        sh(self.tmp, "init", "-q", str(self.repo))
        for k, v in (("user.name", "T"), ("user.email", "t@t"), ("core.autocrlf", "false")):
            sh(self.repo, "config", k, v)
        sh(self.repo, "add", "-A")
        sh(self.repo, "commit", "-q", "-m", "init")
        selfdev._baseline.clear()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestPipeline(Base):
    def test_index_and_sources(self):
        idx = selfdev.repo_index(self.repo)
        self.assertIn("m.py: add, mul", idx)
        picks = selfdev.parse_picks("m.py:mul\nyok.py:x\nm.py:uydurma\nm.py:add\nm.py:mul", self.repo)
        self.assertEqual(picks, [("m.py", "mul"), ("m.py", "add")])
        src = selfdev.sources(self.repo, picks)
        self.assertEqual(len(src), 2)
        self.assertIn("return a * b", src[0])

    def test_check_accepts_real_diff(self):
        self.assertIsNone(selfdev.check_diff(self.repo, GOOD))

    def test_check_rejects(self):
        cases = {
            "yok": GOOD.replace("m.py", "yok.py"),
            "gitignore": "--- a/.gitignore\n+++ b/.gitignore\n@@ -1 +1 @@\n-*token*.json\n+x\n",
            "token": GOOD.replace("m.py", "google_token.json"),
            "credentials": GOOD.replace("m.py", "credentials.json"),
            "dışarı": GOOD.replace("m.py", "../m.py"),
            "mutlak": GOOD.replace("a/m.py", "C:/Windows/m.py"),
            "yeni dosya": "--- /dev/null\n+++ b/n.py\n@@ -0,0 +1 @@\n+x = 1\n",
            "uymayan": GOOD.replace(" def mul(a, b):", " def bol(a, b):"),
            "boş": "",
        }
        for name, diff in cases.items():
            with self.subTest(name):
                self.assertIsNotNone(selfdev.check_diff(self.repo, diff))
        self.assertEqual(sh(self.repo, "status", "--porcelain"), "")

    def test_sandbox_pass_and_fail_never_touch_live(self):
        ok, summary = selfdev.sandbox_test(self.repo, GOOD)
        self.assertTrue(ok, summary)
        self.assertIn("Ran 1 test", summary)
        ok, summary = selfdev.sandbox_test(self.repo, BAD)
        self.assertFalse(ok)
        self.assertIn("test_add", summary)
        self.assertEqual((self.repo / "m.py").read_text(encoding="utf-8"), M_PY)
        self.assertEqual(sh(self.repo, "status", "--porcelain"), "")
        self.assertEqual(len(sh(self.repo, "worktree", "list").splitlines()), 1)

    def test_sandbox_uses_temp_db(self):
        seen = {}
        real = subprocess.run

        def spy(cmd, *a, **k):
            if cmd and cmd[0] == sys.executable:
                seen["db"] = k["env"]["FRIDAY_DB"]
            return real(cmd, *a, **k)
        with mock.patch("subprocess.run", spy):
            selfdev.sandbox_test(self.repo, GOOD)
        self.assertNotEqual(Path(seen["db"]).resolve(), (BASE / "memory.db").resolve())
        self.assertIn("friday_sandbox_", seen["db"])

    def test_apply_commit_and_revert(self):
        sha, err = selfdev.apply(self.repo, GOOD, "FRIDAY öneri #1: belge")
        self.assertIsNone(err)
        self.assertIn("Çarpım", (self.repo / "m.py").read_text(encoding="utf-8"))
        self.assertEqual(sh(self.repo, "log", "-1", "--format=%s"), "FRIDAY öneri #1: belge")
        self.assertIsNone(selfdev.revert(self.repo, sha))
        self.assertEqual((self.repo / "m.py").read_text(encoding="utf-8"), M_PY)
        self.assertEqual(len(sh(self.repo, "log", "--oneline").splitlines()), 3)
        self.assertIsNotNone(selfdev.revert(self.repo, "; rm -rf /"))

    def test_lf_diff_on_crlf_file(self):
        (self.repo / "m.py").write_bytes(M_PY.replace("\n", "\r\n").encode())  # FRIDAY dosyaları gibi CRLF
        if sh(self.repo, "status", "--porcelain"):
            sh(self.repo, "commit", "-q", "-am", "crlf")
        self.assertIsNone(selfdev.check_diff(self.repo, GOOD))
        self.assertIsNone(selfdev.apply(self.repo, GOOD, "crlf öneri")[1])
        data = (self.repo / "m.py").read_bytes()
        self.assertIn("Çarpım.\"\"\"\r\n".encode(), data)
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))

    def test_lf_file_stays_lf(self):
        (self.repo / "m.py").write_bytes(M_PY.encode())
        if sh(self.repo, "status", "--porcelain"):  # Windows'ta setUp CRLF yazdı; başka yerde dosya zaten LF
            sh(self.repo, "commit", "-q", "-am", "lf")
        self.assertIsNone(selfdev.apply(self.repo, GOOD.replace("\n", "\r\n"), "lf öneri")[1])
        self.assertNotIn(b"\r", (self.repo / "m.py").read_bytes())

    def test_apply_refuses_dirty_file_and_leaves_others(self):
        (self.repo / "eval" / "test_m.py").write_text(TEST_PY + "# el ile\n", encoding="utf-8")
        sha, err = selfdev.apply(self.repo, GOOD, "x")
        self.assertIsNone(err)
        self.assertIn("test_m.py", sh(self.repo, "status", "--porcelain"))  # başka değişiklik commit'lenmedi
        (self.repo / "m.py").write_text(M_PY + "# el ile\n", encoding="utf-8")
        self.assertIsNotNone(selfdev.apply(self.repo, GOOD.replace("Çarpım", "Başka"), "y")[1])


class TestIdleFlow(Base):
    def setUp(self):
        super().setUp()
        idle._db = None
        self.old_db = os.environ["FRIDAY_DB"]
        os.environ["FRIDAY_DB"] = str(self.tmp / "t.db")
        self.events, self.prompts = [], []
        self.answers = []

        def brain(messages):
            self.prompts.append(messages[-1]["content"])
            return self.answers.pop(0)
        self.patches = [mock.patch.object(selfdev, "REPO", self.repo),
                        mock.patch.object(idle, "PROPOSALS_DIR", self.tmp / "proposals"),
                        mock.patch.object(idle, "emit", self.events.append),
                        mock.patch.object(idle, "last_input", time.time() - 3600),
                        mock.patch.object(idle, "busy", lambda: False),
                        mock.patch.object(idle, "brain", brain)]
        for p in self.patches:
            p.start()
        idle.PAUSE.clear()
        idle._stop.clear()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        idle._stop.clear()
        idle._db and idle._db.close()
        idle._db = None
        os.environ["FRIDAY_DB"] = self.old_db
        super().tearDown()

    def run_job(self, diff):
        self.answers = ["m.py:mul", f"BAŞLIK: mul belgesi\nGerekçe: okunur.\n```diff\n{diff}```"]
        idle.job_proposal()

    def test_tested_proposal_approve_applies_and_revert(self):
        self.run_job(GOOD)
        self.assertIn("m.py: add, mul", self.prompts[0])  # kod haritası verildi
        self.assertIn("return a * b", self.prompts[1])  # seçilen fonksiyonun kaynağı verildi
        p = idle.proposals()[0]
        self.assertEqual(p["test"], "passed")
        self.assertEqual((self.repo / "m.py").read_text(encoding="utf-8"), M_PY)  # onaysız uygulanmadı
        items = [e for e in self.events if e.get("type") == "proposals"][-1]["items"]
        self.assertEqual(items[0]["test"], "passed")
        self.assertIsNone(idle.set_proposal(p["id"], "approved"))
        self.assertIn("Çarpım", (self.repo / "m.py").read_text(encoding="utf-8"))
        self.assertEqual(sh(self.repo, "log", "-1", "--format=%s"), f"FRIDAY öneri #{p['id']}: mul belgesi")
        self.assertTrue(any("Yeniden başlatınca etkin" in e.get("text", "") for e in self.events))
        applied = idle.proposals("applied")[0]
        self.assertTrue(applied["sha"])
        self.assertIsNotNone(idle.set_proposal(p["id"], "approved"))  # ikinci kez uygulanmaz
        self.assertIsNone(idle.set_proposal(p["id"], "revert"))
        self.assertEqual((self.repo / "m.py").read_text(encoding="utf-8"), M_PY)
        self.assertEqual(idle.proposals("reverted")[0]["id"], p["id"])
        self.assertIsNotNone(idle.set_proposal(p["id"], "revert"))

    def test_failed_proposal_cannot_be_applied(self):
        self.run_job(BAD)
        p = idle.proposals()[0]
        self.assertEqual(p["test"], "failed")
        self.assertIn("test_add", p["summary"])
        self.assertIsNotNone(idle.set_proposal(p["id"], "approved"))
        self.assertEqual((self.repo / "m.py").read_text(encoding="utf-8"), M_PY)
        self.assertIsNone(idle.set_proposal(p["id"], "rejected"))  # silinebilir
        self.assertEqual(idle.proposals(), [])

    def test_dangerous_or_fake_diff_not_saved(self):
        for diff in ("--- a/.gitignore\n+++ b/.gitignore\n@@ -1 +1 @@\n-*token*.json\n+x\n",
                     GOOD.replace("m.py", "yok.py"), GOOD.replace(" def mul(a, b):", " def bol(a, b):")):
            self.run_job(diff)
        self.assertEqual(idle.proposals(), [])
        self.assertEqual(sh(self.repo, "status", "--porcelain"), "")

    def test_unknown_function_pick_stops(self):
        self.answers = ["friday.py:uydurma"]
        idle.job_proposal()
        self.assertEqual(idle.proposals(), [])
        self.assertEqual(self.answers, [])


if __name__ == "__main__":
    unittest.main()
