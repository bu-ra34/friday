"""FRIDAY büyük proje kodlama yetenekleri ve sağlamlık/güvenlik düzeltmeleri testi.

Tamamen yerel ve izole (geçici klasörler, geçici SQLite DB, sahte yerel beyin; sıfır ağ/API çağrısı).
"""
import base64
import contextlib
import copy
import io
import http.client
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(HERE))

os.environ.setdefault("FRIDAY_DB", os.path.join(tempfile.mkdtemp(prefix="friday_peak_test_"), "test.db"))
os.environ.setdefault("FRIDAY_BACKEND", "ollama")

import bridge  # noqa: E402
import codeagent  # noqa: E402
import codews  # noqa: E402
import desktop  # noqa: E402
import gmail  # noqa: E402
import guard  # noqa: E402
import history  # noqa: E402
import idle  # noqa: E402
import reminders  # noqa: E402
import spotify  # noqa: E402
import turn  # noqa: E402
import ui  # noqa: E402
import uibridge  # noqa: E402

f = None


def setUpModule():
    global f
    assert Path(os.environ["FRIDAY_DB"]).resolve() != (BASE / "memory.db").resolve()
    import friday
    f = friday
    turn.bind(f)
    codeagent.bind(f)


def tearDownModule():
    codews.STATE.update(root=None, readonly=False)


def _git_init(repo: Path):
    for cmd in (
        ["git", "-C", str(repo), "init", "-q"],
        ["git", "-C", str(repo), "config", "user.name", "Test"],
        ["git", "-C", str(repo), "config", "user.email", "t@example.com"],
        ["git", "-C", str(repo), "config", "core.autocrlf", "false"],
    ):
        subprocess.run(cmd, check=True, capture_output=True)


class TempProjectMixin:
    def make_project(self, git=False):
        self._tmp = tempfile.TemporaryDirectory()
        self._home = Path(self._tmp.name).resolve()
        self._proj = self._home / "myproj"
        (self._proj / "pkg").mkdir(parents=True)
        (self._proj / "tests").mkdir(parents=True)
        (self._proj / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (self._proj / "pkg" / "math_ops.py").write_text(
            "import os\n\n\nclass Calculator:\n    def add(self, a, b):\n        return a - b\n\n\n"
            "def mul(x, y):\n    return x * y\n",
            encoding="utf-8",
        )
        (self._proj / "app.ts").write_text(
            "export interface User {\n  id: number;\n}\n\n"
            "export class Service {\n  runTask(id: number): boolean {\n    return true;\n  }\n}\n\n"
            "export const helper = (x: number) => x + 1;\n",
            encoding="utf-8",
        )
        (self._proj / "tests" / "test_math.py").write_text(
            "import unittest\nfrom pkg.math_ops import Calculator, mul\n\n\n"
            "class TestCalc(unittest.TestCase):\n"
            "    def test_add(self):\n        self.assertEqual(Calculator().add(2, 3), 5)\n\n"
            "    def test_mul(self):\n        self.assertEqual(mul(3, 4), 12)\n",
            encoding="utf-8",
        )
        if git:
            (self._proj / ".gitignore").write_text("ignored_secret.py\nbuild_out/\n", encoding="utf-8")
            (self._proj / "ignored_secret.py").write_text("SECRET_TOKEN = 'xyz'\n", encoding="utf-8")
            _git_init(self._proj)
            subprocess.run(["git", "-C", str(self._proj), "add", "-A"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(self._proj), "commit", "-q", "-m", "init"], check=True, capture_output=True)
        self._home_patch = mock.patch.object(codews, "HOME", self._home)
        self._home_patch.start()
        codews.STATE.update(root=None, readonly=False)
        return self._proj

    def cleanup_project(self):
        self._home_patch.stop()
        codews.STATE.update(root=None, readonly=False)
        self._tmp.cleanup()


class TestCodewsUpgrades(unittest.TestCase, TempProjectMixin):
    def setUp(self):
        self.proj = self.make_project(git=True)
        codews.open_project(str(self.proj))

    def tearDown(self):
        self.cleanup_project()

    def test_open_project_shows_git_branch_and_depth(self):
        out = codews.open_project(str(self.proj), depth=4)
        self.assertIn("git: evet (dal:", out)
        self.assertNotIn("ignored_secret.py", out)

    def test_code_symbols_py_and_ts_and_query(self):
        py_syms = codews.code_symbols("pkg/math_ops.py")
        self.assertIn("imports: os", py_syms)
        self.assertIn("class Calculator [L4-L6]", py_syms)
        self.assertIn("def add(self, a, b) [L5-L6]", py_syms)
        self.assertIn("def mul(x, y) [L9-L10]", py_syms)

        ts_syms = codews.code_symbols("app.ts")
        self.assertIn("interface User [L1]", ts_syms)
        self.assertIn("class Service [L5]", ts_syms)
        self.assertIn("runTask(id: number) [L6]", ts_syms)
        self.assertIn("const helper => [L11]", ts_syms)

        q_hits = codews.code_symbols(query="Calculator")
        self.assertIn("pkg/math_ops.py:4: class Calculator", q_hits)

        full_map = codews.code_symbols()
        self.assertIn("pkg/math_ops.py:", full_map)
        self.assertIn("app.ts:", full_map)

    def test_code_search_gitignore_and_context(self):
        self.assertEqual(codews.code_search("SECRET_TOKEN"), "Eşleşme yok.")
        ctx_out = codews.code_search(r"def mul", context=1, max_hits=10)
        self.assertIn("pkg/math_ops.py:9:", ctx_out)
        self.assertIn("pkg/math_ops.py-10-     return x * y", ctx_out)

    def test_code_edit_crlf_and_syntax_check(self):
        crlf_file = self.proj / "pkg" / "win.py"
        crlf_file.write_bytes(b"def f():\r\n    return 1\r\n")
        res = codews.code_edit("pkg/win.py", "def f():\n    return 1", "def f():\n    return 2")
        self.assertIn("+    return 2", res)
        self.assertNotIn("Sözdizimi hatası", res)
        raw = crlf_file.read_bytes()
        self.assertIn(b"\r\n", raw)
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))

        bad_py = codews.code_edit("pkg/broken.py", "", "def bad(:\n  pass\n")
        self.assertIn("Sözdizimi hatası", bad_py)
        bad_json = codews.code_edit("bad.json", "", "{oops")
        self.assertIn("JSON hatası", bad_json)

    def test_code_patch_atomic_success_and_rollback(self):
        orig_ops = (self.proj / "pkg" / "math_ops.py").read_text(encoding="utf-8")
        bad_patch = json.dumps([
            {"file": "pkg/math_ops.py", "old": "return a - b", "new": "return a + b"},
            {"file": "pkg/new_mod.py", "old": "", "new": "VAL = 99\n"},
            {"file": "pkg/math_ops.py", "old": "NON_EXISTENT_LINE", "new": "x"},
        ])
        fail_out = codews.code_patch(bad_patch)
        self.assertIn("Yama iptal (adım 3", fail_out)
        self.assertEqual((self.proj / "pkg" / "math_ops.py").read_text(encoding="utf-8"), orig_ops)
        self.assertFalse((self.proj / "pkg" / "new_mod.py").exists())

        good_patch = json.dumps([
            {"file": "pkg/math_ops.py", "old": "return a - b", "new": "return a + b"},
            {"file": "pkg/math_ops.py", "old": "return x * y", "new": "return x * y"},
            {"file": "pkg/helper.py", "old": "", "new": "def ok():\n    return True\n"},
        ])
        ok_out = codews.code_patch(good_patch)
        self.assertIn("Atomik yama uygulandı", ok_out)
        self.assertTrue((self.proj / "pkg" / "helper.py").is_file())
        self.assertIn("GEÇTİ", codews.run_tests())

    def test_code_file_op_and_security(self):
        self.assertIn("Klasör hazır", codews.code_file_op("mkdir", "sub/dir"))
        self.assertIn("Kopyalandı", codews.code_file_op("copy", "pkg/math_ops.py", "sub/dir/m.py"))
        self.assertIn("Taşındı", codews.code_file_op("move", "sub/dir/m.py", "sub/dir/m2.py"))
        self.assertTrue((self.proj / "sub" / "dir" / "m2.py").is_file())
        with mock.patch.object(codews, "CONFIRM", lambda k, t: False):
            self.assertIn("Kullanıcı reddetti", codews.code_file_op("delete", "sub"))
        with mock.patch.object(codews, "CONFIRM", lambda k, t: True):
            del_out = codews.code_file_op("delete", "sub")
            self.assertIn("çöp yedeği: .friday_trash/", del_out)
            self.assertFalse((self.proj / "sub").exists())
        self.assertIn(".git", codews.code_file_op("delete", ".git/config"))
        self.assertIn("aktif projenin", codews.code_file_op("delete", "../outside.txt"))

    def test_code_git_workflow(self):
        self.assertIn("Geçersiz argüman", codews.code_git("log", "--exec=bad"))
        self.assertIn("init", codews.code_git("log"))
        codews.code_edit("pkg/math_ops.py", "return a - b", "return a + b")
        self.assertIn("+        return a + b", codews.code_git("diff"))
        ckpt = codews.code_git("checkpoint", "before_break")
        self.assertIn("Checkpoint oluşturuldu: c1", ckpt)
        codews.code_edit("pkg/math_ops.py", "return a + b", "return 999")
        with mock.patch.object(codews, "CONFIRM", lambda k, t: True):
            rb = codews.code_git("rollback", "c1")
            self.assertIn("Geri alındı: c1", rb)
        self.assertIn("return a + b", (self.proj / "pkg" / "math_ops.py").read_text(encoding="utf-8"))

        # .friday_task.md commit'e dahil edilmemeli
        codews.code_task("Görev\n1. adim")
        codews.code_git("branch", "feat/add-fix")
        self.assertIn("feat/add-fix", codews.code_git("branch"))
        commit_out = codews.code_git("commit", "fix add bug")
        self.assertIn("fix add bug", commit_out)
        ls = subprocess.run(["git", "-C", str(self.proj), "ls-files"], capture_output=True, text=True).stdout
        self.assertNotIn(".friday_task.md", ls)
        self.assertNotIn(".friday_checkpoints.json", ls)

    def test_code_task_notes(self):
        codews.code_task("Özellik ekle\noku\nyaz\ntest")
        out = codews.code_task(done="1", note="math_ops incelendi")
        self.assertIn("Notlar:", out)
        self.assertIn("math_ops incelendi", out)
        self.assertIn("Sıradaki adım: 2. yaz", out)


