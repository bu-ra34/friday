"""1.1 hız testleri: sabit araç öneki, önek önbelleğinin diske yazılıp geri yüklenmesi, uyanınca yükleme,
taslak model (spekülatif çözümleme) bayrakları ve sistem isteminin turdan tura değişmemesi. Model gerekmez."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
f = turn = skills = None


def setUpModule():
    global f, turn, skills
    if "friday" not in sys.modules:
        os.environ["FRIDAY_DB"] = os.path.join(tempfile.mkdtemp(prefix="friday_speed_test_"), "test.db")
        os.environ["FRIDAY_BACKEND"] = "ollama"
    import friday as f
    import skills
    import turn


class FakeResp:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def close(self):
        pass


class Server:
    """Sahte llama-server: hangi uca ne gönderildiğini kaydeder, kayıt/yükleme dosyalarını klasörde taklit eder."""

    def __init__(self, slot_dir, fail_restore=False):
        self.calls, self.slot_dir, self.fail_restore = [], Path(slot_dir), fail_restore

    def urlopen(self, req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        body = json.loads(req.data.decode()) if getattr(req, "data", None) else None
        self.calls.append((url, body))
        if "action=save" in url:
            (self.slot_dir / body["filename"]).write_bytes(b"kv")
        if "action=restore" in url and self.fail_restore:
            raise OSError("restore desteklenmiyor")
        return FakeResp()

    def kinds(self):
        return ["restore" if "action=restore" in u else "save" if "action=save" in u else
                "prime" if u.endswith("/v1/chat/completions") else u for u, _ in self.calls]


class PrefixBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_slots_"))
        self.patches = [mock.patch.object(f, "SLOT_DIR", self.tmp), mock.patch.object(f, "PREFIX_SAVE", True),
                        mock.patch.object(f, "BACKEND", "llamacpp"), mock.patch.object(f, "ram_percent", lambda: 40)]
        for p in self.patches:
            p.start()
        f.PRIME.update(source=None, seconds=None, file=None)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()


class TestPrefixPersistence(PrefixBase):
    def test_first_start_primes_and_saves_then_next_start_restores(self):
        srv = Server(self.tmp)
        with mock.patch.object(f.urllib.request, "urlopen", srv.urlopen):
            f.prime_cache("KURALLAR")
            self.assertEqual(srv.kinds(), ["prime", "save"])
            self.assertEqual(f.PRIME["source"], "prime")
            self.assertEqual(len(list(self.tmp.glob("prefix-*.bin"))), 1)
            srv.calls.clear()
            f.prime_cache("KURALLAR")  # yeniden açılış: diskten yükle + tek token ısıt (yeniden kaydetme yok)
        self.assertEqual(srv.kinds(), ["restore", "prime"])
        self.assertEqual(f.PRIME["source"], "restore")
        self.assertEqual(len(list(self.tmp.glob("prefix-*.bin"))), 1)

    def test_changed_rules_prime_again_and_drop_old_file(self):
        srv = Server(self.tmp)
        with mock.patch.object(f.urllib.request, "urlopen", srv.urlopen):
            f.prime_cache("KURALLAR v1")
            first = {p.name for p in self.tmp.glob("prefix-*.bin")}
            f.prime_cache("KURALLAR v2")
        now = {p.name for p in self.tmp.glob("prefix-*.bin")}
        self.assertEqual(len(now), 1)
        self.assertNotEqual(first, now)

    def test_restore_failure_falls_back_to_prime(self):
        srv = Server(self.tmp, fail_restore=True)
        name = f.prefix_file("KURALLAR", f.route_specs("", [], f.TOOL_SPECS))
        (self.tmp / name).write_bytes(b"bozuk")
        with mock.patch.object(f.urllib.request, "urlopen", srv.urlopen):
            f.prime_cache("KURALLAR")
        self.assertEqual(srv.kinds(), ["restore", "prime", "save"])

    def test_disabled_never_touches_slots(self):
        srv = Server(self.tmp)
        with mock.patch.object(f, "PREFIX_SAVE", False), mock.patch.object(f.urllib.request, "urlopen", srv.urlopen):
            f.prime_cache("KURALLAR")
        self.assertEqual(srv.kinds(), ["prime"])

    def test_wake_restores_prefix_before_the_request(self):
        srv = Server(self.tmp)
        with mock.patch.object(f.urllib.request, "urlopen", srv.urlopen):
            f.prime_cache("KURALLAR")
        srv.calls.clear()
        up = iter([False, False])  # uyuyor -> start_brain -> istek
        with mock.patch.object(f, "llama_up", lambda: next(up, True)), mock.patch.object(f, "start_brain", lambda: None), \
                mock.patch.object(f, "brain_wake_record", lambda s: None), mock.patch.object(f, "UI_EMIT", lambda e: None), \
                mock.patch.object(f, "restore_prefix", wraps=f.restore_prefix) as rp, \
                mock.patch.object(f, "_open_retry", side_effect=OSError("istek burada kesildi")):
            with self.assertRaises(OSError):
                f.chat_llama([{"role": "system", "content": "KURALLAR"}, {"role": "user", "content": "selam"}],
                             slot=f.CHAT_SLOT)
        rp.assert_called_once_with("KURALLAR")


class TestRouteMode(unittest.TestCase):
    def test_modes(self):
        for env, backend, ctx, want in (("sticky", "llamacpp", 65536, "routed"), ("0", "ollama", 8192, "static"),
                                        ("static", "ollama", 8192, "static"), ("auto", "llamacpp", 65536, "static"),
                                        ("auto", "llamacpp", 16384, "routed"), ("auto", "ollama", 65536, "routed")):
            with mock.patch.object(f.toolroute, "MODE", env), mock.patch.object(f, "BACKEND", backend), \
                    mock.patch.object(f, "CTX", ctx):
                self.assertEqual(f.route_mode(), want, (env, backend, ctx))

    def test_static_tool_block_never_changes(self):
        with mock.patch.object(f.toolroute, "MODE", "static"):
            msgs, seen = [], set()
            for text in ("selam", "Duman çal", "maillerimi özetle", "annemi ara", "ekranda ne var"):
                seen.add(tuple(s["function"]["name"] for s in f.route_specs(text, msgs, f.TOOL_SPECS)))
                msgs += [{"role": "user", "content": text}, {"role": "assistant", "content": "Efendim."}]
            self.assertEqual(len(seen), 1)
            self.assertEqual(len(next(iter(seen))), len(f.TOOL_SPECS))
            # açılıştaki ısınma tam olarak aynı bloğu önbelleğe alır
            self.assertEqual(f.route_specs("", [], f.TOOL_SPECS), f.route_specs("Duman çal", msgs, f.TOOL_SPECS))


class TestDraftAndArgs(unittest.TestCase):
    def test_draft_flags_only_with_existing_file_and_without_vision(self):
        tmp = Path(tempfile.mkdtemp(prefix="friday_draft_"))
        (tmp / "taslak.gguf").write_bytes(b"x")
        with mock.patch.object(f, "MODELS_DIR", tmp), mock.patch.dict(os.environ, {"FRIDAY_DRAFT": "taslak.gguf"}):
            got = f.draft_args(["-m", "ana.gguf"])
            self.assertEqual(got[:2], ["-md", str(tmp / "taslak.gguf")])
            self.assertIn("--draft-max", got)
            self.assertEqual(f.draft_args(["-m", "ana.gguf", "--mmproj", "m.gguf"]), [])
        with mock.patch.object(f, "MODELS_DIR", tmp), mock.patch.dict(os.environ, {"FRIDAY_DRAFT": "yok.gguf"}):
            self.assertEqual(f.draft_args(["-m", "ana.gguf"]), [])
        with mock.patch.dict(os.environ, {"FRIDAY_DRAFT": ""}):
            self.assertEqual(f.draft_args(["-m", "ana.gguf"]), [])

    def test_slot_save_path_in_server_args(self):
        if f.PREFIX_SAVE:
            self.assertIn("--slot-save-path", f.LLAMA_ARGS)
            self.assertEqual(f.LLAMA_ARGS[f.LLAMA_ARGS.index("--slot-save-path") + 1], str(f.SLOT_DIR))


class TestStableSystemPrompt(unittest.TestCase):
    """Sistem istemi turdan tura değişirse sunucu araç tanımlarını ve bütün geçmişi baştan okur."""

    def test_triggered_skill_goes_to_user_turn_not_system(self):
        skill = {"name": "Fatura Kontrol", "slug": "fatura-kontrol", "triggers": ["fatura", "kdv"],
                 "workspace": "muhasebe", "body": "VKN ve KDV tutarlılığını denetle."}
        with mock.patch.object(skills, "list_skills_data", lambda: [skill]), \
                mock.patch.object(skills, "get_active_workspace", lambda: "genel"), \
                mock.patch.object(skills, "read_soul", lambda max_chars=1200: ""):
            messages = [{"role": "system", "content": "KURALLAR"}]
            turn._refresh_system_skills(messages, "bu faturanın kdv'sini kontrol et", None)
            self.assertEqual(messages[0]["content"], "KURALLAR")
            note = turn.skill_turn_note("bu faturanın kdv'sini kontrol et", None)
            self.assertIn("Fatura Kontrol", note)
            self.assertEqual(turn.skill_turn_note("selam", None), "")
            self.assertEqual(turn.skill_turn_note("fatura", {"name": "misafir"}), "")

    def test_workspace_skill_stays_in_system_without_duplicate_note(self):
        skill = {"name": "Fatura Kontrol", "slug": "fatura-kontrol", "triggers": ["fatura"], "workspace": "muhasebe",
                 "body": "VKN ve KDV tutarlılığını denetle."}
        with mock.patch.object(skills, "list_skills_data", lambda: [skill]), \
                mock.patch.object(skills, "get_active_workspace", lambda: "muhasebe"), \
                mock.patch.object(skills, "read_soul", lambda max_chars=1200: ""):
            messages = [{"role": "system", "content": "KURALLAR"}]
            turn._refresh_system_skills(messages, "fatura", None)
            first = messages[0]["content"]
            self.assertIn("Fatura Kontrol", first)
            turn._refresh_system_skills(messages, "selam", None)
            self.assertEqual(messages[0]["content"], first)  # mesaja göre değişmez
            self.assertEqual(turn.skill_turn_note("fatura", None), "")


if __name__ == "__main__":
    unittest.main()
