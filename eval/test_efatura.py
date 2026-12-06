import json
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import workflows  # noqa: E402
import efatura  # noqa: E402

SELLER = {"name": "Test Yazılım Ltd.", "tax_id": "1234567890", "tax_office": "Kadıköy",
          "city": "İstanbul", "address": "Test Cad. 1"}


class TestEfatura(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.saved = (workflows.DB_PATH, workflows.EXPORTS_DIR, efatura.CONFIG_PATH, efatura.OUT_DIR,
                      efatura.HTTP, efatura.CONFIRM, workflows.ON_PANEL)
        workflows.DB_PATH = d / "t.db"
        workflows.EXPORTS_DIR = d / "inv"
        efatura.CONFIG_PATH = d / "efatura.json"
        efatura.OUT_DIR = d / "einv"
        workflows.ON_PANEL = None
        self.calls = []

    def tearDown(self):
        (workflows.DB_PATH, workflows.EXPORTS_DIR, efatura.CONFIG_PATH, efatura.OUT_DIR,
         efatura.HTTP, efatura.CONFIRM, workflows.ON_PANEL) = self.saved
        self.tmp.cleanup()

    def cfg(self, **kw):
        c = {"provider": "file", "mode": "dry_run", "seller": SELLER,
             "parasut": {"company_id": "42", "client_id": "a", "client_secret": "b", "username": "u", "password": "p"}}
        c.update(kw)
        efatura.CONFIG_PATH.write_text(json.dumps(c), encoding="utf-8")

    def approved(self, tax_id="3250567893"):
        inv = workflows.draft_invoice_data("ABC Teknoloji A.Ş.", tax_id,
                                           '[{"name":"Danışmanlık","qty":2,"unit_price":"150.50"}]')
        workflows.approve_invoice_data(inv["id"], confirm_fn=lambda k, t: True)
        return inv["id"]

    def test_draft_cannot_be_sent(self):
        self.cfg()
        inv = workflows.draft_invoice_data("ABC", "3250567893", '[{"name":"X","qty":1,"unit_price":10}]')
        r = efatura.send_einvoice_data(inv["id"])
        self.assertEqual(r["status"], "not_approved")

    def test_missing_seller_config(self):
        self.cfg(seller={})
        r = efatura.send_einvoice_data(self.approved())
        self.assertEqual(r["status"], "config")

    def test_file_provider_builds_valid_ubl(self):
        self.cfg()
        r = efatura.send_einvoice_data(self.approved())
        self.assertEqual(r["status"], "prepared")
        self.assertRegex(r["invoice_no"], r"^FRD\d{4}\d{9}$")
        root = ET.parse(r["xml_path"]).getroot()
        ns = {"cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
              "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"}
        self.assertEqual(root.find("cbc:ProfileID", ns).text, "TEMELFATURA")
        self.assertEqual(root.find("cac:LegalMonetaryTotal/cbc:PayableAmount", ns).text, "361.20")
        self.assertEqual(len(root.findall("cac:InvoiceLine", ns)), 1)

    def test_tckn_buyer_is_earsiv_with_person(self):
        self.cfg()
        r = efatura.send_einvoice_data(self.approved(tax_id="10000000146"))
        xml = Path(r["xml_path"]).read_text(encoding="utf-8")
        self.assertIn("EARSIVFATURA", xml)
        self.assertIn("<cac:Person>", xml)

    def test_parasut_dry_run_sends_nothing(self):
        self.cfg(provider="parasut")
        efatura.HTTP = lambda *a: self.calls.append(a) or (500, {})
        r = efatura.send_einvoice_data(self.approved())
        self.assertEqual(r["status"], "dry_run")
        self.assertEqual(self.calls, [])

    def test_parasut_live_requires_confirm(self):
        self.cfg(provider="parasut", mode="live")
        efatura.HTTP = lambda *a: self.calls.append(a) or (500, {})
        r = efatura.send_einvoice_data(self.approved(), confirm_fn=lambda k, t: False)
        self.assertEqual(r["status"], "rejected")
        self.assertEqual(self.calls, [])

    def fake_parasut(self, inbox):
        def http(method, url, headers, body):
            self.calls.append((method, url, body))
            if url.endswith("/oauth/token"):
                return 200, {"access_token": "T"}
            if "contacts?" in url:
                return 200, {"data": []}
            if url.endswith("/contacts"):
                return 201, {"data": {"id": "c1"}}
            if url.endswith("/sales_invoices"):
                return 201, {"data": {"id": "s1"}}
            if "e_invoice_inboxes" in url:
                return 200, {"data": [{"attributes": {"e_invoice_address": "urn:mail:x@y"}}] if inbox else []}
            return 202, {"data": {"id": "job1"}}
        return http

    def test_parasut_live_einvoice_and_no_double_send(self):
        self.cfg(provider="parasut", mode="live")
        efatura.HTTP = self.fake_parasut(inbox=True)
        did = self.approved()
        r = efatura.send_einvoice_data(did, confirm_fn=lambda k, t: True)
        self.assertEqual((r["status"], r["kind"]), ("sent", "e-Fatura"))
        self.assertTrue(any(u.endswith("/v4/42/e_invoices") for _, u, _ in self.calls))
        r2 = efatura.send_einvoice_data(did, confirm_fn=lambda k, t: True)
        self.assertEqual(r2["status"], "already_sent")

    def test_parasut_live_earsiv_when_no_inbox(self):
        self.cfg(provider="parasut", mode="live")
        efatura.HTTP = self.fake_parasut(inbox=False)
        r = efatura.send_einvoice_data(self.approved(), confirm_fn=lambda k, t: True)
        self.assertEqual(r["kind"], "e-Arşiv")

    def test_parasut_error_recorded_and_retryable(self):
        self.cfg(provider="parasut", mode="live")
        efatura.HTTP = lambda m, u, h, b: (401, {"errors": [{"detail": "bad"}]})
        did = self.approved()
        r = efatura.send_einvoice_data(did, confirm_fn=lambda k, t: True)
        self.assertEqual(r["status"], "error")
        no = efatura.submission(did)["invoice_no"]
        efatura.HTTP = self.fake_parasut(inbox=False)
        r2 = efatura.send_einvoice_data(did, confirm_fn=lambda k, t: True)
        self.assertEqual((r2["status"], r2["invoice_no"]), ("sent", no))

    def test_status_tool(self):
        self.cfg()
        did = self.approved()
        self.assertIn("mali geçerliliği yok", efatura.efatura_status(did))
        efatura.send_einvoice_data(did)
        self.assertIn("prepared", efatura.efatura_status(did))


if __name__ == "__main__":
    unittest.main()
