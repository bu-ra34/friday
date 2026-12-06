"""Kurulum Sihirbazı (wizard.py + ui/wizard.html) izole birim ve HTTP/Range indirme testleri.

Gerçek HuggingFace indirmesi yapmaz; yerel geçici HTTP Range sunucusu ve geçici dizin kullanır.
"""
import http.client
import http.server
import json
import os
import re
import shutil
import socketserver
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(BASE))

_TEST_ROOT = tempfile.mkdtemp(prefix="friday_wiz_env_")
os.environ.setdefault("FRIDAY_DB", os.path.join(_TEST_ROOT, "wiz.db"))
os.environ.setdefault("FRIDAY_BACKEND", "ollama")

import friday as f  # noqa: E402
import wizard       # noqa: E402


class _RangeFileHandler(http.server.BaseHTTPRequestHandler):
    PAYLOAD = b"GGUF_TEST_HDR_" + (b"0123456789ABCDEF" * 4096)  # ~65 KB

    def log_message(self, format, *args):
        return

    def do_GET(self):
        rng = self.headers.get("Range")
        data = self.PAYLOAD
        total = len(data)
        if rng and rng.startswith("bytes="):
            start_s = rng[6:].split("-", 1)[0]
            start = int(start_s) if start_s.isdigit() else 0
            if start >= total:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{total}")
                self.end_headers()
                return
            chunk = data[start:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{total - 1}/{total}")
            self.send_header("Content-Length", str(len(chunk)))
            self.end_headers()
            self.wfile.write(chunk)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(total))
        self.end_headers()
        self.wfile.write(data)


class _RangeHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


class TestWizardCatalogAndSecurity(unittest.TestCase):
    def test_catalog_urls_and_hardware_recommendation(self):
        self.assertEqual(len(wizard.MODEL_CATALOG), 3)
        for m in wizard.MODEL_CATALOG:
            self.assertTrue(m["url"].startswith("https://huggingface.co/"), m["id"])
            self.assertTrue(m["filename"].endswith(".gguf"), m["id"])
        for ad in wizard.ADDON_CATALOG:
            for sp in ad["files"]:
                self.assertTrue(sp["url"].startswith("https://huggingface.co/"), ad["id"])

        self.assertEqual(wizard.recommend_model_id({"ram_gb": 8.0}), "qwen3-8b")
        self.assertEqual(wizard.recommend_model_id({"ram_gb": 16.0}), "qwen36-35b-q2")
        self.assertEqual(wizard.recommend_model_id({"ram_gb": 32.0}), "qwen36-35b-iq3")

    def test_hf_url_and_filename_security(self):
        u1, fn1 = wizard.build_hf_resolve_url(
            "https://hf.co/unsloth/Qwen3-8B-GGUF/blob/main/Qwen3-8B-Q4_K_M.gguf",
            require_gguf=True,
        )
        self.assertEqual(u1, "https://huggingface.co/unsloth/Qwen3-8B-GGUF/resolve/main/Qwen3-8B-Q4_K_M.gguf")
        self.assertEqual(fn1, "Qwen3-8B-Q4_K_M.gguf")

        u2, fn2 = wizard.build_hf_resolve_url("unsloth/Qwen3-14B-GGUF", "Qwen3-14B-Q4_K_M.gguf", require_gguf=True)
        self.assertEqual(u2, "https://huggingface.co/unsloth/Qwen3-14B-GGUF/resolve/main/Qwen3-14B-Q4_K_M.gguf")
        self.assertEqual(fn2, "Qwen3-14B-Q4_K_M.gguf")

        for bad_url in (
            "http://evil.com/model.gguf",
            "https://example.com/Qwen3-8B.gguf",
            "https://user:pass@huggingface.co/a/b/resolve/main/c.gguf",
            "http://huggingface.co/unsloth/Qwen3-8B-GGUF/resolve/main/a.gguf",
        ):
            with self.assertRaises(ValueError, msg=bad_url):
                wizard.validate_hf_url(bad_url, allow_local=False)

        for bad_fn in ("../escape.gguf", "dir/sub.gguf", "a\\b.gguf", "model.bin"):
            with self.assertRaises(ValueError, msg=bad_fn):
                wizard.safe_filename(bad_fn, require_gguf=True)


