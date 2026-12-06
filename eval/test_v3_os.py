"""AI OS v3 testleri: Skills/SOUL.md/Workspace RAG izolasyonu, klasör izleyici,
anlık yedek/geri alma (snapshot), sesli toplantı dökümü + /api/upload, ROI & muhasebe CSV,
Telegram sahip izin listesi + satır içi fatura onayı + günlük brifing ve HUD v3 DOM sözleşmeleri.
%100 izole (geçici dizin ve geçici SQLite DB kullanır).
"""
import contextlib
import csv
import http.server
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(BASE))

_TEST_ROOT = tempfile.mkdtemp(prefix="friday_v3_boot_")
os.environ.setdefault("FRIDAY_DB", os.path.join(_TEST_ROOT, "v3_boot.db"))
os.environ.setdefault("FRIDAY_BACKEND", "ollama")

import automation   # noqa: E402
import channels     # noqa: E402
import rag          # noqa: E402
import skills       # noqa: E402
import uibridge     # noqa: E402
import workflows    # noqa: E402


class _MockTelegramHandler(http.server.BaseHTTPRequestHandler):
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


class TestV3AIOS(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="friday_v3_t_")
        self.root = Path(self.tmp)
        self.dbp = self.root / "v3.db"

        # Save all module globals
        self._orig_skills_dir = skills.SKILLS_DIR
        self._orig_soul_file = skills.SOUL_FILE
        self._orig_ws_file = skills.WORKSPACE_FILE

        self._orig_auto_db = automation.DB_PATH
        self._orig_auto_snaps = automation.SNAPSHOTS_DIR
        self._orig_auto_exp = automation.EXPORTS_DIR
        self._orig_auto_tr = automation.TRANSCRIBE_FN
        self._orig_auto_notice = automation.ON_NOTICE

        self._orig_ch_cfg = channels.CONFIG_FILE
        self._orig_ch_api = channels.API_BASE
        self._orig_ch_notice = getattr(channels, "ON_NOTICE", None)
        self._orig_ch_handler = getattr(channels, "CHAT_HANDLER", None)

        self._orig_wf_db = workflows.DB_PATH
        self._orig_wf_exp = workflows.EXPORTS_DIR
        self._orig_wf_confirm = workflows.CONFIRM
        self._orig_wf_panel = workflows.ON_PANEL

        self._orig_rag_db = rag.DB_PATH
        self._orig_rag_uploads = rag.UPLOADS_DIR
        self._orig_rag_home = rag.docs.HOME

        # Point all modules into temp sandbox
        skills.SKILLS_DIR = self.root / "skills"
        skills.SOUL_FILE = self.root / "SOUL.md"
        skills.WORKSPACE_FILE = self.root / "data" / "workspace.json"
        skills.set_active_workspace("genel")

        automation.DB_PATH = self.dbp
        automation.SNAPSHOTS_DIR = self.root / "backups" / "snapshots"
        automation.EXPORTS_DIR = self.root / "exports"
        automation.TRANSCRIBE_FN = None
        automation.ON_NOTICE = None

        channels.CONFIG_FILE = self.root / "channels.json"
        channels.ON_NOTICE = None
        channels.CHAT_HANDLER = None

        workflows.DB_PATH = self.dbp
        workflows.EXPORTS_DIR = self.root / "exports"
        workflows.ON_PANEL = None

        rag.DB_PATH = self.dbp
        rag.UPLOADS_DIR = self.root / "uploads"
        rag.docs.HOME = self.root

    def tearDown(self):
        skills.SKILLS_DIR = self._orig_skills_dir
        skills.SOUL_FILE = self._orig_soul_file
        skills.WORKSPACE_FILE = self._orig_ws_file

        automation.DB_PATH = self._orig_auto_db
        automation.SNAPSHOTS_DIR = self._orig_auto_snaps
        automation.EXPORTS_DIR = self._orig_auto_exp
        automation.TRANSCRIBE_FN = self._orig_auto_tr
        automation.ON_NOTICE = self._orig_auto_notice

        channels.CONFIG_FILE = self._orig_ch_cfg
        channels.API_BASE = self._orig_ch_api
        channels.ON_NOTICE = self._orig_ch_notice
        channels.CHAT_HANDLER = self._orig_ch_handler

        workflows.DB_PATH = self._orig_wf_db
        workflows.EXPORTS_DIR = self._orig_wf_exp
        workflows.CONFIRM = self._orig_wf_confirm
        workflows.ON_PANEL = self._orig_wf_panel

        rag.DB_PATH = self._orig_rag_db
        rag.UPLOADS_DIR = self._orig_rag_uploads
        rag.docs.HOME = self._orig_rag_home

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_skills_soul_and_workspace_isolated_rag(self):
        # 1. Temp skills & SOUL.md
        saved = skills.save_skill_data(
            slug="fatura-ozel",
            title="Özel Fatura Kontrolü",
            instructions="Her faturada 10 haneli VKN ve %20 KDV oranını doğrula.",
            triggers="fatura,vkn,kdv",
            workspace="muhasebe",
        )
        self.assertEqual(saved["slug"], "fatura-ozel")
        listed = skills.list_skills_data()
        self.assertEqual([s["slug"] for s in listed], ["fatura-ozel"])

        skills.write_soul("Kullanıcıya kısa, net ve kanıta dayalı Türkçe yanıt ver.")
        self.assertIn("kanıta dayalı", skills.read_soul())

        # 2. Switch workspace: muhasebe vs kisisel
        ws1 = skills.set_active_workspace("muhasebe")
        self.assertEqual(ws1, "muhasebe")
        self.assertEqual(skills.get_active_workspace(), "muhasebe")
        ws_info = skills.list_workspaces()
        self.assertEqual(ws_info["active"], "muhasebe")
        self.assertIn("kisisel", ws_info["presets"])

        ctx_muh = skills.prompt_context("Günaydın, bugün neler var?")
        self.assertLessEqual(len(ctx_muh), 1800)
        self.assertIn("muhasebe", ctx_muh)
        self.assertIn("kanıta dayalı", ctx_muh)
        self.assertIn("Özel Fatura Kontrolü", ctx_muh)

        ws2 = skills.set_active_workspace("kisisel")
        self.assertEqual(ws2, "kisisel")
        ctx_kis = skills.prompt_context("Günaydın, bugün neler var?")
        self.assertIn("kisisel", ctx_kis)
        self.assertNotIn("Özel Fatura Kontrolü", ctx_kis)

        # 3. Workspace-scoped RAG index & search
        d_muh = rag.index_text(
            "ABC Lojistik VKN 1234567890 KDV %20 kurumsal fatura anlaşması.",
            title="ABC Anlaşması",
            workspace="muhasebe",
        )
        d_kis = rag.index_text(
            "Hafta sonu aile pikniği alışveriş listesi ve mangal hazırlığı.",
            title="Piknik Notu",
            workspace="kisisel",
        )

        muh_hits = rag.search("ABC Lojistik fatura", top_k=5, workspace="muhasebe")
        self.assertTrue(muh_hits)
        self.assertEqual([h["doc_id"] for h in muh_hits], [d_muh["doc_id"]])

        muh_cross = rag.search("aile pikniği mangal", top_k=5, workspace="muhasebe")
        self.assertFalse(any(h["doc_id"] == d_kis["doc_id"] for h in muh_cross))

        kis_hits = rag.search("piknik mangal alışveriş", top_k=5, workspace="kisisel")
        self.assertTrue(kis_hits)
        self.assertEqual([h["doc_id"] for h in kis_hits], [d_kis["doc_id"]])

    def test_folder_watcher_rag_and_invoice_scan_and_secret_skip(self):
        watch_dir = self.root / "gelen_evrak"
        watch_dir.mkdir(parents=True, exist_ok=True)
        notices: list[str] = []
        automation.ON_NOTICE = notices.append

        rule = automation.add_watch_rule(str(watch_dir), mode="invoice_scan", workspace="muhasebe")
        self.assertEqual(rule["mode"], "invoice_scan")

        order_file = watch_dir / "siparis_01.txt"
        order_file.write_text(
            "Müşteri: Delta Teknoloji A.Ş.\nVKN: 1234567890\nHizmet: Sunucu Bakımı\nToplam Tutar: 14500.00 TL\n",
            encoding="utf-8",
        )
        secret_file = watch_dir / ".env"
        secret_file.write_text("SECRET_TOKEN=supersecret123\n", encoding="utf-8")

        res1 = automation.scan_watch_rules_once()
        self.assertEqual(len(res1), 1)
        self.assertEqual(len(notices), 1)
        self.assertIn("1234567890", notices[0])

        # Indexed into RAG in muhasebe workspace; .env skipped
        docs_list = rag.list_docs(limit=20, workspace="muhasebe")
        self.assertEqual(len(docs_list), 1)
        self.assertIn("siparis_01.txt", docs_list[0]["title"])
        self.assertFalse(any("supersecret123" in h["text"] or h["title"] == ".env"
                             for h in rag.search("supersecret123 SECRET_TOKEN", workspace="tumu")))
        self.assertEqual(len(rag.list_docs(limit=50, workspace="tumu")), 1)

        audits = workflows.recent_audit(10, category="watcher")
        self.assertTrue(any(a["action"] == "invoice_candidate" for a in audits))

        # Second scan deduplicates by SHA-256
        res2 = automation.scan_watch_rules_once()
        self.assertEqual(res2, [])
        self.assertEqual(len(notices), 1)

    def test_snapshot_create_modify_and_one_click_restore(self):
        target = self.root / "proje" / "ayar.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        orig_bytes = b"ayar=orijinal\nmod=guvenli\n"
        target.write_bytes(orig_bytes)

        snap = automation.create_snapshot(str(target), note="Düzenleme öncesi")
        self.assertTrue(Path(snap["backup_path"]).is_file())

        target.write_bytes(b"ayar=BOZUK\n")
        self.assertNotEqual(target.read_bytes(), orig_bytes)

        restored = automation.restore_snapshot(snap["id"])
        self.assertTrue(restored.get("ok", True))
        self.assertEqual(target.read_bytes(), orig_bytes)

        snaps = automation.list_snapshots(10)
        self.assertEqual(snaps[0]["id"], snap["id"])
        self.assertTrue(snaps[0]["restored_ts"])

        audits = workflows.recent_audit(10, category="snapshot")
        self.assertGreaterEqual(len(audits), 2)

    def test_audio_meeting_transcription_actions_and_ui_upload(self):
        transcript_text = (
            "Karar: ABC Makina VKN 1234567890 ile yıllık bakım anlaşması onaylandı.\n"
            "Aksiyon: Yarın 48500 TL tutarında fatura taslağı hazırlanacak.\n"
        )
        automation.TRANSCRIBE_FN = lambda p: transcript_text

        up = uibridge.ui_upload("toplanti.wav", "audio/wav", b"RIFFdemo")
        self.assertTrue(up["ok"], up)
        data = up["data"]
        self.assertEqual(data["kind"], "audio")
        self.assertIn("ABC Makina", data["transcript"])
        actions = data["actions"]
        self.assertTrue(actions["decisions"])
        self.assertTrue(actions["actions"])
        self.assertTrue(any("48500" in a for a in actions["amounts"]))
        self.assertIn("1234567890", actions["tax_ids"])

        hits = rag.search("ABC Makina bakım anlaşması 48500", top_k=3)
        self.assertTrue(hits)
        self.assertEqual(hits[0]["doc_id"], data["doc_id"])

    def test_roi_summary_and_accounting_csv_export(self):
        draft = workflows.draft_invoice_data(
            "Yıldız Mühendislik Ltd.",
            "1234567890",
            [{"name": "Danışmanlık", "qty": "2", "unit_price": "5000.00"}],
            vat_rate=20,
            currency="TRY",
            source_ref="test_v3",
        )
        workflows.CONFIRM = lambda k, t: True
        app = workflows.approve_invoice_data(draft["id"])
        self.assertTrue(app["ok"])

        rag.index_text("Muhasebe dönem sonu kontrol listesi.", title="Kontrol", workspace="muhasebe")
        roi = automation.roi_summary()
        self.assertEqual(roi["invoices_approved"], 1)
        self.assertEqual(roi["invoices_draft"], 0)
        self.assertEqual(Decimal(roi["approved_total_try"]), Decimal("12000.00"))
        self.assertGreaterEqual(roi["docs_indexed"], 1)
        self.assertGreater(roi["est_minutes_saved"], 0)

        exp = automation.export_invoices_csv(status="approved")
        self.assertTrue(exp["ok"])
        self.assertEqual(exp["count"], 1)
        csv_path = Path(exp["path"])
        self.assertTrue(csv_path.is_file())
        raw = csv_path.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))

        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        self.assertEqual(
            rows[0],
            ["id", "tarih", "onay_tarihi", "musteri", "vkn_tckn", "ara_toplam",
             "kdv_orani", "kdv_tutari", "genel_toplam", "para_birimi", "durum", "kaynak"],
        )
        self.assertEqual(rows[1][0], draft["id"])
        self.assertEqual(rows[1][3], "Yıldız Mühendislik Ltd.")
        self.assertEqual(rows[1][8], "12000.00")

    def test_telegram_owner_allowlist_inline_invoice_approval_and_briefing(self):
        _MockTelegramHandler.calls = []
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockTelegramHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            channels.API_BASE = f"http://127.0.0.1:{port}"
            channels.save_telegram_config(
                bot_token="123456:TESTTOKEN",
                owner_chat_id="999001",
                enabled=True,
                briefing_times=["09:00"],
            )
            st = channels.telegram_status()
            self.assertTrue(st["configured"])
            self.assertEqual(st["owner_chat_id"], "999001")
            self.assertNotIn("123456:TESTTOKEN", json.dumps(st))

            bot = channels.TelegramBot(token="123456:TESTTOKEN", owner_chat_id="999001")

            # 1. Unauthorized chat_id blocked and audited
            unauth = bot.handle_update({
                "update_id": 1,
                "message": {"chat": {"id": 777777}, "from": {"id": 777777}, "text": "/brifing"},
            })
            self.assertFalse(unauth["ok"])
            self.assertEqual(unauth["reason"], "unauthorized")
            self.assertEqual(len(_MockTelegramHandler.calls), 0)
            audits = workflows.recent_audit(10, category="telegram")
            self.assertTrue(any(a["action"] == "unauthorized_blocked" and a["target"] == "777777" for a in audits))

            # Prepare a draft invoice
            draft = workflows.draft_invoice_data(
                "Kuzey Yazılım Ltd.",
                "9876543210",
                [{"name": "Lisans", "qty": 1, "unit_price": "2500.00"}],
                vat_rate=20,
            )

            # 2. /brifing sends executive summary
            bot.handle_update({
                "update_id": 2,
                "message": {"chat": {"id": 999001}, "from": {"id": 999001}, "text": "/brifing"},
            })
            brief_calls = [c for c in _MockTelegramHandler.calls if c["method"] == "sendMessage"]
            self.assertTrue(brief_calls)
            self.assertIn("Taslak", brief_calls[-1]["payload"]["text"])

            # 3. /faturalar sends inline keyboard markup
            bot.handle_update({
                "update_id": 3,
                "message": {"chat": {"id": 999001}, "from": {"id": 999001}, "text": "/faturalar"},
            })
            inv_call = [c for c in _MockTelegramHandler.calls if c["method"] == "sendMessage"][-1]
            markup = inv_call["payload"].get("reply_markup") or {}
            kb_flat = [btn["callback_data"] for row in markup.get("inline_keyboard", []) for btn in row]
            self.assertIn(f"approve_inv:{draft['id']}", kb_flat)

            # 4. Owner callback_query approve_inv:<id> approves & archives even if default CONFIRM=False
            workflows.CONFIRM = lambda k, t: False
            bot.handle_update({
                "update_id": 4,
                "callback_query": {
                    "id": "cb_1",
                    "from": {"id": 999001},
                    "data": f"approve_inv:{draft['id']}",
                    "message": {"chat": {"id": 999001}, "message_id": 10},
                },
            })
            approved = workflows.list_invoices_data("approved")
            self.assertEqual(len(approved), 1)
            self.assertEqual(approved[0]["id"], draft["id"])
            self.assertTrue(Path(approved[0]["export_path"]).is_file())
            self.assertTrue(any(c["method"] == "answerCallbackQuery" for c in _MockTelegramHandler.calls))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_hud_v3_dom_contracts(self):
        html = (BASE / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.lower().count("</script>"), 1)
        self.assertEqual(html.lower().count("backdrop-filter"), 0)
        for dom_id in (
            "hubWsSelect",
            "hubRoiStrip",
            "hubWatchList",
            "hubSnapList",
            "hubSkillList",
            "hubTgForm",
            "hubBriefOut",
            "hubAutoSleepBtn",
        ):
            self.assertIn(f'id="{dom_id}"', html, dom_id)

    def test_auto_sleep_toggle_and_ram_guard_thresholds(self):
        from unittest import mock
        import friday as f

        self.assertGreaterEqual(f.PERF_PROFILES["hafif"]["unload_idle"], 900)
        self.assertGreaterEqual(f.PERF_PROFILES["hafif"]["ram_limit"], 92)
        orig_as = f.AUTO_SLEEP
        orig_mode = f.PERF_MODE
        tmp_pf = Path(self.tmp) / "perf_as.json"
        try:
            with mock.patch.object(f, "PERF_FILE", tmp_pf):
                res = uibridge.ui_action("auto_sleep_set", {"enabled": False})
                self.assertTrue(res["ok"])
                self.assertFalse(res["data"]["auto_sleep"])
                self.assertNotIn("--sleep-idle-seconds", f.LLAMA_ARGS)
                self.assertIs(json.loads(tmp_pf.read_text(encoding="utf-8"))["auto_sleep"], False)

                st = uibridge.ui_action("brain_status", {})
                self.assertTrue(st["ok"])
                self.assertIs(st["data"]["auto_sleep"], False)
        finally:
            f.AUTO_SLEEP = orig_as
            f.apply_perf_mode(orig_mode, persist=False, _respect_env=True)


if __name__ == "__main__":
    unittest.main()