class TestAutopilotAndCoder(unittest.TestCase, TempProjectMixin):
    def setUp(self):
        self.proj = self.make_project(git=True)
        codews.open_project(str(self.proj))
        self._saved_chat = f.chat_once
        self._saved_backend = f.BACKEND
        self._saved_model = f.MODEL
        self._saved_think = f.THINK
        self._saved_effort = f.EFFORT
        f.apply_effort("medium", persist=False)
        turn.CANCEL.clear()

    def tearDown(self):
        f.chat_once = self._saved_chat
        f.BACKEND = self._saved_backend
        f.MODEL = self._saved_model
        f.THINK = self._saved_think
        f.apply_effort(self._saved_effort, persist=False)
        turn.CANCEL.clear()
        self.cleanup_project()

    def test_autopilot_plan_edit_repair_pass(self):
        f.BACKEND = "llamacpp"
        f.MODEL = "test-35b"
        f.THINK = True
        calls = []
        replies = [
            {"role": "assistant", "content": "1. pkg/math_ops.py sembollerini incele\n2. Calculator.add düzelt\n3. Test et"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "code_edit", "arguments": {"file": "pkg/math_ops.py", "old": "return a - b", "new": "return a * b"}}}
            ]},
            {"role": "assistant", "content": "Düzelttim."},
            # Deterministik test başarısız oldu -> onarım turu 1/3 tetiklenir
            {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "code_edit", "arguments": {"file": "pkg/math_ops.py", "old": "return a * b", "new": "return a + b"}}}
            ]},
            {"role": "assistant", "content": "Toplama hatasını onardım, tüm testler geçiyor."},
        ]

        def fake_chat(model, messages, tools=None, think=None, on_text=None, slot=None):
            calls.append({"model": model, "think": think, "slot": slot, "tools": tools})
            return copy.deepcopy(replies.pop(0))

        f.chat_once = fake_chat
        with mock.patch.object(f, "UI_EMIT", lambda e: None):
            report = codeagent.run_autopilot("Toplama hatasını düzelt")
        self.assertIn("Durum: Başarılı (doğrulandı)", report)
        self.assertIn("Onarım turları: 1/3", report)
        self.assertIn("GEÇTİ", report)
        self.assertIn("Checkpoint: Checkpoint oluşturuldu", report)
        self.assertTrue(all(c["slot"] == f.SIDE_SLOT and c["think"] is True for c in calls))

    def test_autopilot_cancel_aborts_cleanly(self):
        replies = [
            {"role": "assistant", "content": "1. İlk adım\n2. İkinci adım"},
        ]

        def fake_chat(model, messages, tools=None, think=None, on_text=None, slot=None):
            if not replies:
                turn.CANCEL.set()
                return {"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "code_read", "arguments": {"file": "pkg/math_ops.py"}}}
                ]}
            return copy.deepcopy(replies.pop(0))

        f.chat_once = fake_chat
        with mock.patch.object(f, "UI_EMIT", lambda e: None):
            report = codeagent.run_autopilot("Bir iş")
        self.assertIn("Durum: Durduruldu (CANCEL)", report)

    def test_autopilot_stuck_loop_and_background(self):
        replies = [
            {"role": "assistant", "content": "1. Oku"},
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "code_read", "arguments": {"file": "pkg/math_ops.py"}}}]},
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "code_read", "arguments": {"file": "pkg/math_ops.py"}}}]},
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "code_read", "arguments": {"file": "pkg/math_ops.py"}}}]},
            {"role": "assistant", "content": "Döngüden çıktım."},
        ]
        seen_msgs = []

        def fake_chat(model, messages, tools=None, think=None, on_text=None, slot=None):
            seen_msgs.append(copy.deepcopy(messages))
            return copy.deepcopy(replies.pop(0))

        f.chat_once = fake_chat
        with mock.patch.object(f, "UI_EMIT", lambda e: None):
            codeagent.run_autopilot("Sadece oku")
        self.assertTrue(any("3 kez üst üste çağırdın" in m.get("content", "") for m in seen_msgs[-1] if m.get("role") == "tool"))

    def test_autopilot_readonly_and_background_mode(self):
        with mock.patch.object(codews, "CODE_DIR", self.proj):
            codews.open_project(str(self.proj))
        self.assertIn("salt okunur", codeagent.run_autopilot("değiştir"))
        codews.open_project(str(self.proj))

        done = threading.Event()
        f.BG_TASKS.clear()
        orig_finish = f._bg_finish

        def fake_finish(tid, res):
            orig_finish(tid, res)
            done.set()

        f.chat_once = lambda *a, **k: {"role": "assistant", "content": "1. İncele"} if not k.get("tools") else {"role": "assistant", "content": "Tamam."}
        with mock.patch.object(f, "_bg_finish", fake_finish), mock.patch.object(f, "announce", lambda *a: None), \
                mock.patch.object(f, "UI_EMIT", lambda e: None):
            msg = codeagent.run_autopilot("Analiz et", background=True)
            self.assertIn("arka planda başlatıldı", msg)
            self.assertTrue(done.wait(5))
            self.assertEqual(f.BG_TASKS[1]["status"], "bitti")

    def test_ask_coder_uses_local_thinking_model_and_project_files(self):
        f.BACKEND = "llamacpp"
        f.MODEL = "Qwen3.6-35B-A3B-Uncensored"
        f.THINK = True
        captured = {}

        def fake_chat(model, messages, tools=None, think=None, on_text=None, slot=None):
            captured.update(model=model, messages=messages, think=think, slot=slot)
            return {"role": "assistant", "content": "Çözüm burada."}

        f.chat_once = fake_chat
        res = f.ask_coder("Calculator.add neden yanlış?", files="pkg/math_ops.py")
        self.assertEqual(res, "Çözüm burada.")
        self.assertEqual(captured["model"], "Qwen3.6-35B-A3B-Uncensored")
        self.assertTrue(captured["think"])
        self.assertEqual(captured["slot"], f.SIDE_SLOT)
        user_prompt = captured["messages"][-1]["content"]
        self.assertIn("PROJE SEMBOL HARİTASI", user_prompt)
        self.assertIn("def add(self, a, b):", user_prompt)