class TestWizardDownloaderAndServer(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_wiz_srv_"))
        (self.tmp / "models").mkdir()
        (self.tmp / "voices").mkdir()
        (self.tmp / "ui").mkdir()
        shutil.copyfile(BASE / "ui" / "wizard.html", self.tmp / "ui" / "wizard.html")
        shutil.copyfile(BASE / "mcp_servers.example.json", self.tmp / "mcp_servers.example.json")
        shutil.copyfile(BASE / ".gitignore", self.tmp / ".gitignore")
        # doctor.run_checks kontrolü için sahte boş modül dosyaları değil gerçek kök veya kontrol
        for rel in ("friday.py", "turn.py", "guard.py", "ui.py", "uibridge.py",
                    "mcpclient.py", "rag.py", "workflows.py", "voice.py", "overhear.py", "wizard.py"):
            shutil.copyfile(BASE / rel, self.tmp / rel)
        (self.tmp / "plugins").mkdir()
        shutil.copyfile(BASE / "plugins" / "erp_demo_mcp.py", self.tmp / "plugins" / "erp_demo_mcp.py")

        self.mock_srv = _RangeHTTPServer(("127.0.0.1", 0), _RangeFileHandler)
        self.mock_port = self.mock_srv.server_address[1]
        threading.Thread(target=self.mock_srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.mock_srv.shutdown()
        self.mock_srv.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_resumable_download_and_disk_space_guard(self):
        dm = wizard.DownloadManager(self.tmp, min_free_margin=1024)
        dest = self.tmp / "models" / "ResumedTest.gguf"
        part = dest.with_name(dest.name + ".part")
        half = len(_RangeFileHandler.PAYLOAD) // 2
        part.write_bytes(_RangeFileHandler.PAYLOAD[:half])

        dm.start_files(
            "test-resume",
            "Resumed Test",
            [{"url": f"http://127.0.0.1:{self.mock_port}/ResumedTest.gguf",
              "dest": dest, "size_bytes": len(_RangeFileHandler.PAYLOAD)}],
            allow_local=True,
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            st = dm.status()
            if st["status"] in ("done", "error"):
                break
            time.sleep(0.05)

        st = dm.status()
        self.assertEqual(st["status"], "done", st)
        self.assertTrue(dest.is_file())
        self.assertFalse(part.exists())
        self.assertEqual(dest.read_bytes(), _RangeFileHandler.PAYLOAD)

        # Disk alanı yetersizken hata vermeli
        dm_full = wizard.DownloadManager(self.tmp, min_free_margin=10**15)
        with self.assertRaises(RuntimeError):
            dm_full.start_files(
                "too-big",
                "Too Big",
                [{"url": f"http://127.0.0.1:{self.mock_port}/TooBig.gguf",
                  "dest": self.tmp / "models" / "TooBig.gguf", "size_bytes": 1000}],
                allow_local=True,
            )

    def test_wizard_http_server_auth_state_and_configure(self):
        srv = wizard.WizardServer(("127.0.0.1", 0), base=self.tmp, allow_local=True, enable_launch=False)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("GET", "/")
            r0 = conn.getresponse()
            html = r0.read().decode("utf-8")
            conn.close()
            self.assertEqual(r0.status, 200)
            self.assertIn(srv.token, html)

            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("GET", "/api/state")
            r_no_tok = conn.getresponse()
            r_no_tok.read()
            conn.close()
            self.assertEqual(r_no_tok.status, 403)

            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("GET", "/api/state", headers={"X-Wizard-Token": srv.token})
            r1 = conn.getresponse()
            st = json.loads(r1.read().decode("utf-8"))
            conn.close()
            self.assertEqual(r1.status, 200)
            self.assertEqual(len(st["models"]), 3)
            self.assertIn(st["recommended_id"], ("qwen3-8b", "qwen36-35b-q2", "qwen36-35b-iq3"))

            # Tokensiz POST -> 403
            payload = {"active_gguf": "Qwen3-8B-Q4_K_M.gguf", "perf_mode": "hafif",
                       "effort": "low", "enable_demo_mcp": True}
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("POST", "/api/configure", json.dumps(payload),
                         {"Host": f"127.0.0.1:{srv.port}", "Content-Type": "application/json"})
            self.assertEqual(conn.getresponse().status, 403)
            conn.close()

            # Geçerli token ile POST -> perf_mode.json + mcp_servers.json kaydedilir
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("POST", "/api/configure", json.dumps(payload),
                         {"Host": f"127.0.0.1:{srv.port}",
                          "Content-Type": "application/json",
                          "X-Wizard-Token": srv.token})
            r2 = conn.getresponse()
            body = json.loads(r2.read().decode("utf-8"))
            conn.close()
            self.assertEqual(r2.status, 200)
            self.assertTrue(body["ok"])
            self.assertTrue((self.tmp / "mcp_servers.json").is_file())
            saved_prefs = json.loads((self.tmp / "perf_mode.json").read_text(encoding="utf-8"))
            self.assertEqual(saved_prefs["mode"], "hafif")
            self.assertEqual(saved_prefs["effort"], "low")
            self.assertEqual(saved_prefs["gguf"], "Qwen3-8B-Q4_K_M.gguf")

            # enable_demo_mcp=False -> mcp_servers.json kaldırılır
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("POST", "/api/configure", json.dumps({"enable_demo_mcp": False}),
                         {"Host": f"127.0.0.1:{srv.port}",
                          "Content-Type": "application/json",
                          "X-Wizard-Token": srv.token})
            r_mcp = conn.getresponse()
            body_mcp = json.loads(r_mcp.read().decode("utf-8"))
            conn.close()
            self.assertEqual(r_mcp.status, 200)
            self.assertFalse(body_mcp["mcp_active"])
            self.assertFalse((self.tmp / "mcp_servers.json").is_file())

            # /favicon.ico -> 204
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("GET", "/favicon.ico")
            r_fav = conn.getresponse()
            r_fav.read()
            conn.close()
            self.assertEqual(r_fav.status, 204)

            # Yanlış Host portu / Origin portu -> 403
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("GET", "/api/state", headers={"Host": "127.0.0.1:9999", "X-Wizard-Token": srv.token})
            self.assertEqual(conn.getresponse().status, 403)
            conn.close()

            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("POST", "/api/launch", b"{}",
                         {"Host": f"127.0.0.1:{srv.port}",
                          "Origin": "http://127.0.0.1:9999",
                          "X-Wizard-Token": srv.token})
            self.assertEqual(conn.getresponse().status, 403)
            conn.close()

            # /api/launch test modunda error alanı da döndürmeli
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("POST", "/api/launch", b"{}",
                         {"Host": f"127.0.0.1:{srv.port}",
                          "Origin": f"http://127.0.0.1:{srv.port}",
                          "Content-Type": "application/json",
                          "X-Wizard-Token": srv.token})
            r_l = conn.getresponse()
            b_l = json.loads(r_l.read().decode("utf-8"))
            conn.close()
            self.assertEqual(r_l.status, 200)
            self.assertFalse(b_l["ok"])
            self.assertTrue(b_l["error"])

            # Transfer-Encoding -> 411, aşırı boyut -> 413
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("POST", "/api/launch", b"0\r\n\r\n",
                         {"Host": f"127.0.0.1:{srv.port}",
                          "Transfer-Encoding": "chunked",
                          "X-Wizard-Token": srv.token})
            self.assertEqual(conn.getresponse().status, 411)
            conn.close()

            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("POST", "/api/configure", b"{}",
                         {"Host": f"127.0.0.1:{srv.port}",
                          "Content-Length": str(2 * 1024 * 1024),
                          "X-Wizard-Token": srv.token})
            self.assertEqual(conn.getresponse().status, 413)
            conn.close()
        finally:
            srv.shutdown()
            srv.server_close()


    def test_configure_owner_name(self):
        st = wizard.WizardState(base=self.tmp, enable_launch=False)
        self.assertEqual(st.configure({"owner_name": "  Ayşe   Hanım "})["prefs"]["owner_name"], "Ayşe Hanım")
        self.assertEqual(st.configure({"owner_name": ""})["prefs"]["owner_name"], "")
        self.assertNotIn("owner_name", wizard.WizardState(base=Path(tempfile.mkdtemp()), enable_launch=False)
                         .configure({})["prefs"])
        html = (BASE / "ui" / "wizard.html").read_text(encoding="utf-8")
        self.assertIn('id="wizOwnerName"', html)
        self.assertIn("owner_name:", html)


class TestWizardContractsAndFridayHook(unittest.TestCase):
    def test_wizard_html_dom_and_js_contracts(self):
        html = (BASE / "ui" / "wizard.html").read_text(encoding="utf-8")
        self.assertEqual(html.count("</script>"), 1)
        self.assertNotIn("backdrop-filter", html)
        for dom_id in ("wizModelGrid", "wizAddonGrid", "wizDlBox", "wizCustomForm", "wizSaveBtn", "wizLaunchBtn"):
            self.assertIn(f'id="{dom_id}"', html)
        m = re.search(r"<script>([\s\S]*)</script>", html)
        self.assertIsNotNone(m)

    def test_friday_apply_perf_mode_respects_saved_gguf(self):
        tmp = Path(tempfile.mkdtemp(prefix="friday_wiz_hook_"))
        orig_pf = f.PERF_FILE
        orig_md = f.MODELS_DIR
        orig_mode = f.PERF_MODE
        try:
            models_d = tmp / "models"
            models_d.mkdir()
            (models_d / "Qwen3-8B-Q4_K_M.gguf").write_bytes(b"GGUF" * 32)
            pf = tmp / "perf_mode.json"
            pf.write_text(json.dumps({"mode": "hafif", "gguf": "Qwen3-8B-Q4_K_M.gguf"}), encoding="utf-8")
            f.PERF_FILE = pf
            f.MODELS_DIR = models_d
            info = f.apply_perf_mode("hafif", persist=False, _respect_env=False)
            self.assertEqual(info["model"], "Qwen3-8B-Q4_K_M.gguf")
            self.assertEqual(f.LLAMA_MODEL_FILE.name, "Qwen3-8B-Q4_K_M.gguf")
        finally:
            f.PERF_FILE = orig_pf
            f.MODELS_DIR = orig_md
            f.apply_perf_mode(orig_mode, persist=False, _respect_env=True)
            shutil.rmtree(tmp, ignore_errors=True)
