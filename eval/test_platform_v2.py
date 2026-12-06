"""Pillar 1-4 testleri: MCP istemcisi, yerel RAG + dosya yükleme, onaylı iş akışı/fatura + denetim kaydı,
overhear gürültü filtresi ve hızlı küçük model katmanı. %100 izole (geçici DB/dizin kullanır).
"""
import base64
import contextlib
import http.client
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

import numpy as np

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(BASE))

_TEST_ROOT = tempfile.mkdtemp(prefix="friday_plat2_")
os.environ.setdefault("FRIDAY_DB", os.path.join(_TEST_ROOT, "plat2.db"))
os.environ.setdefault("FRIDAY_BACKEND", "ollama")

import friday as f     # noqa: E402
import mcpclient       # noqa: E402
import overhear        # noqa: E402
import rag             # noqa: E402
import turn            # noqa: E402
import ui              # noqa: E402
import uibridge        # noqa: E402
import voice           # noqa: E402
import workflows       # noqa: E402


DUMMY_MCP_SCRIPT = '''
import json, sys
for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    mid = msg.get("id")
    m = msg.get("method")
    if mid is None:
        continue
    if m == "initialize":
        resp = {"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2024-11-05", "capabilities": {}}}
    elif m == "tools/list":
        resp = {"jsonrpc": "2.0", "id": mid, "result": {"tools": [{
            "name": "ping_erp",
            "description": "Test ERP baglantisi",
            "inputSchema": {"type": "object", "properties": {"cari": {"type": "string"}}, "required": ["cari"]}
        }]}}
    elif m == "tools/call":
        args = (msg.get("params") or {}).get("arguments") or {}
        resp = {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": f"ERP OK: {args.get('cari', '')}"}]}}
    else:
        resp = {"jsonrpc": "2.0", "id": mid, "result": {}}
    sys.stdout.write(json.dumps(resp) + "\\n")
    sys.stdout.flush()
'''


class TestMCPClient(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="friday_mcp_t_")
        self.srv_script = Path(self.tmp) / "dummy_mcp.py"
        self.srv_script.write_text(DUMMY_MCP_SCRIPT, encoding="utf-8")
        self.cfg_file = Path(self.tmp) / "mcp_servers.json"
        self.dbp = Path(self.tmp) / "mcp.db"
        self._orig_wf_db = workflows.DB_PATH
        workflows.DB_PATH = self.dbp
        self.mgr = mcpclient.MCPManager(config_path=self.cfg_file)
        self._orig_mgr = mcpclient.MANAGER
        mcpclient.MANAGER = self.mgr
        self._orig_confirm = mcpclient.CONFIRM
        self._orig_tools = dict(f.TOOLS)
        self._orig_specs = list(f.TOOL_SPECS)
        self._orig_all = list(f.ALL_TOOL_SPECS)
        self._orig_sec = list(f.toolroute.SECTIONS.get("mcp", []))

    def tearDown(self):
        self.mgr.disconnect_all()
        mcpclient.MANAGER = self._orig_mgr
        mcpclient.CONFIRM = self._orig_confirm
        workflows.DB_PATH = self._orig_wf_db
        f.TOOLS.clear()
        f.TOOLS.update(self._orig_tools)
        f.TOOL_SPECS[:] = self._orig_specs
        f.ALL_TOOL_SPECS[:] = self._orig_all
        if self._orig_sec:
            f.toolroute.SECTIONS["mcp"] = self._orig_sec
            f.toolroute._compile()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_stdio_connect_call_confirm_and_sync(self):
        added = self.mgr.add_server(
            "demo_erp",
            transport="stdio",
            command=sys.executable,
            args=["-u", str(self.srv_script)],
            trust="ask",
        )
        self.assertTrue(added["connected"])
        self.assertEqual(added["tool_count"], 1)
        self.assertIn("mcp_demo_erp__ping_erp", added["tools"])

        # trust="ask" reddedilince çalışmamalı
        mcpclient.CONFIRM = lambda k, t: False
        self.assertEqual(self.mgr.call_tool("mcp_demo_erp__ping_erp", cari="ABC"), "Kullanıcı reddetti.")

        # trust="ask" onaylanınca gerçek JSON-RPC sonucu dönmeli
        mcpclient.CONFIRM = lambda k, t: True
        self.assertEqual(self.mgr.call_tool("mcp_demo_erp__ping_erp", cari="ABC"), "ERP OK: ABC")

        # friday havuzuna senkronize edilmeli ve uibridge list/toggle/remove çalışmalı
        cnt = self.mgr.sync_to_friday(f)
        self.assertEqual(cnt, 1)
        self.assertIn("mcp_demo_erp__ping_erp", f.TOOLS)
        self.assertEqual(uibridge.ui_action("mcp_list", {})["data"]["items"][0]["name"], "demo_erp")
        toggled = uibridge.ui_action("mcp_toggle", {"name": "demo_erp", "enabled": False})
        self.assertTrue(toggled["ok"])
        self.assertFalse(toggled["data"]["connected"])
        self.assertTrue(uibridge.ui_action("mcp_remove", {"name": "demo_erp"})["ok"])

    def test_http_ssrf_blocks_remote_by_default(self):
        with self.assertRaises(ValueError):
            mcpclient._HttpTransport("https://evil.example.com/mcp")