class TestTurnAndHardenedVulns(unittest.TestCase, TempProjectMixin):
    def setUp(self):
        self.proj = self.make_project(git=False)
        self._saved = (f.chat_once, f.toolroute.MODE, f.MODEL, f.THINK, dict(f.TOOLS))
        f.toolroute.MODE = "0"
        f.THINK = False
        turn.CANCEL.clear()

    def tearDown(self):
        f.chat_once, f.toolroute.MODE, f.MODEL, f.THINK, tools = self._saved
        f.TOOLS.clear()
        f.TOOLS.update(tools)
        turn.CANCEL.clear()
        self.cleanup_project()

    def test_adaptive_code_max_steps_vs_normal(self):
        codews.open_project(str(self.proj))
        seen_tools = []

        def fake_chat(model, messages, tools=None, think=None, on_text=None, slot=None):
            seen_tools.append(tools is not None)
            if len(seen_tools) <= 18:
                return {"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "code_read", "arguments": {"file": "pkg/math_ops.py", "start": len(seen_tools), "end": len(seen_tools)}}}
                ]}
            return {"role": "assistant", "content": "Bitti Efendim."}

        f.chat_once = fake_chat
        with contextlib.redirect_stdout(io.StringIO()):
            reply = turn.respond("Projeyi incele", [{"role": "system", "content": "s"}])
        self.assertIn("Bitti Efendim", reply)
        self.assertTrue(all(seen_tools[:18]))

    def test_turn_stuck_loop_nudge_and_protected_tools(self):
        codews.open_project(str(self.proj))
        n = 0

        def fake_chat(model, messages, tools=None, think=None, on_text=None, slot=None):
            nonlocal n
            n += 1
            if n <= 3:
                return {"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "code_read", "arguments": {"file": "pkg/math_ops.py"}}}
                ]}
            return {"role": "assistant", "content": "Farklı deniyorum."}

        f.chat_once = fake_chat
        msgs = [{"role": "system", "content": "s"}]
        with contextlib.redirect_stdout(io.StringIO()):
            turn.respond("Oku", msgs)
        tool_contents = [m["content"] for m in msgs if m.get("role") == "tool"]
        self.assertTrue(any("3 kez üst üste çağırdın" in c for c in tool_contents))

        big_task = "Görev\n" + ("x" * 2000)
        fit_msgs = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "t1"},
            {"role": "tool", "tool_name": "code_task", "content": big_task},
            {"role": "tool", "tool_name": "run_shell", "content": "y" * 2000},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "t2"},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "t3"},
        ]
        turn.fit_context(fit_msgs, [], high=1800)
        self.assertIn(big_task, fit_msgs[2]["content"])

    def test_vuln_01_risky_regex_fixed(self):
        for cmd in ("& format d:", "& 'format.com' d:", "cmd /c format d:",
                    "Path('important.txt').unlink()", "p.unlink(missing_ok=True)", "Uninstall-Package foo"):
            self.assertTrue(f.RISKY.search(cmd), cmd)
        for safe in ("Get-Process | Format-List", "Get-ChildItem | Format-Table", "Start-Process notepad"):
            self.assertFalse(f.RISKY.search(safe), safe)

    def test_vuln_02_nan_inf_returns_validation_error(self):
        spec = {"type": "object", "properties": {"amount": {"type": "integer"}}}
        for bad in ("nan", "inf", "-inf", float("nan"), float("inf")):
            _, err = guard.validate("scroll_screen", {"amount": bad}, spec)
            self.assertIsNotNone(err)
            self.assertIn("geçersiz sayısal değer", err)
            _, status, raw = turn.call_tool("scroll_screen", {"amount": bad}, [])
            self.assertEqual(status, "fail")
            self.assertIn("Araç hatası", raw)
        _, vol_status, _ = turn.call_tool("set_volume", {"level": "nan"}, [])
        self.assertEqual(vol_status, "fail")

    def test_vuln_03_08_db_thread_safety_and_dedup(self):
        tmp_db_dir = tempfile.mkdtemp(prefix="friday_thread_db_")
        tmp_db_path = Path(tmp_db_dir) / "t.db"
        orig_db = f.DB
        f.DB = sqlite3.connect(tmp_db_path, check_same_thread=False)
        f.DB.execute("CREATE TABLE facts (id INTEGER PRIMARY KEY, ts TEXT, text TEXT, source TEXT)")
        f.DB.commit()
        try:
            self.assertEqual(f.remember("Kullanıcı kahveyi sade içer."), "Kaydedildi.")
            self.assertEqual(f.remember("kullanıcı kahveyi sade içer."), "Zaten kayıtlı.")

            errors = []

            def worker(idx):
                try:
                    for j in range(10):
                        f.remember(f"Test gerçeği iş {idx} adım {j}.")
                except Exception as e:
                    errors.append(e)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            cnt = f.DB.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
            self.assertEqual(cnt, 81)
        finally:
            f.DB.close()
            f.DB = orig_db
            shutil.rmtree(tmp_db_dir, ignore_errors=True)

    def test_vuln_05_07_10_12_turn_fixes(self):
        # VULN-05: yuvarlak ve düz ünlülü Türkçe fiiller
        for verb in ("oluşturdum", "kurdum", "durdurdum", "düzelttim", "güncelledim", "sildim", "yazdım"):
            self.assertIsNotNone(turn.ACTION_CLAIM.search(verb), verb)

        # VULN-07: salt okuma aracı action claim'i doğrulamaz
        f.TOOLS["read_file"] = lambda path="": "dosya içeriği"
        replies = [
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "read_file", "arguments": {"path": "a.py"}}}]},
            {"role": "assistant", "content": "Dosyayı sildim."},
            {"role": "assistant", "content": "Efendim, sadece okudum."},
        ]
        def read_claim_chat(model, messages, tools=None, think=None, on_text=None, slot=None):
            m = copy.deepcopy(replies.pop(0))
            if on_text and m.get("content"):
                on_text(m["content"])
            return m

        f.chat_once = read_claim_chat
        msgs = [{"role": "system", "content": "s"}]
        with contextlib.redirect_stdout(io.StringIO()):
            reply = turn.respond("Bak", msgs)
        self.assertIn("sadece okudum", reply)
        self.assertTrue(any(turn.CLAIM_RETRY in m["content"] or turn.CLAIM_FAILED in m["content"]
                            for m in msgs if m["role"] == "user"))

        # VULN-10: akışsız direkt metinde CANCEL kontrolü
        def cancel_chat(*a, **k):
            turn.CANCEL.set()
            return {"role": "assistant", "content": "Tamamlandı sanılan cevap"}

        f.chat_once = cancel_chat
        with self.assertRaises(turn.Stopped):
            turn.respond("İptal", [{"role": "system", "content": "s"}])
        turn.CANCEL.clear()

        # VULN-12: "Yardımcı olabilir miyim?" temizlenir
        self.assertEqual(turn.clean_reply("Hazır Efendim. Yardımcı olabilir miyim?"), "Hazır Efendim.")

    def test_vuln_06_history_closes_db_connections(self):
        tmp_dir = tempfile.mkdtemp(prefix="friday_hist_close_")
        dbp = Path(tmp_dir) / "hist.db"
        orig = history.DB_PATH
        history.DB_PATH = dbp
        try:
            history.save_routine("sabah", "1. mail oku")
            history.save_episode("Kodlama konuşuldu.")
            self.assertIn("sabah", history.list_routines())
            self.assertIn("mail oku", history.run_routine("sabah"))
            self.assertIn("Kodlama", history.search_history("Kodlama"))
            # Windows'ta açık bağlantı kalsaydı WinError 32 verirdi
            dbp.unlink()
            self.assertFalse(dbp.exists())
        finally:
            history.DB_PATH = orig
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test_vuln_09_desktop_failsafe_only_on_input_tools(self):
        with mock.patch("pyautogui.position", return_value=(0, 0)), \
                mock.patch.object(desktop, "_spotify_title", return_value=""):
            out = desktop.now_playing()
            self.assertNotIn("Acil durdurma", out)
            click_out = desktop.click("Kaydet")
            self.assertIn("Acil durdurma", click_out)

    def test_vuln_11_no_orphaned_friday_db(self):
        self.assertFalse((BASE / "friday.db").exists())


