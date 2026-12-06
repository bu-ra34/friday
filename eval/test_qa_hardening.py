"""QA sertleştirme ve güvenlik düzeltmeleri regresyon testleri.

%100 izole: tempfile.mkdtemp kullanır, gerçek memory.db / perf_mode.json'a dokunmaz,
tray.py veya llama-server.exe başlatmaz, tearDown içinde tüm durumları geri yükler.
"""
import contextlib
import csv
import http.client
import http.server
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
import wave
from pathlib import Path
from unittest import mock

import numpy as np

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(HERE))

_BOOT_TMP = tempfile.mkdtemp(prefix="friday_qa_hardening_boot_")
os.environ.setdefault("FRIDAY_DB", os.path.join(_BOOT_TMP, "qa_boot.db"))
os.environ.setdefault("FRIDAY_BACKEND", "ollama")

import automation   # noqa: E402
import channels     # noqa: E402
import guard        # noqa: E402
import idle         # noqa: E402
import mcpclient    # noqa: E402
import rag          # noqa: E402
import skills       # noqa: E402
import turn         # noqa: E402
import ui           # noqa: E402
import voice        # noqa: E402
import wizard       # noqa: E402
import workflows    # noqa: E402
from plugins import erp_demo_mcp  # noqa: E402

f = None


def setUpModule():
    global f
    assert Path(os.environ["FRIDAY_DB"]).resolve() != (BASE / "memory.db").resolve()
    import friday
    f = friday
    turn.bind(f)


class _DummyHTTPHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length > 0:
            self.rfile.read(length)
        self.send_response(302)
        self.send_header("Location", "http://169.254.169.254/latest/meta-data")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format, *args):
        return