class TestRAGUploadsAndCompression(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="friday_rag_t_")
        self.dbp = Path(self.tmp) / "rag.db"
        self._orig_rag_db = rag.DB_PATH
        self._orig_wf_db = workflows.DB_PATH
        self._orig_uploads = rag.UPLOADS_DIR
        self._orig_home = rag.docs.HOME
        rag.DB_PATH = self.dbp
        workflows.DB_PATH = self.dbp
        rag.UPLOADS_DIR = Path(self.tmp) / "uploads"
        rag.docs.HOME = Path(self.tmp)

    def tearDown(self):
        rag.DB_PATH = self._orig_rag_db
        workflows.DB_PATH = self._orig_wf_db
        rag.UPLOADS_DIR = self._orig_uploads
        rag.docs.HOME = self._orig_home
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_turkish_hybrid_rag_search_and_secret_guard(self):
        d1 = rag.index_text(
            "ABC Makina Ltd. (VKN: 1234567890) faturaları aylık %20 KDV oranıyla düzenlenir.",
            title="Cari Rehberi",
        )
        rag.index_text("Öğle yemeği menüsünde mercimek çorbası var.", title="Menü")

        hits = rag.search("ABC Makina faturası KDV", top_k=2)
        self.assertTrue(hits)
        self.assertEqual(hits[0]["doc_id"], d1["doc_id"])
        self.assertGreater(hits[0]["score"], 0.1)

        secret_p = Path(self.tmp) / ".env"
        secret_p.write_text("API_KEY=secret", encoding="utf-8")
        with self.assertRaises(ValueError):
            rag.index_file(str(secret_p))

    def test_http_upload_endpoint_auth_doc_rag_and_image(self):
        orig_handlers = dict(ui.handlers)
        ui.handlers.clear()
        ui.handlers["upload"] = uibridge.ui_upload
        ui.start(ports=[0])
        try:
            payload = {
                "name": "fiyat_listesi.csv",
                "mime": "text/csv",
                "data_b64": base64.b64encode("Urun,Fiyat\nBakim,14500\n".encode("utf-8")).decode("ascii"),
            }
            conn = http.client.HTTPConnection("127.0.0.1", ui._port, timeout=3)
            # Token olmadan 403
            conn.request("POST", "/api/upload", json.dumps(payload),
                         {"Host": f"127.0.0.1:{ui._port}", "Content-Type": "application/json"})
            self.assertEqual(conn.getresponse().status, 403)
            conn.close()

            # Geçerli token ile 200 ve RAG indeksi
            conn = http.client.HTTPConnection("127.0.0.1", ui._port, timeout=3)
            conn.request("POST", "/api/upload", json.dumps(payload),
                         {"Host": f"127.0.0.1:{ui._port}", "Content-Type": "application/json",
                          "X-Friday-Token": ui._token})
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            body = json.loads(resp.read().decode("utf-8"))
            conn.close()
            self.assertTrue(body["ok"])
            self.assertEqual(body["data"]["kind"], "doc")
            self.assertTrue(rag.search("Bakim 14500"))
        finally:
            ui.handlers.clear()
            ui.handlers.update(orig_handlers)
            ui.stop()

    def test_fit_context_summarizes_evicted_turns_and_preserves_system(self):
        orig_ctx = f.CTX
        orig_res = f.GEN_RESERVE
        f.CTX = 260
        f.GEN_RESERVE = 20
        try:
            msgs = [
                {"role": "system", "content": "SYS"},
                {"role": "user", "content": "İlk müşteri ABC Ltd. siparişi " + ("x" * 450)},
                {"role": "assistant", "content": "ABC Ltd. siparişi işlendi."},
                {"role": "user", "content": "İkinci konu DEF A.Ş. faturası " + ("y" * 450)},
                {"role": "assistant", "content": "DEF A.Ş. faturası işlendi."},
                {"role": "user", "content": "Üçüncü konu GHI Ltd. raporu " + ("z" * 450)},
                {"role": "assistant", "content": "GHI Ltd. raporu hazırlandı."},
                {"role": "user", "content": "Son soru"},
            ]
            changed = turn.fit_context(msgs, [])
            self.assertTrue(changed)
            self.assertEqual(msgs[0]["content"], "SYS")
            self.assertTrue((msgs[1].get("content") or "").startswith(turn.SUMMARY_PREFIX))
            self.assertIn("ABC Ltd.", msgs[1]["content"])
            self.assertEqual(msgs[-1]["content"], "Son soru")
        finally:
            f.CTX = orig_ctx
            f.GEN_RESERVE = orig_res


