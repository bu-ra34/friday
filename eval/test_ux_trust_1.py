"""Güven + hız + akıllı onay: başarısız araç asla "yaptım" olarak kalmaz, turn_issue olayı, hızlı yollar, "bir daha sorma"."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
os.environ.setdefault("FRIDAY_DB", os.path.join(tempfile.mkdtemp(prefix="friday_uxtrust_"), "test.db"))
os.environ.setdefault("FRIDAY_BACKEND", "ollama")

import guard  # noqa: E402
import test_guard  # noqa: E402
from test_guard import call, say  # noqa: E402

f = None


def setUpModule():
    global f
    test_guard.setUpModule()
    f = test_guard.f


class TestFailedActionNeverClaimed(test_guard.TurnBase):
    def test_shell_error_with_exit_zero_is_fail(self):
        err = "Invoke-Item : Cannot find path 'C:\fatura.pdf' because it does not exist.\nCategoryInfo : ObjectNotFound"
        self.assertEqual(guard.outcome("run_shell", err), "fail")
        self.assertEqual(guard.outcome("run_shell", "a.txt\nb.txt"), "ok")

    def test_failed_tool_then_repeated_claim_gets_honest_reply(self):
        f.TOOLS["run_shell"] = lambda **a: "Hata: dosya açılamadı\n[çıkış kodu 1]"
        events = []
        old = f.UI_EMIT
        f.UI_EMIT = events.append
        try:
            reply = self.turn(self.new(), [call("run_shell", command="Invoke-Item fatura.pdf"),
                                           say("Efendim, fatura tarayıcında açıldı."),
                                           say("Efendim, fatura tarayıcında açıldı.")], user="faturayı aç")
        finally:
            f.UI_EMIT = old
        self.assertNotIn("açıldı", reply)
        self.assertIn("yapamadım", reply)
        issue = [e for e in events if e["type"] == "turn_issue"]
        self.assertEqual(len(issue), 1)
        self.assertEqual(issue[0]["tools_failed"], ["run_shell"])
        self.assertEqual(issue[0]["retry"], "faturayı aç")

    def test_loose_admit_word_does_not_hide_claim_when_action_succeeded(self):
        self.fake("spotify_play", "'duman' için track bulunamadı.")
        self.fake("set_volume", "Ses seviyesi şimdi %70")
        reply = self.turn(self.new(), [call("spotify_play", query="duman"), call("set_volume", level="70"),
                                       say("Efendim, şarkıyı açtım, hatasız.")])
        self.assertIn("spotify_play aracı hata verdi", reply)

    def test_success_emits_no_issue(self):
        self.fake("spotify_play", "Çalıyor: Duman")
        events = []
        old = f.UI_EMIT
        f.UI_EMIT = events.append
        try:
            self.turn(self.new(), [call("spotify_play", query="duman"), say("Efendim, Duman çalıyor.")])
        finally:
            f.UI_EMIT = old
        self.assertFalse([e for e in events if e["type"] == "turn_issue"])


class TestQuickCommands(unittest.TestCase):
    def test_time_date_variants(self):
        for u in ("saat kaç oldu", "saati söyle", "şimdi saat kaç"):
            self.assertIn("saat", f.quick_command(u), u)
        self.assertIn("bugün", f.quick_command("hangi gündeyiz"))

    def test_not_commands(self):
        for u in ("saat kaçta toplantı var", "pil bitti mi", "ekranı kilitle ve mail at"):
            self.assertIsNone(f.quick_command(u), u)

    def test_lock(self):
        with mock.patch.object(f.subprocess, "Popen") as p:
            self.assertIn("kilitleniyor", f.quick_command("ekranı kilitle"))
            self.assertTrue(p.called)


class TestRememberAllowlist(unittest.TestCase):
    def setUp(self):
        self._pf = f.PERF_FILE
        f.PERF_FILE = Path(tempfile.mkdtemp(prefix="friday_prefs_")) / "prefs.json"

    def tearDown(self):
        f.PERF_FILE = self._pf

    def test_dangerous_kinds_never_remembered(self):
        for k in ("terminal komutu", "Python kodu", "arka plan komutu", "Telegram mesajı", "çöp kutusuna taşıma",
                  "fatura taslağı", "MCP aracı", "İş Akışı Onayı", "Resmî e-Fatura", "ekran tıklaması"):
            self.assertFalse(f.remember_allowed(k), k)
            self.assertFalse(f.confirm_allow_add(k), k)
        self.assertEqual(f.confirm_allowlist(), [])

    def test_harmless_kind_persists_and_skips_prompt(self):
        self.assertTrue(f.confirm_allow_add("hafıza kaydı"))
        self.assertEqual(f.confirm_allowlist(), ["hafıza kaydı"])
        f.TAINT.on = True
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(f.confirm("hafıza kaydı", "remember: x"))
        finally:
            f.TAINT.on = False

    def test_hand_edited_prefs_cannot_whitelist_shell(self):
        f._write_prefs({"confirm_allow": ["terminal komutu", "hafıza kaydı"]})
        self.assertEqual(f.confirm_allowlist(), ["hafıza kaydı"])
        old = f.ask_yes_no
        f.ask_yes_no = lambda q: False
        f.TAINT.on = True
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertFalse(f.confirm("terminal komutu", "Get-Date"))
        finally:
            f.TAINT.on = False
            f.ask_yes_no = old


if __name__ == "__main__":
    unittest.main()
