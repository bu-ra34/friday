"""Tam izole Uçtan Uca (E2E) Doğrulama Matrisi.

%100 izole çalışır: geçici dizinler, geçici FRIDAY_DB, geçici perf_mode.json ve
ephemeral port=0 kullanır. Gerçek memory.db veya perf_mode.json'a dokunmaz,
tray.py veya llama-server.exe sunucusunu başlatmaz.

Kapsam:
1. LLAMA_ARGS bayrak-değer eşleşmesi ve `llama-server --help` doğrulaması
   (3 performans modu x 2 AUTO_SLEEP x Qwen3-8B dense vs Qwen3.6-35B MoE).
2. `ui/index.html` ve `ui/wizard.html` için statik DOM ID / apiAction / ?demo=1 /
   `</script> == 1` / sıfır `backdrop-filter` / `node --check` paritesi.
3. İzole geçici DB üzerinde tüm `uibridge._ACTION_ROUTES` (+ mail_list/mail_open)
   yanıt biçimi matrisi.
4. Gerçek dosya formatları yükleme & çıkarma matrisi (.txt, .csv, .json, .md, .docx,
   .xlsx, .pdf, .png, 16kHz PCM .wav + gizli .env reddi + 413 + 403).
5. Playwright headless Chromium canlı smoke testi (yalnızca Playwright/tarayıcı
   yoksa nazikçe atlanır): hem `ui/index.html` (canlı port=0 + ?demo=1) hem
   `ui/wizard.html` (canlı port=0) için 0 `pageerror` ve 0 `console.error`.
"""
import base64
import contextlib
import http.client
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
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

_BOOT_TMP = tempfile.mkdtemp(prefix="friday_e2e_matrix_boot_")
os.environ.setdefault("FRIDAY_DB", os.path.join(_BOOT_TMP, "e2e_matrix.db"))
os.environ.setdefault("FRIDAY_BACKEND", "ollama")
assert Path(os.environ["FRIDAY_DB"]).resolve() != (BASE / "memory.db").resolve()

import automation  # noqa: E402
import bridge      # noqa: E402
import callsetup   # noqa: E402
import wacall   # noqa: E402
import channels    # noqa: E402
import codews      # noqa: E402
import desktop     # noqa: E402
import docs        # noqa: E402
import gmail       # noqa: E402
import history     # noqa: E402
import mcpclient   # noqa: E402
import mind        # noqa: E402
import rag         # noqa: E402
import reminders   # noqa: E402
import selfdev     # noqa: E402
import skills      # noqa: E402
import spotify     # noqa: E402
import toolroute   # noqa: E402
import ui          # noqa: E402
import uibridge    # noqa: E402
import voice       # noqa: E402
import wizard      # noqa: E402
import workflows   # noqa: E402
import workspace   # noqa: E402
from plugins import erp_demo_mcp  # noqa: E402

f = None
_PLAY_GUARD = [
    mock.patch.object(voice.sd, "InputStream", side_effect=AssertionError("testte mikrofon açılamaz")),
    *(mock.patch.object(voice.sd, n, side_effect=AssertionError("testte hoparlör kullanılamaz"))
      for n in ("play", "wait", "stop")),
]


def setUpModule():
    global f
    assert Path(os.environ["FRIDAY_DB"]).resolve() != (BASE / "memory.db").resolve()
    import friday
    f = friday
    for p in _PLAY_GUARD:
        p.start()


def tearDownModule():
    for p in _PLAY_GUARD:
        p.stop()
    with contextlib.suppress(Exception):
        ui.stop()
        ui.handlers.clear()
    shutil.rmtree(_BOOT_TMP, ignore_errors=True)