class TestWorkflowsInvoicesAudit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="friday_wf_t_")
        self.dbp = Path(self.tmp) / "wf.db"
        self._orig_db = workflows.DB_PATH
        self._orig_exp = workflows.EXPORTS_DIR
        self._orig_confirm = workflows.CONFIRM
        self._orig_panel = workflows.ON_PANEL
        workflows.DB_PATH = self.dbp
        workflows.EXPORTS_DIR = Path(self.tmp) / "exports"
        workflows.ON_PANEL = None

    def tearDown(self):
        workflows.DB_PATH = self._orig_db
        workflows.EXPORTS_DIR = self._orig_exp
        workflows.CONFIRM = self._orig_confirm
        workflows.ON_PANEL = self._orig_panel
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_invoice_decimal_precision_vkn_validation_and_approval_gate(self):
        with self.assertRaises(ValueError):
            workflows.draft_invoice_data("Test Ltd.", "123", [{"name": "A", "qty": 1, "unit_price": 100}])

        draft = workflows.draft_invoice_data(
            "ABC Makina Ltd.",
            "1234567890",
            [{"name": "Kurumsal Bakım", "qty": "2", "unit_price": "19.99"}],
            vat_rate=20,
        )
        self.assertEqual(Decimal(draft["subtotal"]), Decimal("39.98"))
        self.assertEqual(Decimal(draft["vat_amount"]), Decimal("8.00"))
        self.assertEqual(Decimal(draft["total"]), Decimal("47.98"))

        # Reddedilirse taslakta kalmalı
        workflows.CONFIRM = lambda k, t: False
        rej = workflows.approve_invoice_data(draft["id"])
        self.assertFalse(rej["ok"])
        self.assertEqual(workflows.list_invoices_data("draft")[0]["id"], draft["id"])

        # Onaylanınca arşivlenmeli ve audit log'a düşmeli
        workflows.CONFIRM = lambda k, t: True
        ok = workflows.approve_invoice_data(draft["id"])
        self.assertTrue(ok["ok"])
        self.assertTrue(Path(ok["invoice"]["export_path"]).is_file())
        audits = workflows.recent_audit(10, category="invoice")
        self.assertTrue(any(a["action"] == "approved" and a["target"] == draft["id"] for a in audits))

    def test_workflow_create_and_approval_gated_run(self):
        wf = workflows.create_workflow_data(
            "Günlük Taslak",
            [{"type": "draft_invoice", "customer": "XYZ A.Ş.", "tax_id": "9876543210",
              "items": [{"name": "Lisans", "qty": 1, "unit_price": 1000}]}],
            schedule="daily 18:00",
            require_approval=True,
        )
        workflows.CONFIRM = lambda k, t: True
        res = workflows.run_workflow_data(wf["id"])
        self.assertTrue(res["ok"])
        self.assertEqual(len(workflows.list_invoices_data("draft")), 1)