class _MockTgHandler(http.server.BaseHTTPRequestHandler):
    calls: list[dict] = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = {}
        method = self.path.rsplit("/", 1)[-1]
        self.__class__.calls.append({"path": self.path, "method": method, "payload": payload})
        body = json.dumps({"ok": True, "result": {"message_id": len(self.__class__.calls)}}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        return


class TestBrainAndVoiceHardening(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_qa_bv_"))
        self._orig_llama_dir = f.LLAMA_DIR
        self._orig_models_dir = f.MODELS_DIR
        self._orig_perf_file = f.PERF_FILE
        self._orig_args_file = f.ARGS_FILE
        self._orig_mmproj = f.MMPROJ_FILE
        self._orig_perf_mode = f.PERF_MODE
        self._orig_model_file = f.LLAMA_MODEL_FILE
        self._orig_llama_args = list(f.LLAMA_ARGS)
        self._orig_llama_ctx = f.LLAMA_CTX
        self._orig_llama_kv = f.LLAMA_KV
        self._orig_ctx = f.CTX
        self._orig_ui_emit = f.UI_EMIT

        self._orig_voice_path = voice.VOICE_PATH
        self._orig_piper = voice._piper

    def tearDown(self):
        f.LLAMA_DIR = self._orig_llama_dir
        f.MODELS_DIR = self._orig_models_dir
        f.PERF_FILE = self._orig_perf_file
        f.ARGS_FILE = self._orig_args_file
        f.MMPROJ_FILE = self._orig_mmproj
        f.UI_EMIT = self._orig_ui_emit
        f.apply_perf_mode(self._orig_perf_mode, persist=False, _respect_env=True)
        f.LLAMA_MODEL_FILE = self._orig_model_file
        f.LLAMA_ARGS = self._orig_llama_args
        f.LLAMA_CTX = self._orig_llama_ctx
        f.LLAMA_KV = self._orig_llama_kv
        f.CTX = self._orig_ctx

        voice.VOICE_PATH = self._orig_voice_path
        voice._piper = self._orig_piper
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_start_brain_missing_exe_raises_before_server_log(self):
        llama_dir = self.tmp / "llama"
        llama_dir.mkdir(parents=True)
        models_dir = self.tmp / "models"
        models_dir.mkdir(parents=True)
        gguf = models_dir / "Qwen3-8B-Q4_K_M.gguf"
        gguf.write_bytes(b"GGUF" * 8)

        f.LLAMA_DIR = llama_dir
        f.MODELS_DIR = models_dir
        f.LLAMA_MODEL_FILE = gguf
        f.ARGS_FILE = llama_dir / "args.json"
        notices = []
        f.UI_EMIT = notices.append

        with mock.patch.object(f, "llama_up", return_value=False), \
             mock.patch.object(f, "port_busy", return_value=False), \
             mock.patch.object(f.urllib.request, "urlopen", side_effect=OSError("no ollama")):
            with self.assertRaises((FileNotFoundError, RuntimeError)) as cm:
                f.start_brain()

        self.assertFalse((llama_dir / "server.log").exists())
        msg = str(cm.exception).lower()
        self.assertTrue("llama-server" in msg or "bulunamadı" in msg or "eksik" in msg, cm.exception)

    def test_apply_perf_mode_omits_mmproj_and_ncmoe_for_8b_and_includes_for_35b(self):
        models_dir = self.tmp / "models"
        models_dir.mkdir(parents=True)
        m8 = models_dir / "Qwen3-8B-Q4_K_M.gguf"
        m35 = models_dir / "Qwen3.6-35B-A3B-Uncensored-IQ3_M.gguf"
        mm = models_dir / "mmproj-Q8_0.gguf"
        m8.write_bytes(b"GGUF8B")
        m35.write_bytes(b"GGUF35B")
        mm.write_bytes(b"MMPROJ")

        pf = self.tmp / "perf_mode.json"
        f.MODELS_DIR = models_dir
        f.PERF_FILE = pf
        f.MMPROJ_FILE = mm

        pf.write_text(json.dumps({"mode": "dengeli", "gguf": m8.name}), encoding="utf-8")
        info_8b = f.apply_perf_mode("dengeli", persist=False, _respect_env=False)
        self.assertEqual(info_8b["model"], m8.name)
        self.assertNotIn("--mmproj", f.LLAMA_ARGS)
        self.assertNotIn("--n-cpu-moe", f.LLAMA_ARGS)

        pf.write_text(json.dumps({"mode": "dengeli", "gguf": m35.name}), encoding="utf-8")
        info_35b = f.apply_perf_mode("dengeli", persist=False, _respect_env=False)
        self.assertEqual(info_35b["model"], m35.name)
        self.assertIn("--mmproj", f.LLAMA_ARGS)
        self.assertIn(str(mm), f.LLAMA_ARGS)
        self.assertIn("--n-cpu-moe", f.LLAMA_ARGS)
        self.assertEqual(f.LLAMA_ARGS[f.LLAMA_ARGS.index("-ngl") + 1], "99")
        self.assertTrue(f.LLAMA_ARGS[f.LLAMA_ARGS.index("--n-cpu-moe") + 1].isdigit())

    def test_speaker_missing_onnx_does_not_deadlock_wait(self):
        voice._piper = None
        voice.VOICE_PATH = self.tmp / "missing_voice.onnx"
        spk = voice.Speaker()
        with mock.patch.object(voice.sd, "play"), mock.patch.object(voice.sd, "wait"):
            spk.say("Merhaba dünya, test konuşması.")
            done = threading.Event()

            def _waiter():
                spk.wait()
                done.set()

            th = threading.Thread(target=_waiter, daemon=True)
            th.start()
            self.assertTrue(done.wait(timeout=3.0), "Speaker.wait() missing .onnx ile kilitlendi")

    def test_voice_overhear_noise_turkish_folding(self):
        self.assertTrue(voice.is_overhear_noise("İyi iyi iyi"))
        self.assertTrue(voice.is_overhear_noise("Hı, tamam"))
        self.assertFalse(voice.is_overhear_noise("Yarın sabah muhasebe toplantımız saat dokuzda"))


class TestBusinessAndMCPHardening(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_qa_mcp_"))
        self._orig_skills_dir = skills.SKILLS_DIR
        self._orig_soul_file = skills.SOUL_FILE
        self._orig_ws_file = skills.WORKSPACE_FILE
        skills.SKILLS_DIR = self.tmp / "skills"
        skills.SOUL_FILE = self.tmp / "SOUL.md"
        skills.WORKSPACE_FILE = self.tmp / "data" / "workspace.json"
        skills.set_active_workspace("genel")

    def tearDown(self):
        skills.SKILLS_DIR = self._orig_skills_dir
        skills.SOUL_FILE = self._orig_soul_file
        skills.WORKSPACE_FILE = self._orig_ws_file
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_erp_demo_mcp_turkish_matching(self):
        dbp = self.tmp / "erp_demo.db"
        res1 = json.loads(erp_demo_mcp.tool_cari_ara(dbp, "İkitelli"))
        self.assertGreaterEqual(res1["count"], 1)
        self.assertTrue(any("Anadolu Lojistik" in c["name"] for c in res1["customers"]))

        res2 = json.loads(erp_demo_mcp.tool_cari_ara(dbp, "YILDIZ"))
        self.assertGreaterEqual(res2["count"], 1)
        self.assertTrue(any("Yıldız Makine" in c["name"] for c in res2["customers"]))

        res3 = json.loads(erp_demo_mcp.tool_cari_ara(dbp, "a.ş."))
        self.assertGreaterEqual(res3["count"], 2)

        res4 = json.loads(erp_demo_mcp.tool_stok_sorgula(dbp, "danışmanlık"))
        self.assertGreaterEqual(res4["count"], 1)
        self.assertTrue(any(p["sku"] == "DAN-003" for p in res4["products"]))

        ozet = json.loads(erp_demo_mcp.tool_siparis_ozet(dbp, "YILDIZ", json.dumps([{"sku": "DAN-003", "qty": 1}])))
        self.assertIn("Yıldız", ozet["customer"])

    def test_mcp_stdio_transport_works_from_outside_cwd(self):
        orig_cwd = os.getcwd()
        tr = None
        try:
            os.chdir(str(self.tmp))
            tr = mcpclient._StdioTransport(
                sys.executable,
                ["plugins/erp_demo_mcp.py", "--db", str(self.tmp / "erp_cwd.db")],
                timeout=10.0,
            )
            init = tr.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}})
            self.assertIn("serverInfo", init)
            tr.notify("notifications/initialized")
            listed = tr.request("tools/list", {})
            names = [t["name"] for t in listed.get("tools", [])]
            self.assertIn("cari_ara", names)
        finally:
            if tr is not None:
                tr.close()
            os.chdir(orig_cwd)

    def test_mcp_http_transport_blocks_non_local_redirect(self):
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _DummyHTTPHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            tr = mcpclient._HttpTransport(f"http://127.0.0.1:{port}/mcp", timeout=3.0, allow_remote=False)
            with self.assertRaises((ValueError, urllib.error.HTTPError, urllib.error.URLError, RuntimeError)):
                tr.request("tools/list", {})
        finally:
            srv.shutdown()
            srv.server_close()

    def test_skills_newline_injection_blocked_and_genel_trigger_activates(self):
        saved = skills.save_skill_data(
            slug="inj-check",
            title="Güvenli\nworkspace: muhasebe",
            instructions="Talimat içeriği burada.",
            triggers="a\nworkspace: muhasebe\n---",
            workspace="genel",
        )
        self.assertEqual(saved["workspace"], "genel")
        self.assertNotIn("muhasebe", saved["workspace"])
        raw_md = (skills.SKILLS_DIR / "inj-check" / "SKILL.md").read_text(encoding="utf-8")
        reparsed = skills.parse_skill_md(skills.SKILLS_DIR / "inj-check" / "SKILL.md")
        self.assertEqual(reparsed["workspace"], "genel")
        self.assertEqual([ln for ln in raw_md.splitlines() if ln.strip() == "---"], ["---", "---"])
        self.assertEqual(reparsed["body"].strip(), "Talimat içeriği burada.")

        # genel workspace altındaki toplanti-aksiyon becerisi tetikleyiciyle aktifleşmeli
        src_skill = BASE / "skills" / "toplanti-aksiyon" / "SKILL.md"
        dst_dir = skills.SKILLS_DIR / "toplanti-aksiyon"
        dst_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_skill, dst_dir / "SKILL.md")

        skills.set_active_workspace("genel")
        ctx = skills.prompt_context(user_text="Bu toplantı tutanak maddelerini çıkarır mısın?")
        self.assertIn("Toplantı Özeti ve Aksiyon", ctx)