class TestStarkHudTelemetry(unittest.TestCase):
    def test_ui_emit_telemetry_caches_dedups_and_replays_to_sse(self):
        ui.start(ports=range(8791, 8799))
        try:
            payload = {"gpu_temp": 54, "vram_used": 7000, "vram_total": 8188,
                       "ram_pct": 65, "model": "Qwen3.6-35B-A3B", "ctx": 128, "project": "friday"}
            ui.emit({"type": "telemetry", **payload})
            self.assertEqual(ui._now["telemetry"], payload)

            # Açılan SSE istemcisi ilk olaylar arasında önbellekteki telemetry'yi almalı
            conn = http.client.HTTPConnection("127.0.0.1", ui._port, timeout=3)
            try:
                conn.request("GET", f"/api/events?t={ui._token}",
                             headers={"Host": f"127.0.0.1:{ui._port}"})
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                seen = []
                for _ in range(10):
                    line = resp.fp.readline().decode("utf-8", "replace")
                    if line.startswith("data: "):
                        seen.append(json.loads(line[6:]))
                        if seen[-1].get("type") == "telemetry":
                            break
                tel_events = [e for e in seen if e.get("type") == "telemetry"]
                self.assertEqual(len(tel_events), 1)
                self.assertEqual(tel_events[0]["ctx"], 128)
                self.assertEqual(tel_events[0]["project"], "friday")

                # Aynı telemetry tekrar emit edilirse istemci kuyruğuna yinelenen olay gitmemeli
                with ui._lock:
                    q = next(iter(ui._clients))
                    while not q.empty():
                        q.get_nowait()
                ui.emit({"type": "telemetry", **payload})
                self.assertTrue(q.empty())

                # Değişince yeni olay yayınlanmalı
                ui.emit({"type": "telemetry", **{**payload, "ram_pct": 70}})
                self.assertFalse(q.empty())
                self.assertEqual(ui._now["telemetry"]["ram_pct"], 70)
            finally:
                conn.close()
        finally:
            ui.stop()

    def test_uibridge_telemetry_without_gpu_or_with_failing_smi(self):
        orig_stats = dict(f.STATS)
        orig_root = codews.STATE.get("root")
        f.STATS["predicted_per_second"] = 16.4
        codews.STATE["root"] = Path(tempfile.gettempdir())
        try:
            with mock.patch.object(uibridge, "_nvml_gpu", return_value=None), \
                    mock.patch.object(uibridge, "_NVIDIA_SMI", None):
                t1 = uibridge.ui_telemetry()
            with mock.patch.object(uibridge, "_nvml_gpu", return_value=None), \
                    mock.patch.object(uibridge, "_NVIDIA_SMI", "nvidia-smi"), \
                    mock.patch.object(uibridge.subprocess, "run", side_effect=OSError("no smi")):
                t2 = uibridge.ui_telemetry()
            for t in (t1, t2):
                self.assertIn("ram_pct", t)
                self.assertEqual(t["ctx"], f.CTX // 1024)
                self.assertEqual(t["tps"], 16.4)
                self.assertEqual(t["project"], Path(tempfile.gettempdir()).name)
                self.assertTrue(t["model"])
                self.assertNotIn("gpu_temp", t)
        finally:
            f.STATS.clear()
            f.STATS.update(orig_stats)
            codews.STATE["root"] = orig_root

    def test_hud_html_contracts_offline_and_js_syntax(self):
        html = (BASE / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"<script[^>]+src=['\"]?https?://", html, re.I))
        self.assertIsNone(re.search(r"<link[^>]+href=['\"]?https?://", html, re.I))
        required_ids = (
            "orb", "orbAnchor", "status", "statusText", "presence", "conn", "connLabel",
            "panelBtn", "panelPill", "panel", "pResize", "pKind", "pTitle", "pTag",
            "pCopy", "pDl", "pClose", "pTabs", "pBody", "innerBtn", "inner",
            "overhearBtn", "innerBrief", "innerProps", "innerFactsBox", "innerFacts",
            "innerLog", "toasts", "announcer", "probe", "scroller", "cards", "thread",
            "dock", "jump", "cstrip", "composer", "input", "micBtn", "stopBtn", "sendBtn",
            "hudTelemetry", "hudClock", "themeBtn",
        )
        for dom_id in required_ids:
            self.assertIn(f'id="{dom_id}"', html, dom_id)

        m = re.search(r"(?s)<script>\s*(.*?)\s*</script>", html)
        self.assertIsNotNone(m)
        node = shutil.which("node")
        if node:
            with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
                tf.write(m.group(1))
                js_path = tf.name
            try:
                res = subprocess.run([node, "--check", js_path], capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(res.returncode, 0, res.stderr)
            finally:
                os.unlink(js_path)


class TestHudCommandCenter(unittest.TestCase):
    def _post_action(self, port, body, headers=None, token=None):
        h = {"Host": f"127.0.0.1:{port}"}
        if token is not False:
            h["X-Friday-Token"] = ui._token if token is None else token
        if isinstance(body, (dict, list)):
            raw = json.dumps(body).encode("utf-8")
            h["Content-Type"] = "application/json"
        else:
            raw = body
        if headers:
            h.update(headers)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("POST", "/api/action", body=raw, headers=h)
            r = conn.getresponse()
            data = json.loads(r.read().decode("utf-8"))
            return r.status, data
        finally:
            conn.close()

    def test_api_action_security_and_session_gate(self):
        ui.handlers.clear()
        ui.start(ports=[0])
        try:
            # 403 on missing/invalid token or foreign Origin
            st, _ = self._post_action(ui._port, {"action": "pc_volume_get"}, token=False)
            self.assertEqual(st, 403)
            st, _ = self._post_action(ui._port, {"action": "pc_volume_get"}, token="wrong")
            self.assertEqual(st, 403)
            st, _ = self._post_action(ui._port, {"action": "pc_volume_get"},
                                     headers={"Origin": "http://evil.example"})
            self.assertEqual(st, 403)

            # 400 on invalid payloads
            self.assertEqual(self._post_action(ui._port, b"{bad")[0], 400)
            self.assertEqual(self._post_action(ui._port, [1])[0], 400)
            self.assertEqual(self._post_action(ui._port, {"action": "   "})[0], 400)
            self.assertEqual(self._post_action(ui._port, {"action": "media", "args": "nope"})[0], 400)

            # 503 before handler is registered
            self.assertEqual(self._post_action(ui._port, {"action": "media", "args": {"key": "next"}})[0], 503)

            # Session.ui_action enforces keyboard_allowed
            sess = f.Session([{"role": "system", "content": "s"}])
            ui.handlers["action"] = sess.ui_action
            with mock.patch.object(f, "keyboard_allowed", return_value=False):
                st, data = self._post_action(ui._port, {"action": "pc_volume_get"})
                self.assertEqual(st, 403)
                self.assertFalse(data["ok"])
                self.assertEqual(data["error"], f.KEYBOARD_REFUSED)

            with mock.patch.object(f, "keyboard_allowed", return_value=True), \
                    mock.patch.object(desktop, "media", return_value="Önce: A | Şimdi: B"), \
                    mock.patch.object(desktop, "_spotify_title", return_value="Artist - Song"), \
                    mock.patch.object(uibridge, "_pc_volume_get", return_value={"level": 55, "muted": False}):
                st, data = self._post_action(ui._port, {"action": "media", "args": {"key": "next"}})
                self.assertEqual(st, 200)
                self.assertTrue(data["ok"])
                self.assertEqual(data["data"]["track"], "Artist - Song")
                self.assertEqual(data["data"]["volume"]["level"], 55)
        finally:
            ui.handlers.clear()
            ui.stop()

    def test_ui_action_media_volume_and_spotify(self):
        # Bad media key & nan volume rejected cleanly
        bad_m = uibridge.ui_action("media", {"key": "rm_rf"})
        self.assertFalse(bad_m["ok"])
        self.assertEqual(bad_m["status"], 400)

        bad_v = uibridge.ui_action("pc_volume_set", {"level": "nan"})
        self.assertFalse(bad_v["ok"])
        self.assertEqual(bad_v["status"], 400)

        with mock.patch.object(desktop, "set_volume", return_value="Ses seviyesi şimdi %100") as sv:
            res = uibridge.ui_action("pc_volume_set", {"level": 999})
            sv.assert_called_once_with("100")
            self.assertTrue(res["ok"])
            self.assertEqual(res["data"]["level"], 100)

        fake_tok = mock.Mock()
        fake_tok.exists.return_value = True
        with mock.patch.object(spotify, "TOKEN_FILE", fake_tok), \
                mock.patch.object(spotify, "_api", return_value={
                    "items": [{"id": "p1", "name": "Stark Mix", "tracks": {"total": 22}, "owner": {"display_name": "Tony"}}]
                }), \
                mock.patch.object(spotify, "spotify_play", return_value="Çalma listesi çalıyor: Stark Mix"):
            pls = uibridge.ui_action("spotify_playlists", {})
            self.assertTrue(pls["ok"])
            self.assertEqual(pls["data"]["items"], [{"id": "p1", "name": "Stark Mix", "tracks": 22, "owner": "Tony"}])
            play = uibridge.ui_action("spotify_play", {"query": "Stark Mix", "kind": "playlist", "shuffle": True})
            self.assertTrue(play["ok"])

    def test_ui_action_gmail_list_and_open_quiet_mode(self):
        fake_tok = mock.Mock()
        fake_tok.exists.return_value = True
        observed_quiet = []
        raw_body = base64.urlsafe_b64encode("Merhaba,\n\nMail gövdesi <b>güvenli</b>.".encode("utf-8")).decode("ascii")

        def fake_api(method, path, **kw):
            observed_quiet.append(getattr(gmail.QUIET, "on", False))
            if path.endswith("/messages"):
                return {"messages": [{"id": "msg_001"}], "resultSizeEstimate": 1}
            if path.endswith("/msg_001") and kw.get("format") == "metadata":
                return {
                    "id": "msg_001", "labelIds": ["INBOX", "UNREAD"], "snippet": "Kısa özet &amp; test",
                    "payload": {"headers": [
                        {"name": "From", "value": '"Ali Veli" <ali@example.com>'},
                        {"name": "Subject", "value": "Proje Güncellemesi"},
                        {"name": "Date", "value": "Mon, 24 Nov 2026 09:00:00"},
                    ]},
                }
            return {
                "id": "msg_001", "labelIds": ["INBOX", "UNREAD"],
                "payload": {
                    "headers": [
                        {"name": "From", "value": "Ali Veli <ali@example.com>"},
                        {"name": "To", "value": "me@example.com"},
                        {"name": "Date", "value": "Mon, 24 Nov 2026 09:00:00"},
                        {"name": "Subject", "value": "Proje Güncellemesi"},
                    ],
                    "mimeType": "text/plain",
                    "body": {"data": raw_body},
                },
            }

        gmail.QUIET.on = False
        try:
            with mock.patch.object(gmail, "TOKEN_FILE", fake_tok), \
                    mock.patch.object(gmail, "_api", side_effect=fake_api):
                res = uibridge.ui_action("mail_list", {"query": "is:unread", "count": 5})
                self.assertTrue(res["ok"])
                items = res["data"]["items"]
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["from"], "Ali Veli")
                self.assertTrue(items[0]["unread"])
                self.assertEqual(items[0]["snippet"], "Kısa özet & test")

                self.assertFalse(uibridge.ui_action("mail_open", {"id": "../etc/passwd"})["ok"])
                opened = uibridge.ui_action("mail_open", {"id": "msg_001"})
                self.assertTrue(opened["ok"])
                self.assertEqual(opened["data"]["subject"], "Proje Güncellemesi")
                self.assertIn("Mail gövdesi", opened["data"]["body"])
            self.assertTrue(all(observed_quiet) and len(observed_quiet) >= 3)
            self.assertFalse(gmail.QUIET.on)
        finally:
            gmail.QUIET.on = False

    def test_ui_action_reminders_phone_pc_and_code(self):
        tmp_dir = tempfile.mkdtemp(prefix="friday_hud_rem_")
        dbp = Path(tmp_dir) / "rem.db"
        orig_db = reminders.DB_PATH
        orig_root = codews.STATE.get("root")
        reminders.DB_PATH = dbp
        try:
            add = uibridge.ui_action("reminder_add", {"when": "30 dk", "text": "Su iç"})
            self.assertTrue(add["ok"])
            lst = uibridge.ui_action("reminders_list", {})
            self.assertEqual(len(lst["data"]["items"]), 1)
            rid = lst["data"]["items"][0]["id"]
            self.assertEqual(lst["data"]["items"][0]["text"], "Su iç")
            can = uibridge.ui_action("reminder_cancel", {"id": rid})
            self.assertTrue(can["ok"])
            self.assertEqual(uibridge.ui_action("reminders_list", {})["data"]["items"], [])

            # Phone allowlist & lock confirmation
            self.assertEqual(uibridge.ui_action("phone_do", {"sub": "wipe_device"})["status"], 400)
            with mock.patch.object(bridge, "phone_do", return_value="Fener açıldı."):
                self.assertTrue(uibridge.ui_action("phone_do", {"sub": "flashlight", "arg": "on"})["ok"])

            self.assertEqual(uibridge.ui_action("lock_pc", {})["status"], 400)
            with mock.patch.object(f, "lock_workstation") as lw:
                self.assertTrue(uibridge.ui_action("lock_pc", {"confirmed": True})["ok"])
                lw.assert_called_once()

            # Code workspace actions
            (Path(tmp_dir) / "sample.py").write_text("def hello():\n    return 'ok'\n", encoding="utf-8")
            with mock.patch.object(codews, "HOME", Path(tmp_dir).resolve()):
                self.assertFalse(uibridge.ui_action("code_open", {"path": str(Path(tmp_dir) / "missing_xyz")})["ok"])
                co = uibridge.ui_action("code_open", {"path": tmp_dir})
                self.assertTrue(co["ok"])
                cs = uibridge.ui_action("code_symbols", {})
                self.assertTrue(cs["ok"])
                self.assertIn("hello", cs["data"]["text"])
                self.assertEqual(uibridge.ui_action("code_git", {"sub": "push"})["status"], 400)
                self.assertEqual(uibridge.ui_action("nonexistent_action", {})["status"], 400)
        finally:
            reminders.DB_PATH = orig_db
            codews.STATE["root"] = orig_root
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test_hud_command_center_dom_elements(self):
        html = (BASE / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn("/api/action", html)
        for cid in ("qbar", "qPrev", "qPlay", "qNext", "qVol", "qMailBtn", "qMailBadge",
                    "hubBtn", "hub", "hubTabs", "hubMailList", "hubMailView", "hubMailBody",
                    "hubPlaylists", "hubCalList", "hubRemList", "hubPhoneOut", "hubBright",
                    "hubLockBtn", "hubCodeRoot", "hubCodeOut"):
            self.assertIn(f'id="{cid}"', html, cid)


class TestPerformanceAndMemoryOptimization(unittest.TestCase):
    def test_llama_args_memory_and_priority_flags(self):
        orig_auto_sleep = f.AUTO_SLEEP
        orig_args = list(f.LLAMA_ARGS)
        orig_mode = f.PERF_MODE
        orig_ctx = f.CTX
        try:
            f.apply_auto_sleep(True, persist=False)
            a = f.LLAMA_ARGS
            self.assertIn("--prio", a)
            self.assertEqual(a[a.index("--prio") + 1], "0")
            self.assertIn("--poll", a)
            self.assertEqual(a[a.index("--poll") + 1], "0")
            self.assertIn("--no-reasoning-preserve", a)
            self.assertNotIn("--no-cache-idle-slots", a)
            self.assertIn("--sleep-idle-seconds", a)
            self.assertEqual(a[a.index("-c") + 1], str(f.LLAMA_CTX))
            self.assertEqual(a[a.index("-ctk") + 1], f.LLAMA_KV)
            self.assertEqual(a[a.index("-ctv") + 1], f.LLAMA_KV)
        finally:
            f.AUTO_SLEEP = orig_auto_sleep
            f.apply_perf_mode(orig_mode, persist=False)
            f.LLAMA_ARGS = orig_args
            f.CTX = orig_ctx

    def test_perf_mode_switching_and_persistence(self):
        orig_mode = f.PERF_MODE
        orig_ctx = f.CTX
        tmp_dir = tempfile.mkdtemp(prefix="friday_perf_test_")
        tmp_pf = Path(tmp_dir) / "perf_mode.json"
        try:
            with mock.patch.object(f, "PERF_FILE", tmp_pf):
                with self.assertRaises(ValueError):
                    f.apply_perf_mode("turbo_gecersiz")
                info_h = f.apply_perf_mode("hafif", persist=True)
                self.assertEqual(info_h["mode"], "hafif")
                self.assertEqual(f.LLAMA_CTX, 32768)
                self.assertIn("--no-repack", f.LLAMA_ARGS)
                self.assertEqual(json.loads(tmp_pf.read_text(encoding="utf-8"))["mode"], "hafif")

                info_z = f.apply_perf_mode("zirve", persist=True)
                self.assertEqual(info_z["mode"], "zirve")
                self.assertEqual(f.LLAMA_CTX, 131072)
                self.assertNotIn("--no-repack", f.LLAMA_ARGS)
                self.assertEqual(f.LLAMA_ARGS[f.LLAMA_ARGS.index("-c") + 1], "131072")
        finally:
            f.apply_perf_mode(orig_mode, persist=False, _respect_env=True)
            f.CTX = orig_ctx
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test_ui_action_brain_unload_and_perf_mode(self):
        orig_backend = f.BACKEND
        orig_mode = f.PERF_MODE
        orig_ctx = f.CTX
        tmp_dir = tempfile.mkdtemp(prefix="friday_ui_perf_")
        tmp_pf = Path(tmp_dir) / "perf_mode.json"
        try:
            f.BACKEND = "llamacpp"
            with mock.patch.object(f, "PERF_FILE", tmp_pf):
                with mock.patch.object(f, "llama_up", return_value=True), \
                        mock.patch.object(f, "ram_percent", return_value=77):
                    st = uibridge.ui_action("brain_status", {})
                    self.assertTrue(st["ok"])
                    self.assertTrue(st["data"]["running"])
                    self.assertEqual(st["data"]["ram_pct"], 77)

                with mock.patch.object(f, "TURN_LOCK", mock.Mock(locked=lambda: True)):
                    busy = uibridge.ui_action("brain_unload", {})
                    self.assertFalse(busy["ok"])
                    self.assertEqual(busy["status"], 409)

                with mock.patch.object(f, "stop_brain", return_value=True) as sb, \
                        mock.patch.object(f, "ram_percent", return_value=54):
                    ok = uibridge.ui_action("brain_unload", {})
                    self.assertTrue(ok["ok"])
                    self.assertFalse(ok["data"]["running"])
                    sb.assert_called_once()

                bad = uibridge.ui_action("perf_mode", {"mode": "yok"})
                self.assertFalse(bad["ok"])
                self.assertEqual(bad["status"], 400)

                with mock.patch.object(f, "llama_up", return_value=True), \
                        mock.patch.object(f, "stop_brain", return_value=True) as sb:
                    pm = uibridge.ui_action("perf_mode", {"mode": "hafif"})
                    self.assertTrue(pm["ok"])
                    self.assertEqual(pm["data"]["mode"], "hafif")
                    self.assertEqual(f.CTX, 32768)
                    sb.assert_called_once()
        finally:
            f.BACKEND = orig_backend
            f.apply_perf_mode(orig_mode, persist=False, _respect_env=True)
            f.CTX = orig_ctx
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test_chat_llama_auto_wakes_when_down(self):
        fake_resp = contextlib.nullcontext(
            io.BytesIO(json.dumps({"choices": [{"message": {"content": "Uyandım Efendim."}}]}).encode("utf-8"))
        )
        with mock.patch.object(f, "llama_up", side_effect=[False, False]), \
                mock.patch.object(f, "start_brain") as sb, \
                mock.patch.object(f, "_open_retry", return_value=fake_resp):
            msg = f.chat_llama([{"role": "user", "content": "Merhaba"}])
        sb.assert_called_once()
        self.assertEqual(msg["content"], "Uyandım Efendim.")

    def test_idle_ram_busy_guard(self):
        loads = [95, 45]

        def fake_gms(ptr):
            ptr._obj.dwMemoryLoad = loads.pop(0)
            return 1

        fake_kernel = mock.Mock(GlobalMemoryStatusEx=mock.Mock(side_effect=fake_gms))
        fake_windll = mock.Mock(kernel32=fake_kernel)
        with mock.patch.object(idle.ctypes, "windll", fake_windll, create=True), \
                mock.patch.object(idle.subprocess, "run", side_effect=AssertionError("no subprocess")):
            self.assertTrue(idle.ram_busy())
            self.assertFalse(idle.ram_busy())

    def test_hud_zero_backdrop_filter_and_perf_controls(self):
        html = (BASE / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("backdrop-filter", html.lower())
        for token in ('id="hubSleepBrainBtn"', 'id="hubBrainBadge"', 'id="hubBrainMeta"',
                      'id="hubCamResetBtn"',
                      'data-perfmode="hafif"', 'data-perfmode="dengeli"', 'data-perfmode="zirve"'):
            self.assertIn(token, html, token)

    def test_camera_reset_action_and_corrupted_snapshot_guard(self):
        import face
        import numpy as np

        reset_called = []

        class StubWatcher:
            available = True

            def snapshot(self):
                rng = np.random.default_rng(11)
                return rng.integers(0, 256, size=(480, 640, 3), dtype=np.uint8)

            def reset_camera(self):
                reset_called.append(True)

        orig_face = f.face
        orig_watcher = f.LIVE.get("watcher")
        f.face = face
        f.LIVE["watcher"] = StubWatcher()
        try:
            out = f.look_at_camera("Ne görüyorsun?")
            self.assertIn("karıncalı", out)
            self.assertEqual(len(reset_called), 1)
            res = uibridge.ui_action("camera_reset", {})
            self.assertTrue(res["ok"])
            self.assertEqual(len(reset_called), 2)
        finally:
            f.face = orig_face
            f.LIVE["watcher"] = orig_watcher


class TestEffortModes(unittest.TestCase, TempProjectMixin):
    def setUp(self):
        self.proj = self.make_project(git=True)
        codews.open_project(str(self.proj))
        self._tmp_pf_dir = tempfile.mkdtemp(prefix="friday_effort_pf_")
        self._tmp_pf = Path(self._tmp_pf_dir) / "perf_mode.json"
        self._orig_pf = f.PERF_FILE
        self._orig_effort = f.EFFORT
        self._orig_mode = f.PERF_MODE
        self._orig_ctx = f.CTX
        self._orig_think = f.THINK
        self._orig_chat = f.chat_once
        self._orig_backend = f.BACKEND
        self._orig_model = f.MODEL
        self._orig_route = f.toolroute.MODE
        self._orig_last_msg = f.last_user_message
        self._orig_sticky = f.mouse_sticky
        f.PERF_FILE = self._tmp_pf
        turn.CANCEL.clear()

    def tearDown(self):
        f.PERF_FILE = self._orig_pf
        f.apply_effort(self._orig_effort, persist=False)
        f.apply_perf_mode(self._orig_mode, persist=False, _respect_env=True)
        f.CTX = self._orig_ctx
        f.THINK = self._orig_think
        f.chat_once = self._orig_chat
        f.BACKEND = self._orig_backend
        f.MODEL = self._orig_model
        f.toolroute.MODE = self._orig_route
        f.last_user_message = self._orig_last_msg
        f.mouse_sticky = self._orig_sticky
        turn.CANCEL.clear()
        shutil.rmtree(self._tmp_pf_dir, ignore_errors=True)
        self.cleanup_project()

    def test_effort_levels_persistence_and_preserves_perf_mode(self):
        with self.assertRaises(ValueError):
            f.apply_effort("impossible_level")

        for level in ("low", "medium", "high", "xhigh", "ultra"):
            info = f.apply_effort(level, persist=True)
            self.assertEqual(info["level"], level)
            self.assertEqual(f.EFFORT, level)
            saved = json.loads(self._tmp_pf.read_text(encoding="utf-8"))
            self.assertEqual(saved["effort"], level)

        f.apply_perf_mode("hafif", persist=True)
        f.apply_effort("xhigh", persist=True)
        f.apply_perf_mode("zirve", persist=True)
        saved = json.loads(self._tmp_pf.read_text(encoding="utf-8"))
        self.assertEqual(saved["mode"], "zirve")
        self.assertEqual(saved["effort"], "xhigh")

    def test_turn_respond_effort_think_hints_and_uibridge(self):
        f.THINK = True
        f.toolroute.MODE = "0"
        calls = []

        def fake_chat(model, messages, tools=None, think=None, on_text=None, slot=None):
            calls.append({
                "think": think,
                "slot": slot,
                "system": messages[0]["content"],
                "user": messages[-1]["content"],
            })
            return {"role": "assistant", "content": "Hazır Efendim."}

        f.chat_once = fake_chat
        with mock.patch.object(turn.longmem, "note_user", return_value=None), \
                mock.patch.object(turn.longmem, "guard_reply", return_value=""), \
                mock.patch.object(f, "UI_EMIT", lambda e: None), \
                contextlib.redirect_stdout(io.StringIO()):
            # low: think=False even for thinking-keyword message, no hint
            f.apply_effort("low", persist=False)
            turn.respond("Kodu analiz et ve adım adım planla lütfen", [{"role": "system", "content": "SYS"}])
            self.assertIs(calls[-1]["think"], False)
            self.assertNotIn("[Efor:", calls[-1]["user"])

            # medium: heuristic (False on simple, True on thinking-keyword), no hint
            f.apply_effort("medium", persist=False)
            turn.respond("Merhaba nasılsın", [{"role": "system", "content": "SYS"}])
            self.assertIs(calls[-1]["think"], False)
            self.assertNotIn("[Efor:", calls[-1]["user"])
            turn.respond("Kodu analiz et ve adım adım planla lütfen", [{"role": "system", "content": "SYS"}])
            self.assertIs(calls[-1]["think"], True)
            self.assertNotIn("[Efor:", calls[-1]["user"])

            # high: think=True on simple, no hint
            f.apply_effort("high", persist=False)
            turn.respond("Merhaba", [{"role": "system", "content": "SYS"}])
            self.assertIs(calls[-1]["think"], True)
            self.assertNotIn("[Efor:", calls[-1]["user"])

            # xhigh / ultra: think=True AND [Efor: ...] hint for owner, SYSTEM preserved
            for lv in ("xhigh", "ultra"):
                f.apply_effort(lv, persist=False)
                turn.respond("Merhaba", [{"role": "system", "content": "SYS"}])
                self.assertIs(calls[-1]["think"], True)
                self.assertIn("[Efor:", calls[-1]["user"])
                self.assertEqual(calls[-1]["system"], "SYS")

            # guest person: [Efor: ...] hint must NOT be injected
            guest = {"pid": "guest_1", "name": "Ali", "address": "Ali Bey", "level": 1}
            f.apply_effort("ultra", persist=False)
            turn.respond("Merhaba", [{"role": "system", "content": "SYS"}], person=guest)
            self.assertIs(calls[-1]["think"], True)
            self.assertNotIn("[Efor:", calls[-1]["user"])

        # uibridge effort_get, effort_set, and telemetry
        g = uibridge.ui_action("effort_get", {})
        self.assertTrue(g["ok"])
        self.assertEqual(g["data"]["level"], "ultra")
        self.assertEqual([x["id"] for x in g["data"]["levels"]], ["low", "medium", "high", "xhigh", "ultra"])

        bad = uibridge.ui_action("effort_set", {"level": "invalid"})
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["status"], 400)

        f.apply_effort("low", persist=False)
        s = uibridge.ui_action("effort_set", {"level": "ultra"})
        self.assertTrue(s["ok"])
        self.assertEqual(s["data"]["level"], "ultra")
        self.assertEqual(json.loads(self._tmp_pf.read_text(encoding="utf-8"))["effort"], "ultra")
        with mock.patch.object(uibridge, "_nvml_gpu", return_value=None), \
                mock.patch.object(uibridge, "_NVIDIA_SMI", None):
            self.assertEqual(uibridge.ui_telemetry()["effort"], "ultra")

    def test_autopilot_respects_effort_defaults(self):
        f.BACKEND = "llamacpp"
        f.MODEL = "test-35b"
        f.THINK = True
        calls = []

        def fake_chat(model, messages, tools=None, think=None, on_text=None, slot=None):
            calls.append({"think": think, "tools": tools is not None})
            if tools is None:
                return {"role": "assistant", "content": "1. İncele\n2. Özetle"}
            return {"role": "assistant", "content": "Tamamlandı."}

        f.chat_once = fake_chat
        with mock.patch.object(f, "UI_EMIT", lambda e: None):
            f.apply_effort("low", persist=False)
            low_report = codeagent.run_autopilot("Projeyi incele")
            self.assertTrue(calls and all(c["think"] is False for c in calls))
            self.assertIn("Adımlar: 0/15 | Onarım turları: 0/1", low_report)

            calls.clear()
            f.apply_effort("ultra", persist=False)
            ultra_report = codeagent.run_autopilot("Projeyi incele")
            self.assertTrue(calls and all(c["think"] is True for c in calls))
            self.assertIn("Adımlar: 0/70 | Onarım turları: 0/6", ultra_report)

    def test_code_mode_toggle_persistence_and_stable_route_specs(self):
        orig_cm = f.CODE_MODE
        orig_root = codews.STATE.get("root")
        try:
            f.apply_perf_mode("hafif", persist=True)
            f.apply_effort("low", persist=True)
            res_on = uibridge.ui_action("code_mode_set", {"enabled": True})
            self.assertTrue(res_on["ok"])
            self.assertTrue(f.CODE_MODE)
            saved = json.loads(self._tmp_pf.read_text(encoding="utf-8"))
            self.assertEqual(saved["mode"], "hafif")
            self.assertEqual(saved["effort"], "low")
            self.assertIs(saved["code_mode"], True)

            bad = uibridge.ui_action("code_mode_set", {"enabled": "evet"})
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["status"], 400)

            with mock.patch.object(uibridge, "_nvml_gpu", return_value=None), \
                    mock.patch.object(uibridge, "_NVIDIA_SMI", None):
                self.assertIs(uibridge.ui_telemetry()["code_mode"], True)
            self.assertIs(uibridge.ui_action("effort_get", {})["data"]["code_mode"], True)

            # CODE_MODE=False ve açık proje yokken "test"/"hata" gibi kelimeler code araçlarını enjekte edip KV önbelleği bozmaz
            codews.STATE["root"] = None
            f.toolroute.MODE = "sticky"
            f.apply_code_mode(False, persist=True)
            base_names = [s["function"]["name"] for s in f.route_specs("nasılsın friday", [], f.ALL_TOOL_SPECS)]
            test_names = [s["function"]["name"] for s in f.route_specs("gerek yok test etmeni test ettim ben", [], f.ALL_TOOL_SPECS)]
            self.assertEqual(test_names, base_names)
            for code_tool in ("code_edit", "code_patch", "run_tests", "open_project"):
                self.assertNotIn(code_tool, test_names)

            # CODE_MODE=True iken "merhaba" turunda bile code araçları sabit önekte kalır
            f.apply_code_mode(True, persist=False)
            code_on_names = [s["function"]["name"] for s in f.route_specs("merhaba", [], f.ALL_TOOL_SPECS)]
            for code_tool in ("code_edit", "run_tests", "open_project"):
                self.assertIn(code_tool, code_on_names)
        finally:
            f.apply_code_mode(orig_cm, persist=False)
            codews.STATE["root"] = orig_root