class TestOverhearNoiseAndFastLow(unittest.TestCase):
    def test_overhear_noise_filter_and_consecutive_dedup(self):
        for noisy in (
            "Bu videoyu beğenmeyi unutmayın.",
            "kanala abone ol!",
            "https://www.reklam.com/abc",
            "vecazıma vecazıma vecazıma",
            "tamam",
            "Allah'ım",
        ):
            self.assertTrue(voice.is_overhear_noise(noisy), noisy)
        self.assertFalse(voice.is_overhear_noise("Yarın saat üçte Ahmet ile toplantım var"))

        # _overhear sahte np.zeros sesle gerçek konuşma metnini hâlâ geçirmeli (test_overhear uyumu)
        tmp = tempfile.mkdtemp(prefix="friday_ov_dedup_")
        orig_db = overhear._db
        orig_env = os.environ.get("FRIDAY_DB")
        try:
            overhear._db = None
            os.environ["FRIDAY_DB"] = os.path.join(tmp, "ov.db")
            overhear.store("Yarın akşam spor var", ts=1000.0)
            overhear.store("Yarın akşam spor var", ts=1010.0)  # 60 sn içinde tekrar -> atlanır
            overhear.store("Yarın akşam spor var", ts=1080.0)  # >60 sn -> yazılır
            rows = overhear.recent_unprocessed(10)
            self.assertEqual(len(rows), 2)
        finally:
            if overhear._db is not None:
                overhear._db.close()
            overhear._db = orig_db
            if orig_env is None:
                os.environ.pop("FRIDAY_DB", None)
            else:
                os.environ["FRIDAY_DB"] = orig_env
            shutil.rmtree(tmp, ignore_errors=True)

    def test_fast_low_persistence_and_fallback(self):
        tmp = tempfile.mkdtemp(prefix="friday_fl_t_")
        orig_pf = f.PERF_FILE
        orig_fl = f.FAST_LOW
        orig_eff = f.EFFORT
        orig_cm = f.CODE_MODE
        orig_be = f.BACKEND
        orig_cl = f.chat_llama
        try:
            f.PERF_FILE = Path(tmp) / "perf_mode.json"
            r = f.apply_fast_low(True, persist=True)
            self.assertTrue(r["fast_low"])
            self.assertIs(json.loads(f.PERF_FILE.read_text(encoding="utf-8"))["fast_low"], True)

            f.BACKEND = "llamacpp"
            f.apply_effort("low", persist=False)
            f.apply_code_mode(False, persist=False)
            f.chat_llama = mock.Mock(return_value={"role": "assistant", "content": "35B fallback"})
            with mock.patch.object(f, "_ollama_has_model", return_value=True), \
                    mock.patch.object(f.urllib.request, "urlopen", side_effect=OSError("ollama down")):
                out = f.chat_once(f.MODEL, [{"role": "user", "content": "hi"}], think=False, slot=f.CHAT_SLOT)
            self.assertEqual(out["content"], "35B fallback")
            f.chat_llama.assert_called_once()
        finally:
            f.PERF_FILE = orig_pf
            f.apply_fast_low(orig_fl, persist=False)
            f.apply_effort(orig_eff, persist=False)
            f.apply_code_mode(orig_cm, persist=False)
            f.BACKEND = orig_be
            f.chat_llama = orig_cl
            shutil.rmtree(tmp, ignore_errors=True)

    def test_hud_platform_v2_dom_contracts(self):
        html = (BASE / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.lower().count("</script>"), 1)
        self.assertEqual(html.lower().count("backdrop-filter"), 0)
        for dom_id in (
            "attachBtn", "attachInput", "attachStrip", "dropOverlay",
            "hubFastLowBtn", "hubMcpList", "hubMcpForm", "hubRagList", "hubRagForm",
            "hubInvList", "hubWfList", "hubAuditList",
        ):
            self.assertIn(f'id="{dom_id}"', html, dom_id)


if __name__ == "__main__":
    unittest.main()