class TestAutomationAndChannelsHardening(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_qa_ac_"))
        self.dbp = self.tmp / "ac.db"

        self._orig_auto_db = automation.DB_PATH
        self._orig_auto_snaps = automation.SNAPSHOTS_DIR
        self._orig_auto_exp = automation.EXPORTS_DIR
        self._orig_auto_tr = automation.TRANSCRIBE_FN
        self._orig_auto_notice = automation.ON_NOTICE

        self._orig_wf_db = workflows.DB_PATH
        self._orig_wf_exp = workflows.EXPORTS_DIR
        self._orig_wf_confirm = workflows.CONFIRM

        self._orig_rag_db = rag.DB_PATH
        self._orig_rag_uploads = rag.UPLOADS_DIR
        self._orig_rag_home = rag.docs.HOME

        self._orig_ch_cfg = channels.CONFIG_FILE
        self._orig_ch_api = channels.API_BASE
        self._orig_ch_notice = channels.ON_NOTICE
        self._orig_ch_handler = channels.CHAT_HANDLER

        self._orig_skills_dir = skills.SKILLS_DIR
        self._orig_soul_file = skills.SOUL_FILE
        self._orig_ws_file = skills.WORKSPACE_FILE

        automation.DB_PATH = self.dbp
        automation.SNAPSHOTS_DIR = self.tmp / "snapshots"
        automation.EXPORTS_DIR = self.tmp / "exports"
        automation.TRANSCRIBE_FN = None
        automation.ON_NOTICE = None

        workflows.DB_PATH = self.dbp
        workflows.EXPORTS_DIR = self.tmp / "exports"

        rag.DB_PATH = self.dbp
        rag.UPLOADS_DIR = self.tmp / "uploads"
        rag.docs.HOME = self.tmp

        channels.CONFIG_FILE = self.tmp / "channels.json"
        channels.ON_NOTICE = None
        channels.CHAT_HANDLER = None

        skills.SKILLS_DIR = self.tmp / "skills"
        skills.SOUL_FILE = self.tmp / "SOUL.md"
        skills.WORKSPACE_FILE = self.tmp / "data" / "workspace.json"
        skills.set_active_workspace("genel")

    def tearDown(self):
        automation.DB_PATH = self._orig_auto_db
        automation.SNAPSHOTS_DIR = self._orig_auto_snaps
        automation.EXPORTS_DIR = self._orig_auto_exp
        automation.TRANSCRIBE_FN = self._orig_auto_tr
        automation.ON_NOTICE = self._orig_auto_notice

        workflows.DB_PATH = self._orig_wf_db
        workflows.EXPORTS_DIR = self._orig_wf_exp
        workflows.CONFIRM = self._orig_wf_confirm

        rag.DB_PATH = self._orig_rag_db
        rag.UPLOADS_DIR = self._orig_rag_uploads
        rag.docs.HOME = self._orig_rag_home

        channels.CONFIG_FILE = self._orig_ch_cfg
        channels.API_BASE = self._orig_ch_api
        channels.ON_NOTICE = self._orig_ch_notice
        channels.CHAT_HANDLER = self._orig_ch_handler

        skills.SKILLS_DIR = self._orig_skills_dir
        skills.SOUL_FILE = self._orig_soul_file
        skills.WORKSPACE_FILE = self._orig_ws_file

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_amount_regex_matches_trailing_currency_symbols(self):
        matches = automation._AMOUNT_RE.findall("Tutar 2500₺ ve kargo 120€ olarak işlendi.")
        joined = " ".join(matches)
        self.assertIn("2500₺", joined)
        self.assertIn("120€", joined)

    def test_restore_snapshot_blocks_symlink_overwrite(self):
        orig = self.tmp / "data" / "orig.txt"
        victim = self.tmp / "data" / "victim.txt"
        orig.parent.mkdir(parents=True, exist_ok=True)
        orig.write_bytes(b"original_data")
        victim.write_bytes(b"victim_untouched")

        snap = automation.create_snapshot(str(orig))
        orig.unlink()
        try:
            os.symlink(victim, orig)
        except OSError:
            # Windows'ta Developer Mode yoksa gerçek symlink yerine is_symlink() taklit edilir
            orig.write_bytes(b"placeholder")
            with mock.patch.object(Path, "is_symlink", return_value=True):
                with self.assertRaises(ValueError):
                    automation.restore_snapshot(snap["id"])
            self.assertEqual(victim.read_bytes(), b"victim_untouched")
            return

        with self.assertRaises(ValueError):
            automation.restore_snapshot(snap["id"])
        self.assertEqual(victim.read_bytes(), b"victim_untouched")

    def test_export_invoices_csv_neutralizes_formula_injection(self):
        draft = workflows.draft_invoice_data(
            "=CMD|test",
            "1234567890",
            [{"name": "Kalem", "qty": "1", "unit_price": "100.00"}],
            vat_rate=20,
        )
        workflows.CONFIRM = lambda k, t: True
        res = workflows.approve_invoice_data(draft["id"])
        self.assertTrue(res["ok"])

        exp = automation.export_invoices_csv(status="approved")
        rows = list(csv.reader(io.StringIO(Path(exp["path"]).read_text(encoding="utf-8-sig"))))
        self.assertEqual(len(rows), 2)
        customer_cell = rows[1][3]
        self.assertFalse(customer_cell.startswith("="), f"CSV formülü kaçırılmadı: {customer_cell!r}")
        self.assertTrue(customer_cell.startswith("'="), f"CSV önekli kaçış bekleniyordu: {customer_cell!r}")

    def test_watcher_skips_unsupported_jpg_without_audit_spam(self):
        wdir = self.tmp / "watch"
        wdir.mkdir(parents=True, exist_ok=True)
        (wdir / "fatura_foto.jpg").write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF")
        automation.add_watch_rule(str(wdir), mode="rag_index", workspace="muhasebe")

        automation.scan_watch_rules_once()
        automation.scan_watch_rules_once()

        audits = workflows.recent_audit(20, category="watcher")
        scan_errors = [a for a in audits if a["action"] == "scan_error"]
        self.assertEqual(scan_errors, [], f"Desteklenmeyen .jpg scan_error üretmemeli: {scan_errors}")

    def test_transcribe_audio_file_decodes_wav_to_numpy_without_metadata_errors(self):
        wav_path = self.tmp / "toplanti_test.wav"
        n_samples = 8000  # 0.5 sn @ 16kHz mono
        samples = (np.sin(np.linspace(0, 20 * np.pi, n_samples)) * 1000).astype(np.int16)
        with wave.open(str(wav_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(samples.tobytes())

        seen_inputs = []

        class _FakeWhisper:
            def transcribe(self, audio, **kwargs):
                seen_inputs.append(audio)
                if isinstance(audio, (str, Path)):
                    raise TypeError("open() got an unexpected keyword argument 'metadata_errors'")
                return ([types.SimpleNamespace(text="Karar: Teklif kabul edildi.")], None)

        with mock.patch.object(automation, "_get_whisper_model", return_value=_FakeWhisper()):
            out = automation.transcribe_audio_file(str(wav_path), title="Test Toplantısı", workspace="genel")

        self.assertIn("Karar: Teklif kabul edildi.", out["transcript"])
        self.assertEqual(len(seen_inputs), 1)
        self.assertIsInstance(seen_inputs[0], np.ndarray)
        self.assertEqual(seen_inputs[0].dtype, np.float32)

    def test_channels_group_non_owner_blocked_and_audited(self):
        bot = channels.TelegramBot(token="123456:TESTTOKEN", owner_chat_id="999001")
        res = bot.handle_update({
            "update_id": 10,
            "message": {"chat": {"id": 999001, "type": "group"}, "from": {"id": 666666}, "text": "/faturalar"},
        })
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "unauthorized")
        audits = workflows.recent_audit(10, category="telegram")
        self.assertTrue(any(a["action"] == "unauthorized_blocked" for a in audits))

    def test_channels_inline_approve_does_not_mutate_global_confirm(self):
        _MockTgHandler.calls = []
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockTgHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            channels.API_BASE = f"http://127.0.0.1:{port}"
            draft1 = workflows.draft_invoice_data(
                "Test A.Ş.", "1234567890", [{"name": "Hizmet", "qty": 1, "unit_price": "1000.00"}]
            )
            draft2 = workflows.draft_invoice_data(
                "Test 2 A.Ş.", "1234567890", [{"name": "Hizmet", "qty": 1, "unit_price": "1000.00"}]
            )

            sentinel = lambda k, t: False  # noqa: E731
            workflows.CONFIRM = sentinel
            observed_globals = []
            orig_approve = workflows.approve_invoice_data

            def _spy_approve(did, *args, **kwargs):
                observed_globals.append(workflows.CONFIRM)
                return orig_approve(did, *args, **kwargs)

            bot = channels.TelegramBot(token="123456:TESTTOKEN", owner_chat_id="999001")
            with mock.patch.object(workflows, "approve_invoice_data", side_effect=_spy_approve):
                res = bot.handle_update({
                    "update_id": 11,
                    "callback_query": {
                        "id": "cb_approve",
                        "from": {"id": 999001},
                        "data": f"approve_inv:{draft1['id']}",
                        "message": {"chat": {"id": 999001, "type": "private"}, "message_id": 1},
                    },
                })
            self.assertTrue(res["ok"], res)
            self.assertEqual(observed_globals, [sentinel])
            self.assertIs(workflows.CONFIRM, sentinel)
            # Global CONFIRM hala False döndürdüğü için draft2 reddedilmeli
            res2 = workflows.approve_invoice_data(draft2["id"])
            self.assertFalse(res2["ok"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_channels_masks_bot_token_in_errors_and_rejects_empty_enabled(self):
        with self.assertRaises(ValueError):
            channels.save_telegram_config(bot_token="", owner_chat_id="999001", enabled=True)

        secret_tok = "112233:SUPER_SECRET_BOT_TOKEN"
        bot = channels.TelegramBot(token=secret_tok, owner_chat_id="999001")
        with mock.patch.object(
            channels.urllib.request,
            "urlopen",
            side_effect=urllib.error.URLError(f"Connect failed https://api.telegram.org/bot{secret_tok}/getMe"),
        ):
            res = bot.api_call("getMe")
        self.assertFalse(res["ok"])
        self.assertNotIn(secret_tok, json.dumps(res))
        self.assertIn("bot***", res["description"])


class TestCoreTurnGuardIdleUIWizard(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_qa_core_"))
        self._orig_chat_once = f.chat_once
        self._orig_tools = dict(f.TOOLS)
        self._orig_idle_db = idle._db
        self._orig_env_db = os.environ.get("FRIDAY_DB")

    def tearDown(self):
        f.chat_once = self._orig_chat_once
        f.TOOLS.clear()
        f.TOOLS.update(self._orig_tools)
        if idle._db is not None and idle._db is not self._orig_idle_db:
            try:
                idle._db.close()
            except Exception:
                pass
        idle._db = self._orig_idle_db
        if self._orig_env_db is None:
            os.environ.pop("FRIDAY_DB", None)
        else:
            os.environ["FRIDAY_DB"] = self._orig_env_db
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_turn_handles_none_and_multimodal_list_content(self):
        self.assertGreater(turn.est({"role": "assistant", "content": None}), 0)
        self.assertGreater(turn.est({"role": "user", "content": [{"type": "text", "text": "merhaba"}]}), 0)
        msgs = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": [{"type": "text", "text": "merhaba " * 150}]},
            {"role": "assistant", "content": None},
            {"role": "user", "content": "son soru"},
        ]
        turn.fit_context(msgs, [], high=100)

        replies = [
            {"role": "assistant", "content": None},
            {"role": "assistant", "content": "Merhaba Efendim."},
        ]
        f.chat_once = lambda model, m, tools=None, think=None, on_text=None, slot=None: replies.pop(0)
        convo = [{"role": "system", "content": "SYS"}]
        with contextlib.redirect_stdout(io.StringIO()):
            out = f.respond("selam", convo, None)
        self.assertIn("Merhaba", out)

    def test_guard_untrusted_and_sinks_coverage(self):
        for tool_name in ("rag_search", "mcp_demo_erp__cari_ara"):
            wrapped = guard.wrap(tool_name, "dış veri")
            self.assertTrue(wrapped.startswith(guard.MARK), tool_name)
            self.assertTrue(guard.is_untrusted({"role": "tool", "tool_name": tool_name, "content": wrapped}), tool_name)

        for sink_name, args in (
            ("draft_invoice", {"customer": "ABC"}),
            ("telegram_send", {"text": "test"}),
            ("snapshot_restore", {"snap_id": "s1"}),
        ):
            self.assertIsNotNone(guard.sink(sink_name, args), sink_name)

    def test_idle_concurrent_db_reads_and_writes_zero_interface_error(self):
        idle._db = None
        os.environ["FRIDAY_DB"] = str(self.tmp / "idle_conc.db")
        d = idle.db()
        d.execute("CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, text TEXT)")
        d.execute("INSERT INTO facts (text) VALUES ('python')")
        d.commit()

        errors = []
        stop = threading.Event()

        def writer():
            try:
                for i in range(60):
                    if stop.is_set():
                        break
                    idle.log("test", f"thought {i}", "ok")
                    idle.add_brief(f"brief {i}")
            except Exception as e:
                errors.append(e)
                stop.set()

        def reader():
            try:
                for _ in range(60):
                    if stop.is_set():
                        break
                    idle.due_job()
                    idle.interests()
                    idle._fact_texts()
                    idle.recent(5)
            except Exception as e:
                errors.append(e)
                stop.set()

        with mock.patch.object(idle, "emit", lambda e: None):
            t1 = threading.Thread(target=writer)
            t2 = threading.Thread(target=reader)
            t1.start()
            t2.start()
            t1.join(timeout=10)
            t2.join(timeout=10)

        self.assertEqual(errors, [], f"Eşzamanlı idle DB hataları: {errors}")

    def test_ui_rejects_unauthenticated_upload_before_reading_body(self):
        page = self.tmp / "index.html"
        page.write_text("<!doctype html><title>T</title>", encoding="utf-8")
        orig_page = ui.PAGE
        ui.handlers.clear()
        with mock.patch.object(ui, "PAGE", page):
            ui.start(ports=[0])
            port = ui._port
            sock = None
            try:
                sock = socket.create_connection(("127.0.0.1", port), timeout=2.0)
                # 1 MB Content-Length bildirip gövde göndermiyoruz: sunucu gövdeyi okumadan 403 dönmeli
                req = (
                    f"POST /api/upload HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{port}\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: 1048576\r\n\r\n"
                ).encode("ascii")
                sock.sendall(req)
                resp = sock.recv(4096)
                status_line = resp.split(b"\r\n", 1)[0]
                self.assertIn(b"403", status_line, resp)
            finally:
                if sock is not None:
                    sock.close()
                ui.stop()
                ui.handlers.clear()
                ui.PAGE = orig_page

    def test_wizard_rejects_non_local_host_on_get_root(self):
        wiz_base = self.tmp / "wiz"
        (wiz_base / "ui").mkdir(parents=True)
        shutil.copyfile(BASE / "ui" / "wizard.html", wiz_base / "ui" / "wizard.html")
        srv = wizard.WizardServer(("127.0.0.1", 0), base=wiz_base, allow_local=True, enable_launch=False)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("GET", "/", headers={"Host": "evil.attacker:8790"})
            r = conn.getresponse()
            body = r.read().decode("utf-8", errors="replace")
            conn.close()
            self.assertEqual(r.status, 403)
            self.assertNotIn(srv.token, body)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
