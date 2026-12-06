"""Pillar 5 testleri: Paketleme, doctor.py, setup_friday.ps1, .gitignore hijyeni ve
gerçek demo ERP MCP sunucusuyla uçtan uca kurumsal fatura iş akışı E2E testi (%100 izole).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(BASE))

_TEST_ROOT = tempfile.mkdtemp(prefix="friday_pkg_e2e_")
os.environ.setdefault("FRIDAY_DB", os.path.join(_TEST_ROOT, "pkg_e2e.db"))
os.environ.setdefault("FRIDAY_BACKEND", "ollama")

import doctor       # noqa: E402
import friday as f  # noqa: E402
import mcpclient    # noqa: E402
import rag          # noqa: E402
import uibridge     # noqa: E402
import workflows    # noqa: E402


class TestPackagingAndDoctor(unittest.TestCase):
    def test_gitignore_protects_runtime_and_secrets(self):
        gi = (BASE / ".gitignore").read_text(encoding="utf-8")
        lines = {ln.strip() for ln in gi.splitlines() if ln.strip() and not ln.strip().startswith("#")}
        for pat in (
            "uploads/",
            "exports/",
            "data/",
            "mcp_servers.json",
            "perf_mode.json",
            "*token*.json",
            "memory.db*",
            "bridge_secret.txt",
        ):
            self.assertIn(pat, lines, f".gitignore eksik kural: {pat}")

    def test_mcp_example_config_valid_and_target_exists(self):
        cfg_p = BASE / "mcp_servers.example.json"
        self.assertTrue(cfg_p.is_file())
        data = json.loads(cfg_p.read_text(encoding="utf-8"))
        srvs = data.get("servers") or {}
        self.assertIn("erp_demo", srvs)
        erp = srvs["erp_demo"]
        self.assertEqual(erp.get("transport"), "stdio")
        self.assertEqual(erp.get("trust"), "ask")
        self.assertTrue((BASE / "plugins" / "erp_demo_mcp.py").is_file())
        self.assertTrue((BASE / "docs" / "KURUMSAL_OTOMASYON.md").is_file())
        self.assertTrue((BASE / "start_friday.bat").is_file())

    def test_doctor_run_checks_and_cli_json(self):
        rep = doctor.run_checks(BASE)
        self.assertTrue(rep["ok"], f"doctor ok=False: {rep}")
        self.assertTrue(rep["python"]["ok"])
        self.assertTrue(rep["security"]["ok"])

        proc = subprocess.run(
            [sys.executable, str(BASE / "doctor.py"), "--json"],
            cwd=str(BASE),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        parsed = json.loads(proc.stdout)
        self.assertTrue(parsed["ok"])
        self.assertTrue(parsed["assets"]["mcp_example_exists"])

    def test_setup_ps1_parses_cleanly(self):
        ps_script = str(BASE / "setup_friday.ps1")
        cmd = (
            "$errs = $null; $toks = $null; "
            f"[void][System.Management.Automation.Language.Parser]::ParseFile('{ps_script}', [ref]$toks, [ref]$errs); "
            "if ($errs.Count -gt 0) { $errs | ForEach-Object { Write-Error $_.ToString() }; exit 1 }"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", cmd],
            cwd=str(BASE),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


class TestBusinessWorkflowE2E(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_erp_e2e_"))
        self.erp_db = self.tmp / "erp_demo.db"
        self.wf_db = self.tmp / "wf.db"
        self.rag_db = self.tmp / "rag.db"
        self.inv_dir = self.tmp / "invoices"
        self.cfg_file = self.tmp / "mcp_servers.json"
        self.cfg_file.write_text(
            json.dumps({
                "servers": {
                    "erp_demo": {
                        "transport": "stdio",
                        "command": sys.executable,
                        "args": [str(BASE / "plugins" / "erp_demo_mcp.py"), "--db", str(self.erp_db)],
                        "trust": "ask",
                        "enabled": True,
                    }
                }
            }, ensure_ascii=False),
            encoding="utf-8",
        )

        self._orig_mgr = mcpclient.MANAGER
        self._orig_confirm = mcpclient.CONFIRM
        self._orig_wf_confirm = workflows.CONFIRM
        self._orig_wf_db = workflows.DB_PATH
        self._orig_exports_dir = workflows.EXPORTS_DIR
        self._orig_rag_db = rag.DB_PATH
        self._orig_tools = dict(f.TOOLS)
        self._orig_specs = list(f.TOOL_SPECS)
        self._orig_all = list(f.ALL_TOOL_SPECS)
        self._orig_sec = list(f.toolroute.SECTIONS.get("mcp", []))

        workflows.DB_PATH = self.wf_db
        workflows.EXPORTS_DIR = self.inv_dir
        workflows.CONFIRM = lambda k, t: True
        rag.DB_PATH = self.rag_db

        self.mgr = mcpclient.MCPManager(config_path=self.cfg_file)
        mcpclient.MANAGER = self.mgr
        self.approvals = []

        def approve_cb(kind, text):
            self.approvals.append((kind, text))
            return True

        mcpclient.CONFIRM = approve_cb

    def tearDown(self):
        self.mgr.disconnect_all()
        mcpclient.MANAGER = self._orig_mgr
        mcpclient.CONFIRM = self._orig_confirm
        workflows.CONFIRM = self._orig_wf_confirm
        workflows.DB_PATH = self._orig_wf_db
        workflows.EXPORTS_DIR = self._orig_exports_dir
        rag.DB_PATH = self._orig_rag_db
        f.TOOLS.clear()
        f.TOOLS.update(self._orig_tools)
        f.TOOL_SPECS[:] = self._orig_specs
        f.ALL_TOOL_SPECS[:] = self._orig_all
        f.toolroute.SECTIONS["mcp"] = self._orig_sec
        f.toolroute._compile()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_real_demo_erp_mcp_order_to_approved_invoice_e2e(self):
        # 1. MCP sunucusunu başlat ve friday havuzuna senkronla
        uibridge._act_mcp("mcp_reload", {})
        count = self.mgr.sync_to_friday(f)
        self.assertEqual(count, 4)
        for name in (
            "mcp_erp_demo__cari_ara",
            "mcp_erp_demo__stok_sorgula",
            "mcp_erp_demo__cari_ekle",
            "mcp_erp_demo__siparis_ozet",
        ):
            self.assertIn(name, f.TOOLS)
            self.assertIn(name, f.toolroute.SECTIONS["mcp"])

        # 2. Geçersiz VKN cari_ekle tarafından reddedilmeli, geçerli VKN kabul edilmeli
        bad_cari = f.TOOLS["mcp_erp_demo__cari_ekle"](name="Test Hatalı Ltd.", tax_id="1234567891")
        self.assertIn("Hata (MCP)", bad_cari)
        d = [1, 0, 0, 0, 0, 0, 0, 0, 1]
        tot = sum(
            ((t * pow(2, 9 - i)) % 9 or (9 if t else 0))
            for i in range(9)
            for t in ((d[i] + 9 - i) % 10,)
        )
        valid_new_vkn = "100000001" + str((10 - (tot % 10)) % 10)
        ok_cari = json.loads(
            f.TOOLS["mcp_erp_demo__cari_ekle"](
                name="Delta Yazılım A.Ş.",
                tax_id=valid_new_vkn,
                tax_office="Kadıköy VD",
            )
        )
        self.assertTrue(ok_cari["ok"])
        self.assertEqual(ok_cari["tax_kind"], "VKN")

        # 3. Sipariş belgesini yerel RAG'a indeksle ve ara
        order_doc = self.tmp / "siparis_abc.txt"
        order_doc.write_text(
            "Müşteri: ABC Teknoloji A.Ş.\nSipariş: 2 adet Yıllık Bakım Sözleşmesi (YAZ-001).\n",
            encoding="utf-8",
        )
        rag.index_file(str(order_doc), title="ABC Sipariş Formu")
        hits = rag.search("Yıllık Bakım Sözleşmesi ABC", top_k=2)
        self.assertTrue(hits)
        self.assertIn("YAZ-001", hits[0]["text"])

        # 4. Demo ERP'den cari + stok sorgula (trust="ask" onayından geçer)
        cust_res = json.loads(f.TOOLS["mcp_erp_demo__cari_ara"](q="ABC Teknoloji"))
        self.assertEqual(cust_res["count"], 1)
        cust = cust_res["customers"][0]

        prod_res = json.loads(f.TOOLS["mcp_erp_demo__stok_sorgula"](q="YAZ-001"))
        self.assertEqual(prod_res["count"], 1)
        prod = prod_res["products"][0]

        summary_res = json.loads(
            f.TOOLS["mcp_erp_demo__siparis_ozet"](
                customer=cust["tax_id"],
                items_json=json.dumps([{"sku": prod["sku"], "qty": 2}]),
            )
        )
        self.assertEqual(Decimal(summary_res["total"]), Decimal("30000.00"))
        self.assertGreaterEqual(len(self.approvals), 4)

        # 5. Fatura taslağı aç ve kullanıcı onayıyla resmîleştir/arşivle
        draft = workflows.draft_invoice_data(
            customer=cust["name"],
            tax_id=cust["tax_id"],
            items=[{"name": prod["name"], "qty": 2, "unit_price": prod["unit_price"]}],
            vat_rate=prod["vat_rate"],
            currency="TRY",
            source_ref=hits[0]["doc_id"],
        )
        self.assertEqual(draft["status"], "draft")
        self.assertEqual(Decimal(draft["subtotal"]), Decimal("25000.00"))
        self.assertEqual(Decimal(draft["vat_amount"]), Decimal("5000.00"))
        self.assertEqual(Decimal(draft["total"]), Decimal("30000.00"))

        approved = workflows.approve_invoice_data(draft["id"])
        self.assertTrue(approved["ok"])
        self.assertEqual(approved["status"], "approved")
        html_p = Path(approved["invoice"]["export_path"])
        json_p = html_p.with_suffix(".json")
        self.assertTrue(html_p.is_file())
        self.assertTrue(json_p.is_file())
        self.assertIn(cust["tax_id"], html_p.read_text(encoding="utf-8"))
        self.assertIn("30000.00", json_p.read_text(encoding="utf-8"))

        # 6. Audit günlüğünde hem mcp hem invoice kayıtları olmalı
        audits = workflows.recent_audit(limit=30)
        cats = {a["category"] for a in audits}
        self.assertIn("mcp", cats)
        self.assertIn("invoice", cats)
