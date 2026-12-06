"""Başka kullanıcı ekrandayken sessiz arka plan modu (winsession + turn.background_block + session_watch)."""
import os
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("FRIDAY_DB", os.path.join(tempfile.mkdtemp(prefix="friday_bgmode_"), "test.db"))
os.environ.setdefault("FRIDAY_BACKEND", "ollama")  # diğer testler gibi: friday ilk burada yüklenirse beyin araçları devreye girmesin
import run  # noqa: E402

F = run.load_friday()
import turn  # noqa: E402
import winsession  # noqa: E402
import friday_service  # noqa: E402

HOME = str(winsession.owner_home())


class TestOwnerArea(unittest.TestCase):
    def test_paths(self):
        self.assertTrue(winsession.in_owner_area(os.path.join(HOME, "Desktop", "a.txt")))
        self.assertTrue(winsession.in_owner_area("~/Documents"))
        self.assertFalse(winsession.in_owner_area(r"C:\Users\baskasi\Desktop"))
        self.assertFalse(winsession.in_owner_area(r"C:\Windows\System32"))
        self.assertFalse(winsession.in_owner_area(os.path.join(HOME, "..", "baskasi")))

    def test_session_detection_does_not_crash(self):
        self.assertIsInstance(winsession.this_session_active(), bool)
        self.assertIsInstance(winsession.sessions(), list)


class TestBackgroundBlock(unittest.TestCase):
    def test_screen_tools_blocked(self):
        for name in ("look_at_screen", "take_photo", "click_on_screen", "get_clipboard", "click", "type_text"):
            self.assertIn("başka bir kullanıcı", turn.background_block(name, {}) or "", name)

    def test_media_and_normal_tools_allowed(self):
        for name in ("media", "web_search", "list_invoices", "spotify_play"):
            self.assertIsNone(turn.background_block(name, {"query": "x"}), name)

    def test_paths_outside_owner_blocked(self):
        self.assertIn("kullanıcı klasöründe", turn.background_block("read_file", {"path": r"C:\Users\baskasi\x.txt"}))
        self.assertIsNone(turn.background_block("read_file", {"path": os.path.join(HOME, "x.txt")}))

    def test_call_tool_uses_guard_only_in_background(self):
        ran = []
        with mock.patch.dict(F.TOOLS, {"look_at_screen": lambda **k: ran.append(1) or "ekran"}):
            F.BACKGROUND.set()
            try:
                res, status, _ = turn.call_tool("look_at_screen", {}, [])
            finally:
                F.BACKGROUND.clear()
            self.assertEqual((status, ran), ("blocked", []))
            res, status, _ = turn.call_tool("look_at_screen", {}, [])
            self.assertEqual(ran, [1])


class TestSessionWatch(unittest.TestCase):
    def test_switch_to_background_and_back(self):
        voice = types.SimpleNamespace(PAUSED=threading.Event(), SILENT=threading.Event())
        watcher = mock.Mock()
        states = iter([False, False, True])
        sleeps = []

        def fake_sleep(_):
            sleeps.append(1)
            if len(sleeps) == 1:
                self.assertTrue(F.BACKGROUND.is_set() and voice.SILENT.is_set() and voice.PAUSED.is_set())
                watcher.stop.assert_called_once()
            if len(sleeps) >= 3:
                raise SystemExit
        with mock.patch.object(winsession, "this_session_active", side_effect=lambda: next(states)), \
                mock.patch.object(F.time, "sleep", fake_sleep), mock.patch.object(F, "UI_EMIT", lambda e: None):
            with self.assertRaises(SystemExit):
                F.session_watch(lambda: watcher, voice)
        self.assertFalse(F.BACKGROUND.is_set())
        self.assertFalse(voice.SILENT.is_set() or voice.PAUSED.is_set())
        watcher.start.assert_called_once()

    def test_speaker_silent(self):
        import voice
        sp = voice.Speaker.__new__(voice.Speaker)
        sp.disabled = False
        voice.SILENT.set()
        try:
            self.assertIsNone(sp.say("merhaba"))  # SILENT iken hiçbir şeye dokunmadan döner
        finally:
            voice.SILENT.clear()


class TestService(unittest.TestCase):
    def test_exits_when_owner_logged_in(self):
        cwd = os.getcwd()
        with mock.patch.object(winsession, "owner_logged_in", return_value=True),                 mock.patch.object(friday_service, "load_env", lambda: None):  # test ortamı kullanıcı ayarlarını almasın
            try:
                self.assertEqual(friday_service.main(), 0)
            finally:
                os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()