class TestResumableConversations(unittest.TestCase):
    def setUp(self):
        self._tmp_dir = tempfile.mkdtemp(prefix="friday_chats_test_")
        self._orig_db_path = history.DB_PATH
        self._orig_db = f.DB
        self._orig_live_sess = f.LIVE.get("session")
        self._orig_set_history = f.UI_SET_HISTORY
        self._orig_set_chat = getattr(f, "UI_SET_CHAT", None)
        self._orig_emit = f.UI_EMIT
        self._orig_chat = f.chat_once
        self._orig_think = f.THINK
        self._orig_route = f.toolroute.MODE
        self._orig_last_msg = f.last_user_message
        self._orig_sticky = f.mouse_sticky

    def tearDown(self):
        history.DB_PATH = self._orig_db_path
        if f.DB is not self._orig_db:
            try:
                f.DB.close()
            except Exception:
                pass
        f.DB = self._orig_db
        if self._orig_live_sess is None:
            f.LIVE.pop("session", None)
        else:
            f.LIVE["session"] = self._orig_live_sess
        f.UI_SET_HISTORY = self._orig_set_history
        if self._orig_set_chat is not None:
            f.UI_SET_CHAT = self._orig_set_chat
        f.UI_EMIT = self._orig_emit
        f.chat_once = self._orig_chat
        f.THINK = self._orig_think
        f.toolroute.MODE = self._orig_route
        f.last_user_message = self._orig_last_msg
        f.mouse_sticky = self._orig_sticky
        shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def test_legacy_log_backfill_creates_distinct_chats(self):
        dbp = Path(self._tmp_dir) / "legacy.db"
        db = sqlite3.connect(dbp)
        try:
            db.execute("CREATE TABLE log (id INTEGER PRIMARY KEY, ts TEXT, role TEXT, text TEXT, rating INTEGER)")
            rows = [
                ("2026-11-20T10:00:00", "assistant", "Önceki sistem mesajı"),
                ("2026-11-20T10:01:00", "user", "İlk eski sohbet kullanıcı sorusu"),
                ("2026-11-20T10:02:00", "assistant", "İlk eski sohbet cevabı"),
                ("2026-11-20T12:00:00", "user", "İkinci eski sohbet başlığı burada"),
                ("2026-11-20T12:01:00", "assistant", "İkinci eski sohbet cevabı"),
            ]
            db.executemany("INSERT INTO log (ts, role, text) VALUES (?, ?, ?)", rows)
            db.commit()

            backfilled = history.ensure_chats(db)
            self.assertEqual(backfilled, 2)
            cols = {r[1] for r in db.execute("PRAGMA table_info(log)").fetchall()}
            self.assertIn("chat_id", cols)

            chats = db.execute("SELECT id, title FROM chats ORDER BY created_ts ASC").fetchall()
            self.assertEqual(len(chats), 2)
            self.assertEqual(chats[0][1], "İlk eski sohbet kullanıcı sorusu")
            self.assertEqual(chats[1][1], "İkinci eski sohbet başlığı burada")
            log_cids = [r[0] for r in db.execute("SELECT chat_id FROM log ORDER BY id ASC").fetchall()]
            self.assertEqual(log_cids[:3], [chats[0][0]] * 3)
            self.assertEqual(log_cids[3:], [chats[1][0]] * 2)
        finally:
            db.close()

    def test_session_lazy_chat_actions_fts_and_409_lock(self):
        dbp = Path(self._tmp_dir) / "session_chats.db"
        history.DB_PATH = dbp
        db = history._db()
        db.execute("CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, ts TEXT, text TEXT, source TEXT)")
        db.commit()
        history.ensure_chats(db)
        f.DB = db
        f.THINK = False
        f.toolroute.MODE = "0"

        set_hist_calls = []
        set_chat_calls = []
        emitted = []
        f.UI_SET_HISTORY = lambda msgs: set_hist_calls.append(copy.deepcopy(msgs))
        f.UI_SET_CHAT = lambda cid, title: set_chat_calls.append((cid, title))
        f.UI_EMIT = lambda ev: emitted.append(ev)

        replies = [
            {"role": "assistant", "content": "İstanbul bugün güneşli Efendim."},
            {"role": "assistant", "content": "Modülü sadeleştirdim Efendim."},
        ]
        f.chat_once = lambda *a, **k: copy.deepcopy(replies.pop(0))

        sess = f.Session([{"role": "system", "content": "SYS"}])
        f.LIVE["session"] = sess

        with mock.patch.object(turn.longmem, "note_user", return_value=None), \
                mock.patch.object(turn.longmem, "guard_reply", return_value=""), \
                contextlib.redirect_stdout(io.StringIO()):
            res1 = sess.handle("Hava durumu İstanbul nasıl?")
            self.assertEqual(res1, "responded")
            cid1 = sess.chat_id
            self.assertTrue(cid1)
            row_cids = [r[0] for r in db.execute("SELECT chat_id FROM log WHERE chat_id=?", (cid1,)).fetchall()]
            self.assertEqual(len(row_cids), 2)
            self.assertIn("İstanbul", history.search_history("İstanbul"))

            # Start a new chat and run a second turn
            new_res = uibridge.ui_action("chat_new", {})
            self.assertTrue(new_res["ok"])
            self.assertIsNone(sess.chat_id)
            self.assertEqual(len(sess.messages), 1)
            self.assertEqual(set_hist_calls[-1], [])

            res2 = sess.handle("Python modülünü düzenle")
            self.assertEqual(res2, "responded")
            cid2 = sess.chat_id
            self.assertTrue(cid2 and cid2 != cid1)

        # Search chat list (Turkish casefold + log text search)
        listed = uibridge.ui_action("chat_list", {"query": "İSTANBUL"})
        self.assertTrue(listed["ok"])
        self.assertEqual([it["id"] for it in listed["data"]["items"]], [cid1])
        self.assertEqual(listed["data"]["active_id"], cid2)
        listed_body = uibridge.ui_action("chat_list", {"query": "güneşli"})
        self.assertEqual([it["id"] for it in listed_body["data"]["items"]], [cid1])

        # Rename chat 1
        ren = uibridge.ui_action("chat_rename", {"id": cid1, "title": "İstanbul Hava Sohbeti"})
        self.assertTrue(ren["ok"])
        self.assertEqual(ren["data"]["title"], "İstanbul Hava Sohbeti")

        # Resume chat 1 -> restores Session.messages and calls UI_SET_HISTORY + UI_SET_CHAT
        resumed = uibridge.ui_action("chat_resume", {"id": cid1})
        self.assertTrue(resumed["ok"])
        self.assertEqual(sess.chat_id, cid1)
        self.assertEqual(sess.chat_title, "İstanbul Hava Sohbeti")
        self.assertEqual(len(sess.messages), 3)
        self.assertEqual(sess.messages[1]["content"], "Hava durumu İstanbul nasıl?")
        self.assertEqual(len(set_hist_calls[-1]), 2)
        self.assertEqual(set_hist_calls[-1][0]["text"], "Hava durumu İstanbul nasıl?")
        self.assertEqual(set_chat_calls[-1], (cid1, "İstanbul Hava Sohbeti"))

        # 409 refusal when TURN_LOCK is held
        with f.TURN_LOCK:
            self.assertEqual(uibridge.ui_action("chat_new", {})["status"], 409)
            self.assertEqual(uibridge.ui_action("chat_resume", {"id": cid2})["status"], 409)
            self.assertEqual(uibridge.ui_action("chat_delete", {"id": cid1})["status"], 409)

        # Delete active chat 1 -> resets session, clears FTS5 cleanly without breaking search_history
        deleted = uibridge.ui_action("chat_delete", {"id": cid1})
        self.assertTrue(deleted["ok"])
        self.assertIsNone(sess.chat_id)
        self.assertEqual(len(sess.messages), 1)
        self.assertNotIn("İstanbul", history.search_history("İstanbul"))
        self.assertIn("sadeleştirdim", history.search_history("sadeleştirdim"))

    def test_ui_set_history_updates_buffer_and_broadcasts_sse(self):
        ui.handlers.clear()
        ui.start(ports=[0])
        try:
            conn = http.client.HTTPConnection("127.0.0.1", ui._port, timeout=3)
            try:
                conn.request("GET", f"/api/events?t={ui._token}",
                             headers={"Host": f"127.0.0.1:{ui._port}"})
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                # Drain initial state snapshot
                while True:
                    line = resp.fp.readline().decode("utf-8", "replace")
                    if line.startswith("data: ") and json.loads(line[6:]).get("type") == "state":
                        break

                msgs = [
                    {"role": "user", "text": "Eski soru"},
                    {"role": "assistant", "text": "Eski yanıt Efendim."},
                ]
                ui.set_history(msgs)
                self.assertEqual(len(ui._history), 2)
                self.assertEqual(ui._history[0]["text"], "Eski soru")

                found = None
                for _ in range(10):
                    line = resp.fp.readline().decode("utf-8", "replace")
                    if line.startswith("data: "):
                        ev = json.loads(line[6:])
                        if ev.get("type") == "history":
                            found = ev
                            break
                self.assertIsNotNone(found)
                self.assertEqual([m["text"] for m in found["messages"]], ["Eski soru", "Eski yanıt Efendim."])
            finally:
                conn.close()
        finally:
            ui.handlers.clear()
            ui.stop()


class TestHudEffortAndChatsContracts(unittest.TestCase):
    def test_hud_effort_and_chats_dom_and_csp_contracts(self):
        html = (BASE / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.lower().count("</script>"), 1)
        self.assertEqual(html.lower().count("backdrop-filter"), 0)
        for dom_id in (
            "effortBtn", "effortMenu", "effortCodeTag", "codeModeToggle", "hubEffortCard", "hubCodeModeBtn",
            "chatsDrawer", "chatsBtn", "newChatQuickBtn",
            "newChatBtn", "chatsList", "chatsSearch",
        ):
            self.assertIn(f'id="{dom_id}"', html, dom_id)


if __name__ == "__main__":
    unittest.main()