def _http_json(port: int, method: str, path: str, body: dict | None = None,
               headers: dict | None = None, raw_bytes: bytes | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    hdrs = {"Host": f"127.0.0.1:{port}"}
    if headers:
        hdrs.update(headers)
    payload = raw_bytes if raw_bytes is not None else (
        json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    )
    if payload is not None and "Content-Type" not in hdrs:
        hdrs["Content-Type"] = "application/json"
    conn.request(method, path, payload, hdrs)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    try:
        parsed = json.loads(data.decode("utf-8"))
    except Exception:
        parsed = data
    return resp.status, parsed


def _make_minimal_text_pdf(text: str) -> bytes:
    """pypdf ile metni çıkarılabilen en küçük geçerli PDF 1.4 belgesi üretir."""
    safe_txt = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({safe_txt}) Tj ET".encode("latin-1", "replace")
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n",
        f"4 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offs = [0]
    for o in objs:
        offs.append(len(out))
        out.extend(o)
    xref = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offs[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
    return bytes(out)


def _make_wav_16k_mono(duration_sec: float = 0.25) -> bytes:
    """16 kHz tek kanallı 16-bit PCM WAV baytları üretir."""
    rate = 16000
    n = int(rate * duration_sec)
    t = np.arange(n, dtype=np.float32) / rate
    pcm = (0.2 * 32767.0 * np.sin(2.0 * np.pi * 440.0 * t)).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


class _IsolatedEnvMixin:
    """Tüm kalıcı modül durumlarını geçici dizine yönlendirir ve tearDown'da geri yükler."""

    def _enter_isolated_sandbox(self, prefix="friday_e2e_iso_"):
        self.tmp = Path(tempfile.mkdtemp(prefix=prefix))
        self.dbp = self.tmp / "test.db"

        self._saved_globals = [
            (f, "PERF_FILE", f.PERF_FILE),
            (f, "MODELS_DIR", f.MODELS_DIR),
            (f, "MMPROJ_FILE", f.MMPROJ_FILE),
            (f, "PERF_MODE", f.PERF_MODE),
            (f, "AUTO_SLEEP", f.AUTO_SLEEP),
            (f, "LLAMA_MODEL_FILE", f.LLAMA_MODEL_FILE),
            (f, "LLAMA_CTX", f.LLAMA_CTX),
            (f, "LLAMA_KV", f.LLAMA_KV),
            (f, "LLAMA_ARGS", list(f.LLAMA_ARGS)),
            (f, "CTX", f.CTX),
            (f, "EFFORT", f.EFFORT),
            (f, "CODE_MODE", f.CODE_MODE),
            (f, "FAST_LOW", f.FAST_LOW),
            (f, "BACKEND", f.BACKEND),
            (f, "DB", f.DB),
            (f, "LIVE", f.LIVE),  # aynı nesne: persons.LIVE ile kimliği bozulmasın
            (f, "UI_EMIT", f.UI_EMIT),
            (f, "UI_MEDIA", f.UI_MEDIA),
            (f, "UI_SET_CHAT", f.UI_SET_CHAT),
            (f, "UI_SET_HISTORY", f.UI_SET_HISTORY),
            (rag, "DB_PATH", rag.DB_PATH),
            (rag, "UPLOADS_DIR", rag.UPLOADS_DIR),
            (docs, "HOME", docs.HOME),
            (workflows, "DB_PATH", workflows.DB_PATH),
            (workflows, "EXPORTS_DIR", workflows.EXPORTS_DIR),
            (workflows, "CONFIRM", workflows.CONFIRM),
            (workflows, "ON_PANEL", workflows.ON_PANEL),
            (automation, "DB_PATH", automation.DB_PATH),
            (automation, "SNAPSHOTS_DIR", automation.SNAPSHOTS_DIR),
            (automation, "EXPORTS_DIR", automation.EXPORTS_DIR),
            (automation, "TRANSCRIBE_FN", automation.TRANSCRIBE_FN),
            (automation, "ON_NOTICE", automation.ON_NOTICE),
            (skills, "SKILLS_DIR", skills.SKILLS_DIR),
            (skills, "SOUL_FILE", skills.SOUL_FILE),
            (skills, "WORKSPACE_FILE", skills.WORKSPACE_FILE),
            (channels, "CONFIG_FILE", channels.CONFIG_FILE),
            (channels, "ON_NOTICE", channels.ON_NOTICE),
            (channels, "CHAT_HANDLER", channels.CHAT_HANDLER),
            (reminders, "DB_PATH", reminders.DB_PATH),
            (history, "DB_PATH", history.DB_PATH),
            (mind, "DB_PATH", mind.DB_PATH),
            (mind, "ON_EVENT", mind.ON_EVENT),
            (mind, "BRAIN_FN", mind.BRAIN_FN),
            (mind, "CHECK_FN", mind.CHECK_FN),
            (mcpclient, "MANAGER", mcpclient.MANAGER),
            (mcpclient, "CONFIRM", mcpclient.CONFIRM),
            (codews, "HOME", codews.HOME),
            (codews, "STATE", dict(codews.STATE)),
            (gmail, "TOKEN_FILE", gmail.TOKEN_FILE),
            (spotify, "TOKEN_FILE", spotify.TOKEN_FILE),
            (workspace, "DB_PATH", workspace.DB_PATH),
            (voice, "PROFILE", voice.PROFILE),
            (voice, "BANK", voice.BANK),
            (voice, "last_speaker", voice.last_speaker),
            (voice, "last_reject", voice.last_reject),
            (selfdev, "TEST_CMD", list(selfdev.TEST_CMD)),
        ]
        self._saved_tools = dict(f.TOOLS)
        self._saved_specs = list(f.TOOL_SPECS)
        self._saved_all_specs = list(f.ALL_TOOL_SPECS)
        self._saved_mcp_sec = list(f.toolroute.SECTIONS.get("mcp", []))

        f.PERF_FILE = self.tmp / "perf_mode.json"
        f.MODELS_DIR = self.tmp / "models"
        f.MODELS_DIR.mkdir(parents=True, exist_ok=True)
        f.UI_EMIT = f._no_ui
        f.UI_MEDIA = None

        rag.DB_PATH = self.dbp
        rag.UPLOADS_DIR = self.tmp / "uploads"
        docs.HOME = self.tmp

        workflows.DB_PATH = self.dbp
        workflows.EXPORTS_DIR = self.tmp / "exports"
        workflows.CONFIRM = lambda k, t: True
        workflows.ON_PANEL = None

        automation.DB_PATH = self.dbp
        automation.SNAPSHOTS_DIR = self.tmp / "snapshots"
        automation.EXPORTS_DIR = self.tmp / "exports"
        automation.TRANSCRIBE_FN = None
        automation.ON_NOTICE = None

        skills.SKILLS_DIR = self.tmp / "skills"
        skills.SOUL_FILE = self.tmp / "SOUL.md"
        skills.WORKSPACE_FILE = self.tmp / "data" / "workspace.json"
        skills.set_active_workspace("genel")

        channels.CONFIG_FILE = self.tmp / "channels.json"
        channels.ON_NOTICE = None
        channels.CHAT_HANDLER = None

        reminders.DB_PATH = self.dbp
        history.DB_PATH = self.dbp
        mind.DB_PATH = self.dbp
        mind.ON_EVENT = None
        mind.BRAIN_FN = None
        mind.CHECK_FN = None

        mcpclient.MANAGER = mcpclient.MCPManager(config_path=self.tmp / "mcp_servers.json")
        mcpclient.CONFIRM = lambda k, t: True

        codews.HOME = self.tmp
        codews.STATE.clear()
        codews.STATE.update({"root": None, "readonly": False})

        gmail.TOKEN_FILE = self.tmp / "missing_google_token.json"
        spotify.TOKEN_FILE = self.tmp / "missing_spotify_token.json"
        workspace.DB_PATH = self.dbp

    def _leave_isolated_sandbox(self):
        with contextlib.suppress(Exception):
            ui.stop()
            ui.handlers.clear()
        for mod, attr, val in reversed(self._saved_globals):
            if mod is codews and attr == "STATE":
                codews.STATE.clear()
                codews.STATE.update(val)
            else:
                setattr(mod, attr, val)
        f.TOOLS.clear()
        f.TOOLS.update(self._saved_tools)
        f.TOOL_SPECS[:] = self._saved_specs
        f.ALL_TOOL_SPECS[:] = self._saved_all_specs
        f.toolroute.SECTIONS["mcp"] = self._saved_mcp_sec
        shutil.rmtree(self.tmp, ignore_errors=True)


# ==============================================================================
# 1. LLAMA_ARGS Flag-Value Pairing & --help Validation Matrix
# ==============================================================================
class TestLlamaArgsProfileMatrix(_IsolatedEnvMixin, unittest.TestCase):
    _VALUE_FLAGS = frozenset({
        "-m", "--host", "--port", "-ngl", "-t", "-fa", "-c", "-ctk", "-ctv",
        "-ub", "-np", "-cram", "--prio", "--poll", "--chat-template-kwargs",
        "--temp", "--top-p", "--top-k", "--min-p", "--n-cpu-moe",
        "--sleep-idle-seconds", "--mmproj", "--slot-save-path", "-md", "-ngld", "--draft-max", "--draft-min",
    })
    _BOOL_FLAGS = frozenset({
        "--jinja", "-kvu", "--no-reasoning-preserve", "--no-repack",
    })
    _HELP_FLAGS: set[str] | None = None

    @classmethod
    def setUpClass(cls):
        exe = BASE / "llama" / "llama-server.exe"
        if exe.is_file():
            proc = subprocess.run(
                [str(exe), "--help"],
                cwd=str(BASE),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            help_text = (proc.stdout or "") + "\n" + (proc.stderr or "")
            cls._HELP_FLAGS = set(re.findall(r"(?<![A-Za-z0-9_-])(-{1,2}[A-Za-z][A-Za-z0-9_-]*)", help_text))

    def setUp(self):
        self._enter_isolated_sandbox("friday_e2e_llama_")
        self._orig_env = {
            k: os.environ.get(k)
            for k in (
                "FRIDAY_GGUF", "FRIDAY_CTX", "FRIDAY_THREADS", "FRIDAY_SLEEP_IDLE",
                "FRIDAY_KV", "FRIDAY_REPACK", "FRIDAY_NCMOE", "FRIDAY_AUTO_SLEEP", "FRIDAY_PERF",
            )
        }
        for k in self._orig_env:
            os.environ.pop(k, None)

        self.m_8b = f.MODELS_DIR / "Qwen3-8B-Q4_K_M.gguf"
        self.m_35b = f.MODELS_DIR / "Qwen3.6-35B-A3B-Uncensored-IQ3_M.gguf"
        self.mmproj = f.MODELS_DIR / "mmproj-Q8_0.gguf"
        self.m_8b.write_bytes(b"GGUF8B" * 8)
        self.m_35b.write_bytes(b"GGUF35B" * 8)
        self.mmproj.write_bytes(b"MMPROJ" * 8)
        f.MMPROJ_FILE = self.mmproj

    def tearDown(self):
        for k, v in self._orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._leave_isolated_sandbox()

    def _validate_flag_pairing(self, args: list[str], ctx_label: str):
        i = 0
        seen_flags = []
        while i < len(args):
            tok = args[i]
            self.assertTrue(tok.startswith("-"), f"[{ctx_label}] Beklenen bayrak, gelen: {tok!r} in {args}")
            seen_flags.append(tok)
            if self._HELP_FLAGS is not None:
                self.assertIn(tok, self._HELP_FLAGS, f"[{ctx_label}] llama-server --help içinde yok: {tok}")
            if tok in self._VALUE_FLAGS:
                self.assertLess(i + 1, len(args), f"[{ctx_label}] {tok} değer bekliyor ama argüman bitti")
                val = args[i + 1]
                self.assertTrue(val != "", f"[{ctx_label}] {tok} boş değer aldı")
                self.assertFalse(
                    val.startswith("-") and not val.lstrip("-").replace(".", "", 1).isdigit(),
                    f"[{ctx_label}] {tok} değer yerine başka bir bayrak aldı: {val!r}",
                )
                if tok == "--chat-template-kwargs":
                    parsed = json.loads(val)
                    self.assertIsInstance(parsed, dict)
                i += 2
            elif tok in self._BOOL_FLAGS:
                if i + 1 < len(args):
                    self.assertTrue(
                        args[i + 1].startswith("-"),
                        f"[{ctx_label}] Mantıksal bayrak {tok} beklenmedik değer aldı: {args[i + 1]!r}",
                    )
                i += 1
            else:
                self.fail(f"[{ctx_label}] Tanınmayan LLAMA_ARGS bayrağı: {tok!r}")
        return seen_flags

    def test_llama_args_matrix_all_modes_autosleep_and_models(self):
        expected_ctx = {"hafif": 32768, "dengeli": 65536, "zirve": 131072}
        expected_sleep = {"hafif": 1200, "dengeli": 1800, "zirve": 0}
        expected_repack = {"hafif": False, "dengeli": True, "zirve": True}

        for model_path, is_moe in ((self.m_8b, False), (self.m_35b, True)):
            f.PERF_FILE.write_text(json.dumps({"gguf": model_path.name}), encoding="utf-8")
            for auto_sleep in (True, False):
                f.apply_auto_sleep(auto_sleep, persist=False)
                for mode in ("hafif", "dengeli", "zirve"):
                    info = f.apply_perf_mode(mode, persist=False, _respect_env=False)
                    args = list(f.LLAMA_ARGS)
                    label = f"model={model_path.name} mode={mode} auto_sleep={auto_sleep}"

                    self._validate_flag_pairing(args, label)
                    self.assertEqual(info["model"], model_path.name, label)
                    self.assertEqual(args[args.index("-m") + 1], str(model_path), label)
                    self.assertEqual(args[args.index("-c") + 1], str(expected_ctx[mode]), label)

                    if is_moe:
                        self.assertIn("--n-cpu-moe", args, label)
                        self.assertTrue(args[args.index("--n-cpu-moe") + 1].isdigit(), label)
                        self.assertIn("--mmproj", args, label)
                        self.assertEqual(args[args.index("--mmproj") + 1], str(self.mmproj), label)
                    else:
                        self.assertNotIn("--n-cpu-moe", args, label)
                        self.assertNotIn("--mmproj", args, label)

                    if expected_repack[mode]:
                        self.assertNotIn("--no-repack", args, label)
                    else:
                        self.assertIn("--no-repack", args, label)

                    if auto_sleep and expected_sleep[mode] > 0:
                        self.assertIn("--sleep-idle-seconds", args, label)
                        self.assertEqual(
                            args[args.index("--sleep-idle-seconds") + 1],
                            str(expected_sleep[mode]),
                            label,
                        )
                    else:
                        self.assertNotIn("--sleep-idle-seconds", args, label)


# ==============================================================================
# 2. Static DOM ID / apiAction / ?demo=1 / </script>==1 / zero backdrop-filter / node --check
# ==============================================================================
class TestStaticHtmlJsParity(unittest.TestCase):
    def _extract_script(self, html_text: str, rel: str) -> str:
        self.assertEqual(html_text.count("</script>"), 1, f"{rel}: </script> sayısı 1 olmalı")
        self.assertNotIn("backdrop-filter", html_text.lower(), f"{rel}: backdrop-filter yasak")
        m = re.search(r"<script>([\s\S]*)</script>", html_text)
        self.assertIsNotNone(m, f"{rel}: <script> bloğu bulunamadı")
        return m.group(1)

    def _assert_dom_ids_exist(self, html_text: str, rel: str):
        declared = set(re.findall(r'''id=["']([^"']+)["']''', html_text))
        referenced = set(re.findall(r'''(?:\$\(|getElementById\()["']([^"']+)["']\)''', html_text))
        missing = sorted(referenced - declared)
        self.assertEqual(missing, [], f"{rel}: tanımsız DOM ID referansları: {missing}")

    def test_index_and_wizard_html_static_parity(self):
        idx_html = (BASE / "ui" / "index.html").read_text(encoding="utf-8")
        wiz_html = (BASE / "ui" / "wizard.html").read_text(encoding="utf-8")

        idx_js = self._extract_script(idx_html, "ui/index.html")
        wiz_js = self._extract_script(wiz_html, "ui/wizard.html")

        self._assert_dom_ids_exist(idx_html, "ui/index.html")
        self._assert_dom_ids_exist(wiz_html, "ui/wizard.html")

        # ?demo=1 sözleşmesi
        self.assertIn("params.get('demo') === '1'", idx_js)
        self.assertIn("if (DEMO) Demo.start();", idx_js)
        self.assertIn("window.FRIDAY_DEMO", idx_js)

        # apiAction -> Demo.action ve uibridge._ACTION_ROUTES paritesi
        api_calls = set(re.findall(r'''apiAction\(\s*["']([^"']+)["']''', idx_js))
        demo_cases = set(re.findall(r'''action\s*===\s*["']([^"']+)["']''', idx_js))
        backend_routes = set(uibridge._ACTION_ROUTES.keys()) | {"mail_list", "mail_open"}

        self.assertGreaterEqual(len(api_calls), 70)
        self.assertEqual(sorted(api_calls - demo_cases), [], "apiAction çağrısı Demo.action içinde eksik")
        self.assertEqual(sorted(api_calls - backend_routes), [], "apiAction çağrısı uibridge rotalarında eksik")
        self.assertEqual(sorted(demo_cases - backend_routes), [], "demoAction rotası uibridge rotalarında eksik")

        # wizard.html fetch uç noktaları wizard.py içinde tanımlı olmalı
        wiz_fetches = set(re.findall(r'''["'](/api/[a-z0-9_/]+)["']''', wiz_js))
        wiz_py = (BASE / "wizard.py").read_text(encoding="utf-8")
        for ep in sorted(wiz_fetches):
            self.assertIn(f'"{ep}"', wiz_py, f"wizard.py içinde eksik uç nokta: {ep}")

        # node --check
        node_exe = shutil.which("node")
        if not node_exe:
            self.skipTest("node yürütücüsü bulunamadı")
        for rel, js_code in (("ui/index.html", idx_js), ("ui/wizard.html", wiz_js)):
            with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
                tf.write(js_code)
                js_path = Path(tf.name)
            try:
                proc = subprocess.run(
                    [node_exe, "--check", str(js_path)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=15,
                )
                self.assertEqual(proc.returncode, 0, f"{rel} node --check hatası:\n{proc.stderr}")
            finally:
                js_path.unlink(missing_ok=True)


# ==============================================================================
# 3. Full uibridge._ACTION_ROUTES Response-Shape Smoke Matrix
# ==============================================================================
class TestUiBridgeActionRoutesMatrix(_IsolatedEnvMixin, unittest.TestCase):
    def setUp(self):
        self._enter_isolated_sandbox("friday_e2e_routes_")

        # Gerçek DB bağlantısı aç (izole self.dbp)
        self.conn = f.db() if hasattr(f, "db") else None
        # friday.DB'yi geçici dosya veritabanına çevir (history.* fonksiyonları F.DB ile çalışır)
        self._test_db = sqlite3.connect(str(self.dbp), check_same_thread=False)
        self._test_db.execute("PRAGMA busy_timeout=5000")
        history.ensure_chats(self._test_db)
        f.DB = self._test_db
        f.BACKEND = "llamacpp"

        # Dummy GGUF + perf_mode
        (f.MODELS_DIR / "Qwen3.6-35B-A3B-Uncensored-IQ3_M.gguf").write_bytes(b"GGUF" * 8)

        # Dummy proje klasörü (code_open/symbols/git/tests)
        self.proj = self.tmp / "sample_proj"
        self.proj.mkdir(parents=True, exist_ok=True)
        (self.proj / "app.py").write_text("def hello():\n    return 'ok'\n", encoding="utf-8")

        # Dummy snapshot dosyası
        self.snap_target = self.tmp / "snap_doc.txt"
        self.snap_target.write_text("snapshot ilk içerik", encoding="utf-8")
        self.snap = automation.create_snapshot(str(self.snap_target), note="test")

        # Dummy session (chat_* testleri için)
        self.fake_session = types.SimpleNamespace(
            chat_id=None,
            chat_title="",
            new_chat=lambda: setattr(self.fake_session, "chat_id", None),
            resume_chat=lambda cid: {"id": cid, "title": "Test Sohbet", "messages": []},
        )
        # Yerinde değiştir ve geri al: friday.LIVE ile persons.LIVE aynı sözlük kalmalı (yenisi atanırsa sonraki
        # test dosyalarında tanıştırma kamerayı/sesi göremez)
        live = mock.patch.dict(f.LIVE, {"session": self.fake_session,
                                        "watcher": types.SimpleNamespace(reset_camera=lambda: None)}, clear=True)
        live.start()
        self.addCleanup(live.stop)

        # Harici I/O / OS / ağ çağrılarını mock'la
        self.patches = [
            mock.patch.object(desktop, "media", lambda k: f"ok:{k}"),
            mock.patch.object(desktop, "set_volume", lambda lv: f"Ses %{lv}"),
            mock.patch.object(desktop, "_spotify_title", lambda: "Artist - Song"),
            mock.patch.object(uibridge, "_pc_volume_get", lambda: {"level": 45, "muted": False}),
            mock.patch.object(spotify, "_api", lambda m, p, **kw: {"items": [], "is_playing": False}),
            mock.patch.object(spotify, "spotify_play", lambda q, **kw: f"Çalıyor: {q}"),
            mock.patch.object(spotify, "spotify_queue", lambda q: f"Sırada: {q}"),
            mock.patch.object(gmail, "_api", lambda m, p, **kw: {"messages": [], "resultSizeEstimate": 0, "payload": {}, "labelIds": []}),
            mock.patch.object(gmail, "google_events", lambda d="7": "Önümüzdeki 7 gün içinde etkinlik yok."),
            mock.patch.object(gmail, "google_add_event", lambda s, t, d="60": f"Eklendi: {t}"),
            mock.patch.object(gmail, "set_phone_alarm", lambda tm, lb="Alarm": f"Alarm: {tm}"),
            mock.patch.object(bridge, "phone_do", lambda sub, arg="": f"phone:{sub}"),
            mock.patch.object(f, "_ps", lambda cmd: "70"),
            mock.patch.object(f, "_find_app", lambda name: ("Not Defteri", "notepad.exe")),
            mock.patch.object(f, "launch_app", lambda target: None),
            mock.patch.object(f, "get_clipboard", lambda: "pano içeriği"),
            mock.patch.object(f, "take_photo", lambda show=True: "Fotoğraf çekildi"),
            mock.patch.object(f, "lock_workstation", lambda: None),
            mock.patch.object(f, "llama_up", lambda: False),
            mock.patch.object(f, "stop_brain", lambda: None),
            mock.patch.object(f, "ram_percent", lambda: 55.0),
            mock.patch.object(codews, "code_git", lambda sub, arg="": "On branch main"),
            mock.patch.object(codews, "run_tests", lambda cmd="": "Ran 1 test in 0.01s\nOK"),
            mock.patch.object(mind, "run_cognitive_cycle", lambda topic="", force=True: {"ok": True, "ran": True, "summary": "ok"}),
            mock.patch.object(mind, "resolve_action", lambda aid, approve=True: {"ok": True, "message": "ok"}),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        with contextlib.suppress(Exception):
            self._test_db.close()
        self._leave_isolated_sandbox()

    def test_every_action_route_returns_valid_json_shape(self):
        # Ön hazırlık: gerçek izole DB kayıtları oluştur (silme/onay/listeleme yolları ok=True dönsün)
        (gmail.TOKEN_FILE).write_text("{}", encoding="utf-8")
        (spotify.TOKEN_FILE).write_text("{}", encoding="utf-8")

        chat = history.create_chat(f.DB, "Matris Sohbet")
        cid = chat["id"]

        rem_msg = reminders.set_reminder("25", "Matris hatırlatma")
        self.assertIn("Hatırlatıcı kuruldu", rem_msg)
        rem_list = uibridge.ui_action("reminders_list", {})
        rem_id = rem_list["data"]["items"][0]["id"]

        rag_info = rag.index_text("Kurumsal fiyat listesi 14500 TRY", title="fiyat.txt", workspace="genel")
        inv = workflows.draft_invoice_data(
            customer="Matris Ltd.", tax_id="1234567890",
            items=[{"name": "Danışmanlık", "qty": 1, "unit_price": 1000}],
            vat_rate=20, currency="TRY",
        )
        inv2 = workflows.draft_invoice_data(
            customer="Matris Cancel Ltd.", tax_id="1234567890",
            items=[{"name": "Kalem", "qty": 1, "unit_price": 100}],
            vat_rate=20, currency="TRY",
        )
        wf = workflows.create_workflow_data(name="Matris Akış", steps=[{"type": "audit_note", "text": "test"}], require_approval=False)

        watch_dir = self.tmp / "watch_in"
        watch_dir.mkdir(exist_ok=True)
        (watch_dir / "not.txt").write_text("izlenen dosya", encoding="utf-8")
        watch_rule = automation.add_watch_rule(str(watch_dir), mode="rag_index", workspace="genel")

        th = mind.add_focus_thread("Matris odak konusu", priority=3)

        # Tüm _ACTION_ROUTES + mail_list + mail_open için argüman tablosu
        action_args = {
            "claude_status": {},
            "claude_enable": {"enabled": False},
            "claude_route": {"route": "friday"},
            "media": {"key": "playpause"},
            "pc_volume_get": {},
            "pc_volume_set": {"level": 40},
            "spotify_now": {},
            "spotify_playlists": {},
            "spotify_play": {"query": "Lo-Fi", "kind": "playlist"},
            "spotify_queue": {"query": "Song"},
            "mail_list": {"query": "is:unread", "count": 5},
            "mail_open": {"id": "msg1234"},
            "calendar_list": {"days": 7},
            "calendar_add": {"start": "2026-12-01 10:00", "title": "Matris Toplantı", "duration": 30},
            "reminders_list": {},
            "reminder_add": {"when": "30", "text": "İkinci hatırlatma"},
            "reminder_cancel": {"id": rem_id},
            "phone_status": {},
            "phone_do": {"sub": "battery", "arg": ""},
            "phone_alarm": {"times": "08:00", "label": "Sabah"},
            "phone_pair": {},
            "remote_health": {},
            "call_setup_start": {},
            "call_setup_status": {},
            "answer_get": {},
            "answer_set": {"on": True, "dnd_auto": True},
            "brightness_get": {},
            "brightness_set": {"level": 65},
            "open_app": {"name": "notepad"},
            "clipboard_get": {},
            "take_photo": {"show": False},
            "camera_reset": {},
            "lock_pc": {"confirmed": True},
            "code_open": {"path": str(self.proj)},
            "code_status": {},
            "code_symbols": {},
            "code_git": {"sub": "status"},
            "code_tests": {},
            "brain_status": {},
            "auto_sleep_set": {"enabled": True},
            "perf_mode": {"mode": "hafif"},
            "brain_unload": {},
            "effort_get": {},
            "effort_set": {"level": "medium"},
            "code_mode_set": {"enabled": False},
            "fast_low_set": {"enabled": False},
            "chat_list": {"limit": 10},
            "chat_rename": {"id": cid, "title": "Yeni Ad"},
            "chat_resume": {"id": cid},
            "chat_new": {},
            "chat_delete": {"id": cid},
            "mcp_list": {},
            "mcp_add": {"name": "demo_srv", "transport": "stdio", "command": sys.executable, "args": ["-V"], "trust": "ask"},
            "mcp_toggle": {"name": "demo_srv", "enabled": False},
            "mcp_reload": {},
            "mcp_remove": {"name": "demo_srv"},
            "rag_list": {},
            "rag_search": {"query": "fiyat", "top_k": 3},
            "rag_delete": {"id": rag_info["doc_id"]},
            "invoice_list": {},
            "invoice_draft": {"customer": "Taslak A.Ş.", "tax_id": "1234567890", "items": [{"name": "Hizmet", "qty": 1, "unit_price": 500}]},
            "invoice_approve": {"id": inv["id"]},
            "invoice_cancel": {"id": inv2["id"]},
            "workflow_list": {},
            "workflow_create": {"name": "Yeni Akış", "steps": [{"type": "audit_note", "text": "x"}]},
            "workflow_toggle": {"id": wf["id"], "enabled": True},
            "workflow_run": {"id": wf["id"]},
            "workflow_delete": {"id": wf["id"]},
            "audit_recent": {"limit": 10},
            "workspace_list": {},
            "workspace_set": {"name": "genel"},
            "skill_list": {},
            "skill_save": {"slug": "matris-test", "title": "Matris", "instructions": "Test talimatı", "triggers": "matris"},
            "soul_get": {},
            "soul_save": {"text": "# Test SOUL\nKısa ve net yanıt ver."},
            "watch_list": {},
            "watch_add": {"folder": str(watch_dir), "mode": "rag_index", "workspace": "genel"},
            "watch_scan_now": {},
            "watch_remove": {"id": watch_rule["id"]},
            "snapshot_list": {"limit": 10},
            "snapshot_restore": {"id": self.snap["id"]},
            "telegram_status": {},
            "telegram_save": {"bot_token": "123456:ABCDEF", "owner_chat_id": "998877", "enabled": True},
            "briefing_now": {},
            "roi_summary": {},
            "export_accounting_csv": {"status": "approved"},
            "mind_state": {},
            "mind_think_now": {"topic": "Matris"},
            "mind_focus_add": {"topic": "İkinci konu", "priority": 2},
            "mind_thread_dismiss": {"id": th["id"]},
            "mind_action_resolve": {"id": "ma_dummy", "approve": True},
        }

        expected_all = set(uibridge._ACTION_ROUTES.keys()) | {"mail_list", "mail_open"}
        self.assertEqual(set(action_args.keys()), expected_all, "Matris tüm rotaları kapsamalı")

        # mcp_add canlı bağlantı açmasın diye sync/connect'i hafif tut
        with mock.patch.object(mcpclient.MCPManager, "add_server", lambda self_m, name, **kw: {
            "name": name, "tool_count": 0, "enabled": True
        }), mock.patch.object(mcpclient.MCPManager, "toggle_server", lambda self_m, name, en: {
            "name": name, "enabled": en
        }), mock.patch.object(mcpclient.MCPManager, "remove_server", lambda self_m, name: True),                 mock.patch.object(callsetup, "start", return_value=True),                 mock.patch.object(wacall, "SETTINGS", self.tmp / "wacall.json"):  # gerçek kurulum / ayar dosyası değişmesin
            for act, args in action_args.items():
                res = uibridge.ui_action(act, args)
                self.assertIsInstance(res, dict, f"{act}: dict dönmeli")
                self.assertIn("ok", res, f"{act}: 'ok' anahtarı yok")
                self.assertIsInstance(res["ok"], bool, f"{act}: 'ok' bool olmalı")
                json.dumps(res, ensure_ascii=False)  # JSON serileştirilebilirlik
                self.assertTrue(res["ok"], f"{act} beklenmedik hata döndürdü: {res}")
                self.assertTrue("data" in res or "message" in res, f"{act}: data veya message bekleniyordu")

        # Bilinmeyen işlem
        unk = uibridge.ui_action("nonexistent_action_xyz", {})
        self.assertFalse(unk["ok"])
        self.assertEqual(unk["status"], 400)


# ==============================================================================
# 4. Real File Format Upload & Extraction Matrix
# ==============================================================================
class TestRealFileFormatUploadMatrix(_IsolatedEnvMixin, unittest.TestCase):
    def setUp(self):
        self._enter_isolated_sandbox("friday_e2e_upload_")
        self.url = ui.start(ports=[0])
        self.port = int(self.url.split(":")[2].split("/")[0])
        self.token = self.url.split("t=")[1]
        ui.handlers["upload"] = uibridge.ui_upload
        f.UI_EMIT = ui.emit
        f.UI_MEDIA = ui.add_media

    def tearDown(self):
        self._leave_isolated_sandbox()

    def _upload_http(self, name: str, mime: str, raw_bytes: bytes, token: str | None = None):
        hdrs = {"X-Friday-Token": self.token if token is None else token}
        return _http_json(
            self.port, "POST", "/api/upload",
            body={"name": name, "mime": mime, "data_b64": base64.b64encode(raw_bytes).decode("ascii")},
            headers=hdrs,
        )

    def test_all_supported_formats_and_security_rejections(self):
        # 1) Metin tabanlı belgeler (.txt, .csv, .json, .md)
        samples = [
            ("notlar.txt", "text/plain", "Türkçe ŞĞÜÖÇİ ı test içeriği 2026".encode("utf-8"), "ŞĞÜÖÇİ"),
            ("tablo.csv", "text/csv", "urun;tutar\nKalem;150\nDefter;250\n".encode("utf-8"), "toplam 400"),
            ("veri.json", "application/json", json.dumps({"proje": "FRIDAY", "aktif": True}).encode("utf-8"), "FRIDAY"),
            ("readme.md", "text/markdown", "# Başlık\n- Madde alfa\n- Madde beta\n".encode("utf-8"), "Madde alfa"),
        ]

        # 2) .docx (python-docx)
        try:
            import docx as docx_lib
            doc = docx_lib.Document()
            doc.add_heading("Kurumsal Rapor", level=1)
            doc.add_paragraph("DOCX içerik doğrulama paragrafı")
            bio = io.BytesIO()
            doc.save(bio)
            samples.append(("rapor.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                            bio.getvalue(), "DOCX içerik doğrulama"))
        except ImportError:
            pass

        # 3) .xlsx (openpyxl)
        try:
            import openpyxl
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Fiyatlar"
            ws.append(["Urun", "Fiyat"])
            ws.append(["Sunucu", 4200])
            bio = io.BytesIO()
            wb.save(bio)
            samples.append(("fiyatlar.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            bio.getvalue(), "Sunucu"))
        except ImportError:
            pass

        # 4) .pdf (gerçek metin içeren geçerli PDF 1.4)
        samples.append(("sozlesme.pdf", "application/pdf", _make_minimal_text_pdf("Merhaba FRIDAY PDF 2026"), "FRIDAY PDF"))

        for fname, mime, payload, expected_kw in samples:
            status, body = self._upload_http(fname, mime, payload)
            self.assertEqual(status, 200, f"{fname} upload başarısız: {body}")
            self.assertTrue(body["ok"], f"{fname}: {body}")
            self.assertEqual(body["data"]["kind"], "doc")
            self.assertGreaterEqual(body["data"]["chunks"], 1)
            hits = rag.search(expected_kw, top_k=3, workspace="genel")
            self.assertTrue(hits, f"{fname} RAG aramasında bulunamadı ({expected_kw})")

        # 5) .png (Pillow) + panel/media uç noktası
        from PIL import Image
        img = Image.new("RGB", (64, 48), (12, 180, 240))
        img_buf = io.BytesIO()
        img.save(img_buf, format="PNG")
        st_png, body_png = self._upload_http("ekran.png", "image/png", img_buf.getvalue())
        self.assertEqual(st_png, 200, body_png)
        self.assertEqual(body_png["data"]["kind"], "image")
        self.assertTrue(ui._media, "PNG yükleme medya deposuna eklemeli")
        media_id = next(reversed(ui._media.keys()))
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", f"/api/media/{media_id}?t={self.token}", headers={"Host": f"127.0.0.1:{self.port}"})
        mr = conn.getresponse()
        mbytes = mr.read()
        conn.close()
        self.assertEqual(mr.status, 200)
        self.assertGreater(len(mbytes), 100)

        # 6) 16 kHz mono PCM .wav (gerçek _decode_audio_to_float32 yolu çalışır; yalnızca model inference mock'lanır)
        decoded_shapes = []

        class _FakeWhisper:
            def transcribe(self, audio_np, language="tr"):
                decoded_shapes.append((audio_np.dtype.name, len(audio_np)))
                return [types.SimpleNamespace(text="Toplantı kararı: VKN 1234567890 için 2500 TRY fatura kesilecek.")], None

        wav_bytes = _make_wav_16k_mono(0.25)
        with mock.patch.object(automation, "_get_whisper_model", return_value=_FakeWhisper()):
            st_wav, body_wav = self._upload_http("toplanti.wav", "audio/wav", wav_bytes)
        self.assertEqual(st_wav, 200, body_wav)
        self.assertEqual(body_wav["data"]["kind"], "audio")
        self.assertEqual(decoded_shapes, [("float32", 4000)])
        self.assertTrue(rag.search("2500 TRY", top_k=3, workspace="genel"))

        # 7) Gizli .env reddi
        st_env, body_env = self._upload_http(".env", "text/plain", b"OPENAI_API_KEY=secret123")
        self.assertIn(st_env, (400, 403))
        self.assertFalse(body_env["ok"])
        self.assertFalse(any(p.name.endswith(".env") for p in rag.UPLOADS_DIR.glob("*")))

        # 8) 403 yetkisiz istek (geçersiz token)
        st_403, body_403 = self._upload_http("yetkisiz.txt", "text/plain", b"merhaba", token="wrong-token")
        self.assertEqual(st_403, 403)
        self.assertFalse(body_403["ok"])

        # 9) 413 boyut aşımı reddi
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(
            "POST", "/api/upload", b"{}",
            {
                "Host": f"127.0.0.1:{self.port}",
                "X-Friday-Token": self.token,
                "Content-Type": "application/json",
                "Content-Length": str(ui.MAX_UPLOAD_BODY + 1024),
            },
        )
        r413 = conn.getresponse()
        r413.read()
        conn.close()
        self.assertEqual(r413.status, 413)


# ==============================================================================
# 5. Playwright Headless Chromium Live Smoke Test
# ==============================================================================
class TestPlaywrightLiveBrowserSmoke(_IsolatedEnvMixin, unittest.TestCase):
    @classmethod
    def _launch_browser(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise unittest.SkipTest(f"Playwright kurulu değil: {exc}") from exc

        pw = sync_playwright().start()
        last_err = None
        try:
            exe_path = getattr(pw.chromium, "executable_path", "")
            attempts = []
            if exe_path and os.path.isfile(exe_path):
                attempts.append({"headless": True})
            attempts.append({"channel": "msedge", "headless": True})
            if not exe_path or not os.path.isfile(exe_path):
                attempts.append({"headless": True})

            for kwargs in attempts:
                try:
                    browser = pw.chromium.launch(**kwargs)
                    return pw, browser
                except Exception as exc:
                    last_err = exc
                    with contextlib.suppress(Exception):
                        pw.stop()
                    pw = sync_playwright().start()
        except Exception as exc:
            last_err = exc
        with contextlib.suppress(Exception):
            pw.stop()
        raise unittest.SkipTest(f"Chromium/Edge headless başlatılamadı: {last_err}")

    def setUp(self):
        self._enter_isolated_sandbox("friday_e2e_pw_")

    def tearDown(self):
        self._leave_isolated_sandbox()

    def _run_page_smoke(self, browser, url: str, check_fn):
        page_errors = []
        console_errors = []
        context = browser.new_context()
        page = context.new_page()
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=15000)
            check_fn(page)
            self.assertEqual(page_errors, [], f"pageerror oluştu ({url}): {page_errors}")
            self.assertEqual(console_errors, [], f"console.error oluştu ({url}): {console_errors}")
        finally:
            context.close()

    def test_playwright_index_demo_live_and_wizard(self):
        pw, browser = self._launch_browser()
        try:
            # A) ui/index.html: canlı port=0 sunucu + ?demo=1 + canlı SSE ?t=
            received_msgs = []
            ui_url = ui.start(ports=[0])
            port = int(ui_url.split(":")[2].split("/")[0])
            ui.handlers["send"] = lambda txt: received_msgs.append(txt) or None
            ui.handlers["action"] = lambda act, args: {
                "ok": True,
                "data": {
                    "level": "medium", "code_mode": False, "fast_low": False,
                    "levels": [], "muted": False, "connected": False, "playing": False,
                    "text": "Hazır", "threads": [], "insights": [], "actions": [],
                },
            }

            # ?demo=1 smoke
            def _check_demo(page):
                page.wait_for_selector('#conn[data-s="open"]', timeout=5000)
                self.assertIn("Demo", page.inner_text("#connLabel"))
                page.fill("#input", "Merhaba demo smoke testi")
                page.click("#sendBtn")
                page.wait_for_selector(".msg.assistant", timeout=5000)
                page.click("#hubBtn")
                page.wait_for_selector('#hub:not([hidden])', timeout=5000)

            self._run_page_smoke(browser, f"http://127.0.0.1:{port}/?demo=1", _check_demo)

            # Canlı SSE ?t=<token> smoke
            def _check_live(page):
                page.wait_for_selector('#conn[data-s="open"]', timeout=5000)
                self.assertIn("Bağlı", page.inner_text("#connLabel"))
                page.fill("#input", "Canlı SSE kontrol")
                page.click("#sendBtn")
                page.wait_for_timeout(150)

            self._run_page_smoke(browser, ui_url, _check_live)
            self.assertEqual(received_msgs, ["Canlı SSE kontrol"])

            # B) ui/wizard.html: izole WizardServer(port=0)
            wiz_dir = self.tmp / "wiz_root"
            (wiz_dir / "models").mkdir(parents=True)
            (wiz_dir / "voices").mkdir(parents=True)
            (wiz_dir / "ui").mkdir(parents=True)
            shutil.copyfile(BASE / "ui" / "wizard.html", wiz_dir / "ui" / "wizard.html")
            shutil.copyfile(BASE / "mcp_servers.example.json", wiz_dir / "mcp_servers.example.json")
            shutil.copyfile(BASE / ".gitignore", wiz_dir / ".gitignore")
            for rel in ("friday.py", "turn.py", "guard.py", "ui.py", "uibridge.py",
                        "mcpclient.py", "rag.py", "workflows.py", "voice.py", "overhear.py", "wizard.py"):
                shutil.copyfile(BASE / rel, wiz_dir / rel)
            (wiz_dir / "plugins").mkdir()
            shutil.copyfile(BASE / "plugins" / "erp_demo_mcp.py", wiz_dir / "plugins" / "erp_demo_mcp.py")

            srv = wizard.WizardServer(("127.0.0.1", 0), base=wiz_dir, allow_local=True, enable_launch=False)
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                def _check_wiz(page):
                    page.wait_for_selector("#step1.active", timeout=5000)
                    page.wait_for_selector("#wizModelGrid .card", state="attached", timeout=5000)
                    page.click('.step-pill[data-step="2"]')
                    page.wait_for_selector("#step2.active", timeout=3000)
                    page.wait_for_selector("#wizModelGrid .card", timeout=5000)
                    page.wait_for_selector("#wizAddonGrid .card", timeout=5000)
                    self.assertGreaterEqual(page.locator("#wizModelGrid .card").count(), 3)

                self._run_page_smoke(browser, f"http://127.0.0.1:{srv.port}/", _check_wiz)
            finally:
                srv.shutdown()
                srv.server_close()
        finally:
            browser.close()
            pw.stop()


# ==============================================================================
# 6. Phase 2 Swarm Fix Regression Tests
# ==============================================================================
class TestPhase2SwarmRegressions(_IsolatedEnvMixin, unittest.TestCase):
    def setUp(self):
        self._enter_isolated_sandbox("friday_e2e_p2_")

    def tearDown(self):
        self._leave_isolated_sandbox()

    def test_ui_http11_full_index_html_delivery_5x(self):
        url = ui.start(ports=[0])
        base_url = url.split("?")[0]
        expected = ui.PAGE.read_bytes()
        self.assertGreater(len(expected), 285000)
        for i in range(5):
            with urllib.request.urlopen(base_url, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = resp.read()
            self.assertEqual(len(body), len(expected), f"İstek #{i + 1} kesildi: {len(body)} != {len(expected)}")
            self.assertIn(b"</html>", body)

    def test_index_html_toast_zindex_and_panel_inner_btn_rules(self):
        html_txt = (BASE / "ui" / "index.html").read_text(encoding="utf-8")
        m_toast = re.search(r"\.toasts\s*\{[^}]*z-index:\s*(\d+)", html_txt)
        m_hub = re.search(r"\.hub\s*\{[^}]*z-index:\s*(\d+)", html_txt)
        self.assertIsNotNone(m_toast)
        self.assertIsNotNone(m_hub)
        self.assertGreater(int(m_toast.group(1)), int(m_hub.group(1)))
        self.assertRegex(
            html_txt,
            r"@media\s*\(max-width:\s*1520px\)\s*\{[\s\S]*?body\.panel-open\s+\.inner-btn",
        )

    def test_uibridge_upload_env_bypass_and_corrupt_png_cleanup(self):
        rag.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
        for bad_name in (".env", ".env.txt", " .env "):
            res = uibridge.ui_upload(bad_name, "text/plain", b"SECRET=1")
            self.assertFalse(res["ok"], bad_name)
        res_png = uibridge.ui_upload("bozuk.png", "image/png", b"NOT_A_VALID_PNG_IMAGE")
        self.assertFalse(res_png["ok"])
        self.assertEqual(list(rag.UPLOADS_DIR.glob("*")), [], "Bozuk veya gizli yüklemeden artık dosya kalmamalı")

    def test_workspace_secret_filter_and_rag_strict_isolation(self):
        ws_dir = self.tmp / "ws_proj"
        ws_dir.mkdir(parents=True)
        (ws_dir / ".env").write_text("API_KEY=gizli_env_123", encoding="utf-8")
        (ws_dir / "credentials.json").write_text('{"client_secret": "gizli_cred"}', encoding="utf-8")
        (ws_dir / "google_token.json").write_text('{"refresh_token": "gizli_tok"}', encoding="utf-8")
        (ws_dir / "notlar.txt").write_text("Halka açık proje notu ZEBRA_WS", encoding="utf-8")

        found = workspace.find_files(str(ws_dir))
        self.assertIn("notlar.txt", found)
        for sec in (".env", "credentials.json", "google_token.json"):
            self.assertNotIn(sec, found)

        searched = workspace.search_code(str(ws_dir), "gizli_")
        self.assertEqual(searched, "Eşleşme yok.")

        idx_out = workspace.index_documents(str(ws_dir))
        self.assertIn("1 yeni/değişen", idx_out)
        sec_res = workspace.search_documents("gizli_cred")
        self.assertNotIn("gizli_cred", sec_res)
        self.assertIn("bulunamadı", sec_res)
        self.assertIn("ZEBRA_WS", workspace.search_documents("ZEBRA_WS"))

        # RAG strict workspace izolasyonu
        rag.index_text("Muhasebe gizli KDV 987654", title="muh.txt", workspace="muhasebe")
        rag.index_text("Kişisel tatil planı", title="kis.txt", workspace="kisisel")
        self.assertEqual(rag.search("987654", workspace="kisisel"), [])
        hits = rag.search("987654", workspace="muhasebe")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["workspace"], "muhasebe")

    def test_workflows_fmt_dec_non_scientific(self):
        inv = workflows.draft_invoice_data(
            customer="Bilimsel Test A.Ş.",
            tax_id="1234567890",
            items=[{"name": "Danışmanlık", "qty": 10, "unit_price": 100}],
            vat_rate=20,
            currency="TRY",
        )
        self.assertEqual(inv["vat_rate"], "20")
        self.assertEqual(inv["items"][0]["qty"], "10")
        self.assertNotIn("E+", inv["vat_rate"])
        self.assertNotIn("E+", inv["items"][0]["qty"])

    def test_codews_copy_blocks_out_of_root_link_and_selfdev_nonzero_rc(self):
        proj = self.tmp / "cw_proj"
        ext = self.tmp / "outside_secret"
        proj.mkdir()
        ext.mkdir()
        (proj / "main.py").write_text("x = 1\n", encoding="utf-8")
        (ext / "gizli.txt").write_text("dışarı", encoding="utf-8")

        self.assertIn("Proje:", codews.open_project(str(proj)))
        link_path = proj / "ext_junc"
        # Windows'ta mklink /J yönetici izni gerektirmez
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(ext)],
            capture_output=True, text=True, timeout=10,
        )
        if proc.returncode == 0 and link_path.exists():
            res = codews.code_file_op("copy", "ext_junc", "kopya")
            self.assertTrue(
                "kopyalanamaz" in res.lower() or "aktif projenin" in res.lower(),
                f"Beklenen güvenlik reddi alınamadı: {res}",
            )
            self.assertFalse((proj / "kopya").exists())
            sub = proj / "sub"
            sub.mkdir()
            sub_link = sub / "inner_junc"
            subprocess.run(["cmd", "/c", "mklink", "/J", str(sub_link), str(ext)], capture_output=True, timeout=10)
            if sub_link.exists():
                res2 = codews.code_file_op("copy", "sub", "sub_kopya")
                self.assertIn("kopyalanamaz", res2.lower())
                self.assertFalse((proj / "sub_kopya").exists())
        else:
            with mock.patch.object(codews, "_is_link_or_junction", return_value=True):
                msg = codews._check_copy_tree(proj / "main.py", proj.resolve())
                self.assertIn("kopyalanamaz", msg.lower())

        # selfdev._run_tests ERROR:/FAIL: satırı olmadan nonzero rc'de başarısız saymalı
        selfdev.TEST_CMD = [sys.executable, "-c", "print('plain failure'); raise SystemExit(2)"]
        bad, _ = selfdev._run_tests(proj, self.tmp, 10)
        self.assertIn("exit_code_2", bad)

    def test_mcpclient_and_erp_demo_non_dict_params_and_respawn(self):
        db_erp = self.tmp / "erp_p2.db"
        err_resp = erp_demo_mcp._handle_request(db_erp, {
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": ["bad_list"],
        })
        self.assertEqual(err_resp["error"]["code"], -32602)

        mgr = mcpclient.MCPManager(config_path=self.tmp / "mcp_respawn.json")
        try:
            srv = mgr.add_server(
                "erp_p2", transport="stdio", command=sys.executable,
                args=[str(BASE / "plugins" / "erp_demo_mcp.py"), "--db", str(db_erp)],
                trust="allow", enabled=True,
            )
            self.assertTrue(srv["connected"])
            rec = mgr._servers["erp_p2"]
            proc = rec["transport"].proc
            proc.kill()
            proc.wait(timeout=5)

            listed = mgr.list_servers()
            self.assertFalse(listed[0]["connected"])

            # call_tool ölü boruyu algılayıp bir kez yeniden başlatmalı
            out = mgr.call_tool("mcp_erp_p2__cari_ara", q="Yıldız")
            data = json.loads(out)
            self.assertGreaterEqual(data["count"], 1)
        finally:
            mgr.disconnect_all()

    def test_voice_nan_identify_turkish_hallucinations_and_reminders_dot(self):
        vdir = self.tmp / "voices"
        vdir.mkdir()
        voice.PROFILE = vdir / "sahip.npy"
        voice.BANK = vdir / "sahip_bank.npy"
        np.save(voice.PROFILE, np.array([np.nan, 0.5, 0.5], dtype=np.float32))
        np.save(vdir / "misafir.npy", np.array([1.0, 0.0], dtype=np.float32))  # yanlış boyut

        self.assertNotIn("owner", voice._profiles())
        with mock.patch.object(voice, "_embed", return_value=np.array([1.0, 0.0, 0.0], dtype=np.float32)):
            pid, score = voice.identify(np.ones(voice.RATE, dtype=np.int16))
        self.assertIsNone(pid)
        self.assertIsNone(score)

        # Türkçe büyük harfli halüsinasyon katlama (İ/Ş/Ü)
        fake_seg = types.SimpleNamespace(text="ALTYAZI TEŞEKKÜRLER")
        fake_whisper = types.SimpleNamespace(transcribe=lambda *a, **k: ([fake_seg], None))
        with mock.patch.object(voice, "record", return_value=np.ones(voice.RATE, dtype=np.int16)), \
             mock.patch.object(voice, "_load_whisper", return_value=fake_whisper):
            self.assertEqual(voice.listen(verify=False), "")

        # reminders "25 dk." + bağlantı kapatma (Windows unlink serbest)
        rem_db = self.tmp / "rem_p2.db"
        reminders.DB_PATH = rem_db
        out = reminders.set_reminder("25 dk.", "Noktalı test")
        self.assertTrue(out.startswith("Hatırlatıcı kuruldu:"), out)
        self.assertIn("Noktalı test", reminders.list_reminders())
        rem_db.unlink()  # açık SQLite handle kalmadıysa hata vermez

    def test_mind_invalid_reminder_false_and_toolroute_multimodal_efor(self):
        # Geçersiz tarihli reminder -> mind.resolve_action ok=False döndürmeli
        with contextlib.closing(mind._db()) as db:
            db.execute(
                "INSERT INTO mind_actions (id, ts, thread_id, kind, title, payload_json, rationale, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')",
                ("ma_bad_rem", "2026-11-30T01:00:00", "mt_1", "reminder", "Kontrol",
                 json.dumps({"when": "yarın sabah", "text": "Kontrol"}), "test"),
            )
            db.commit()
        res = mind.resolve_action("ma_bad_rem", approve=True)
        self.assertFalse(res["ok"])
        self.assertNotEqual(res["status"], "approved")

        # toolroute multimodal list + [Efor: XHigh] izolasyonu
        self.assertEqual(toolroute.fold([{"type": "text", "text": "Şarkı"}]), "sarki")
        secs = toolroute.history_sections([
            {"role": "user", "content": [{"type": "text", "text": "merhaba\n\n[Efor: XHigh — derin düşün]"}]}
        ])
        self.assertNotIn("tasks", secs)
        self.assertNotIn("mind", secs)

    def test_wizard_api_state_token_411_413_and_bat_crlf_sequential(self):
        wiz_dir = self.tmp / "wiz_p2"
        (wiz_dir / "models").mkdir(parents=True)
        (wiz_dir / "voices").mkdir(parents=True)
        (wiz_dir / "ui").mkdir(parents=True)
        shutil.copyfile(BASE / "ui" / "wizard.html", wiz_dir / "ui" / "wizard.html")
        shutil.copyfile(BASE / "mcp_servers.example.json", wiz_dir / "mcp_servers.example.json")
        shutil.copyfile(BASE / ".gitignore", wiz_dir / ".gitignore")
        for rel in ("friday.py", "turn.py", "guard.py", "ui.py", "uibridge.py",
                    "mcpclient.py", "rag.py", "workflows.py", "voice.py", "overhear.py", "wizard.py"):
            shutil.copyfile(BASE / rel, wiz_dir / rel)
        (wiz_dir / "plugins").mkdir()
        shutil.copyfile(BASE / "plugins" / "erp_demo_mcp.py", wiz_dir / "plugins" / "erp_demo_mcp.py")

        srv = wizard.WizardServer(("127.0.0.1", 0), base=wiz_dir, allow_local=True, enable_launch=False)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            st_no_tok, _ = _http_json(srv.port, "GET", "/api/state")
            self.assertEqual(st_no_tok, 403)
            st_ok, body_ok = _http_json(srv.port, "GET", "/api/state", headers={"X-Wizard-Token": srv.token})
            self.assertEqual(st_ok, 200)
            self.assertTrue(body_ok["ok"])

            st_411, _ = _http_json(
                srv.port, "POST", "/api/configure", raw_bytes=None,
                headers={"X-Wizard-Token": srv.token, "Transfer-Encoding": "chunked"},
            )
            self.assertEqual(st_411, 411)

            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
            conn.request(
                "POST", "/api/configure", b"{}",
                {
                    "Host": f"127.0.0.1:{srv.port}",
                    "X-Wizard-Token": srv.token,
                    "Content-Type": "application/json",
                    "Content-Length": str(2 * 1024 * 1024),
                },
            )
            r413 = conn.getresponse()
            r413.read()
            conn.close()
            self.assertEqual(r413.status, 413)
        finally:
            srv.shutdown()
            srv.server_close()

        for bat_name in ("kurulum_sihirbazi.bat", "start_friday.bat"):
            raw = (BASE / bat_name).read_bytes()
            self.assertIn(b"\r\n", raw, bat_name)
            self.assertNotIn(b"\n", raw.replace(b"\r\n", b""), f"{bat_name}: yalnız CRLF olmalı")
            txt = raw.decode("utf-8")
            self.assertIn("sys.version_info >= (3, 11)", txt, bat_name)
        k_txt = (BASE / "kurulum_sihirbazi.bat").read_text(encoding="utf-8")
        self.assertNotIn("else (", k_txt)

    def test_oauth_token_atomic_refresh_and_trailing_corruption_recovery(self):
        import concurrent.futures
        import gmail
        import spotify

        tok_file = self.tmp / "google_token.json"
        creds_file = self.tmp / "credentials.json"
        sp_file = self.tmp / "spotify_token.json"
        creds_file.write_text(json.dumps({"installed": {"client_id": "cid", "client_secret": "sec"}}), encoding="utf-8")

        # 1) Fazladan '}' byte'ı taşıyan bozuk JSON kendi kendini onarmalı ve atomik yazmalı
        valid_tok = {"access_token": "tok_ok", "refresh_token": "ref1", "expires_at": time.time() + 3600}
        tok_file.write_text(json.dumps(valid_tok) + "}", encoding="utf-8")
        sp_file.write_text(json.dumps(valid_tok) + "}}", encoding="utf-8")

        with mock.patch.object(gmail, "TOKEN_FILE", tok_file), \
             mock.patch.object(gmail, "CREDS_FILE", creds_file), \
             mock.patch.object(spotify, "TOKEN_FILE", sp_file):
            self.assertEqual(gmail._token(), "tok_ok")
            repaired_g = json.loads(tok_file.read_text(encoding="utf-8"))
            self.assertEqual(repaired_g["access_token"], "tok_ok")

            self.assertEqual(spotify._token(), "tok_ok")
            repaired_s = json.loads(sp_file.read_text(encoding="utf-8"))
            self.assertEqual(repaired_s["access_token"], "tok_ok")

            # 2) Süresi dolmuş token için 8 eşzamanlı çağrı yalnız 1 kez refresh yapmalı
            expired_tok = {"access_token": "old", "refresh_token": "ref1", "expires_at": time.time() - 60}
            tok_file.write_text(json.dumps(expired_tok), encoding="utf-8")
            refresh_calls = []

            def fake_post(data):
                refresh_calls.append(data)
                time.sleep(0.03)
                return {"access_token": "new_atomic_tok", "expires_in": 3600, "expires_at": time.time() + 3540}

            with mock.patch.object(gmail, "_post_token", side_effect=fake_post):
                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                    results = list(ex.map(lambda _: gmail._token(), range(8)))
            self.assertEqual(results, ["new_atomic_tok"] * 8)
            self.assertEqual(len(refresh_calls), 1)
            self.assertEqual(json.loads(tok_file.read_text(encoding="utf-8"))["access_token"], "new_atomic_tok")


if __name__ == "__main__":
    unittest.main()
