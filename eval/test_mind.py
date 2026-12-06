"""Özerk Düşünme Motoru v2 (mind.py), idle entegrasyonu, uibridge rotaları ve HUD DOM sözleşme testleri.

%100 izole (tempfile.mkdtemp + geçici SQLite DB; tüm modül globalleri tearDown'da geri yüklenir).
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(BASE))

_BOOT_DIR = tempfile.mkdtemp(prefix="friday_mind_boot_")
os.environ.setdefault("FRIDAY_DB", os.path.join(_BOOT_DIR, "mind_boot.db"))
os.environ.setdefault("FRIDAY_BACKEND", "ollama")

import friday      # noqa: E402
import history     # noqa: E402
import idle        # noqa: E402
import mind        # noqa: E402
import rag         # noqa: E402
import reminders   # noqa: E402
import skills      # noqa: E402
import uibridge    # noqa: E402
import workflows   # noqa: E402

_MISSING = object()


class MindTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_mind_test_"))
        self.db_path = self.tmp / "mind_test.db"
        self.assertNotEqual(self.db_path.resolve(), (BASE / "memory.db").resolve())

        self._saved = []
        targets = [
            (mind, "DB_PATH"),
            (mind, "BRAIN_FN"),
            (mind, "CHECK_FN"),
            (mind, "ON_EVENT"),
            (workflows, "DB_PATH"),
            (workflows, "EXPORTS_DIR"),
            (workflows, "CONFIRM"),
            (rag, "DB_PATH"),
            (skills, "WORKSPACE_FILE"),
            (skills, "SKILLS_DIR"),
            (idle, "RAM_BUSY"),
            (idle, "MAX_TOKENS"),
            (idle, "CHECK_FN"),
            (idle, "brain"),
            (idle, "emit"),
            (idle, "last_input"),
            (idle, "busy"),
            (reminders, "DB_PATH"),
            (history, "DB_PATH"),
        ]
        for mod, attr in targets:
            self._saved.append((mod, attr, getattr(mod, attr, _MISSING)))

        self._orig_env_db = os.environ.get("FRIDAY_DB")
        os.environ["FRIDAY_DB"] = str(self.db_path)

        if idle._db is not None:
            idle._db.close()
            idle._db = None
        idle.PAUSE.clear()
        idle._stop.clear()

        mind.DB_PATH = self.db_path
        mind.BRAIN_FN = None
        mind.CHECK_FN = None
        mind.ON_EVENT = None

        workflows.DB_PATH = self.db_path
        workflows.EXPORTS_DIR = self.tmp / "exports" / "invoices"
        workflows.CONFIRM = lambda kind, text: True

        rag.DB_PATH = self.db_path
        reminders.DB_PATH = self.db_path
        history.DB_PATH = self.db_path

        skills.WORKSPACE_FILE = self.tmp / "data" / "workspace.json"
        skills.SKILLS_DIR = self.tmp / "skills"
        skills.set_active_workspace("genel")

        self.events = []
        idle.emit = self.events.append
        idle.brain = None
        idle.last_input = time.time() - 3600
        idle.busy = lambda: False

    def tearDown(self):
        idle.PAUSE.clear()
        idle._stop.clear()
        if idle._db is not None:
            idle._db.close()
            idle._db = None

        for mod, attr, val in reversed(self._saved):
            if val is _MISSING:
                if hasattr(mod, attr):
                    delattr(mod, attr)
            else:
                setattr(mod, attr, val)

        if self._orig_env_db is None:
            os.environ.pop("FRIDAY_DB", None)
        else:
            os.environ["FRIDAY_DB"] = self._orig_env_db

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_radar_snapshot_gathers_rag_invoices_and_threads(self):
        rag.index_text(
            "Acme A.Ş. yıllık bakım sözleşmesi yenileme maddesi ve 45.000 TRY bedel içerir.",
            title="Acme Bakım Sözleşmesi",
            workspace="genel",
        )
        draft = workflows.draft_invoice_data(
            customer="Acme A.Ş.",
            tax_id="1234567890",
            items=[{"name": "Bakım Hizmeti", "qty": 1, "unit_price": "1000"}],
            vat_rate=20,
        )
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "UPDATE invoice_drafts SET ts='2020-01-01T10:00:00' WHERE id=?",
                (draft["id"],),
            )
            conn.commit()
        thread = mind.add_focus_thread("Acme sözleşme yenileme takibi", priority=4)

        snap = mind.gather_radar_snapshot()
        self.assertIsInstance(snap, dict)
        self.assertTrue(snap.get("fingerprint"))

        rag_docs = snap.get("rag_docs") or []
        self.assertTrue(any("Acme" in str(d) for d in rag_docs), rag_docs)

        inv_drafts = snap.get("invoice_drafts") or []
        matching_drafts = [d for d in inv_drafts if d.get("id") == draft["id"]]
        self.assertEqual(len(matching_drafts), 1, inv_drafts)
        self.assertTrue(matching_drafts[0].get("aging"), matching_drafts[0])

        threads = snap.get("open_threads") if "open_threads" in snap else snap.get("threads", [])
        self.assertTrue(any(thread["id"] in str(t) for t in threads), threads)

    def test_multistep_cognitive_cycle_runs_probes_and_critique_gate(self):
        rag.index_text(
            "Kuzey Lojistik Q4 tedarik sözleşmesi 15 Aralık tarihinde sona eriyor.",
            title="Kuzey Lojistik Sözleşmesi",
            workspace="genel",
        )
        thread = mind.add_focus_thread("Kuzey Lojistik sözleşme analizi", priority=4)

        low_calls = []

        def low_conf_brain(messages):
            low_calls.append(messages)
            if len(low_calls) == 1:
                return json.dumps({
                    "topic": "Kuzey Lojistik sözleşme analizi",
                    "probes": [{"tool": "rag_search", "query": "Kuzey Lojistik"}],
                    "skip": False,
                }, ensure_ascii=False)
            return json.dumps({
                "insight": {
                    "title": "Belirsiz Tahmin",
                    "body": "Yeterli kanıt yok.",
                    "confidence": 0.40,
                    "importance": 1,
                },
                "next_question": "Daha fazla veri var mı?",
                "resolved": False,
                "actions": [
                    {"kind": "goal", "title": "Reddedilmeli", "rationale": "Düşük güven", "payload": {"title": "x"}}
                ],
            }, ensure_ascii=False)

        res_low = mind.run_cognitive_cycle(
            topic="Kuzey Lojistik sözleşme analizi",
            think_fn=low_conf_brain,
            force=True,
        )
        self.assertTrue(res_low.get("ok", True))
        self.assertEqual(len(low_calls), 2)
        synth_text_low = json.dumps(low_calls[1], ensure_ascii=False)
        self.assertIn("Kuzey Lojistik", synth_text_low)
        self.assertEqual(mind.state_snapshot().get("insights", []), [])
        self.assertEqual(mind.state_snapshot().get("actions", []), [])

        fresh_thread = mind.add_focus_thread("Sözleşme bitiş hatırlatması", priority=5)
        high_calls = []

        def high_conf_brain(messages):
            high_calls.append(messages)
            if len(high_calls) == 1:
                return "```json\n" + json.dumps({
                    "topic": "Sözleşme bitiş hatırlatması",
                    "probes": [{"tool": "rag_search", "query": "15 Aralık sözleşme"}],
                    "skip": False,
                }, ensure_ascii=False) + "\n```"
            return "```json\n" + json.dumps({
                "insight": {
                    "title": "Kuzey Lojistik Sözleşmesi Yaklaşıyor",
                    "body": "Belgeye göre Kuzey Lojistik sözleşmesi 15 Aralık tarihinde bitiyor; yenileme planlanmalı.",
                    "confidence": 0.88,
                    "importance": 2,
                },
                "next_question": "Yeni teklif tutarı ne olmalı?",
                "resolved": False,
                "actions": [
                    {
                        "kind": "chat_followup",
                        "title": "Sözleşme yenileme değerlendir",
                        "rationale": "15 Aralık bitiş tarihi bulundu.",
                        "payload": {"prompt": "Kuzey Lojistik sözleşmesi için yenileme taslağı hazırla."},
                    }
                ],
            }, ensure_ascii=False) + "\n```"

        events = []
        mind.ON_EVENT = events.append
        res_high = mind.run_cognitive_cycle(
            topic="Sözleşme bitiş hatırlatması",
            think_fn=high_conf_brain,
            force=True,
        )
        self.assertTrue(res_high.get("ok"))
        self.assertTrue(res_high.get("ran"))
        self.assertIn("rag_search", str(res_high.get("probes_used", [])))

        snap = mind.state_snapshot()
        insights = snap.get("insights", [])
        self.assertEqual(len(insights), 1)
        self.assertGreaterEqual(float(insights[0]["confidence"]), 0.65)
        self.assertEqual(len(snap.get("actions", [])), 1)

        threads = {t["id"]: t for t in mind.list_threads(status="open", limit=20)}
        self.assertIn(fresh_thread["id"], threads)
        self.assertEqual(threads[fresh_thread["id"]]["step_count"], 1)
        self.assertTrue(any(e.get("type") == "mind_state" for e in events))

    def test_resolve_action_executes_and_learns_feedback(self):
        draft = workflows.draft_invoice_data(
            customer="Beta Teknoloji",
            tax_id="1234567890",
            items=[{"name": "Danışmanlık", "qty": 2, "unit_price": "500"}],
            vat_rate=20,
        )

        def sentinel_confirm(kind, text):
            raise AssertionError("workflows.CONFIRM doğrudan çağrılmamalı/değiştirilmemeli")

        workflows.CONFIRM = sentinel_confirm

        calls = []

        def action_brain(messages):
            calls.append(messages)
            if len(calls) == 1:
                return json.dumps({
                    "topic": "Bekleyen işlemler",
                    "probes": [{"tool": "invoices_pending", "query": ""}],
                    "skip": False,
                }, ensure_ascii=False)
            return json.dumps({
                "insight": {
                    "title": "Bekleyen Fatura ve Beceriler",
                    "body": "Beta Teknoloji taslağı onay bekliyor, fatura kontrol becerisi ve takip öneriliyor.",
                    "confidence": 0.90,
                    "importance": 2,
                },
                "next_question": "",
                "resolved": True,
                "actions": [
                    {
                        "kind": "invoice_review",
                        "title": "Beta Teknoloji faturasını onayla",
                        "rationale": "Bekleyen taslak",
                        "payload": {"draft_id": draft["id"]},
                    },
                    {
                        "kind": "skill",
                        "title": "Hızlı fatura kontrol becerisi ekle",
                        "rationale": "Tekrarlayan süreç",
                        "payload": {
                            "slug": "beta-fatura-kontrol",
                            "title": "Beta Fatura Kontrol",
                            "instructions": "Fatura kalemlerini ve VKN bilgisini doğrula.",
                            "triggers": "beta fatura",
                            "workspace": "genel",
                        },
                    },
                    {
                        "kind": "chat_followup",
                        "title": "Müşteri özeti iste",
                        "rationale": "Takip sorusu",
                        "payload": {"prompt": "Beta Teknoloji son faturasını özetle."},
                    },
                ],
            }, ensure_ascii=False)

        mind.run_cognitive_cycle(topic="Bekleyen işlemler", think_fn=action_brain, force=True)

        def reject_brain(messages):
            if len(calls) == 2:
                calls.append(messages)
                return json.dumps({"topic": "Hatırlatma testi", "probes": [], "skip": False})
            return json.dumps({
                "insight": {
                    "title": "Ek Hatırlatma Önerisi",
                    "body": "Haftalık kontrol hatırlatıcısı oluşturulabilir.",
                    "confidence": 0.85,
                    "importance": 2,
                },
                "next_question": "",
                "resolved": True,
                "actions": [
                    {
                        "kind": "reminder",
                        "title": "Haftalık kontrol hatırlatması",
                        "rationale": "Düzenli takip",
                        "payload": {"when": "yarın 09:00", "text": "Haftalık kontrol"},
                    }
                ],
            }, ensure_ascii=False)

        mind.run_cognitive_cycle(topic="Hatırlatma testi", think_fn=reject_brain, force=True)

        actions = mind.state_snapshot().get("actions", [])
        by_kind = {a["kind"]: a for a in actions}
        self.assertIn("invoice_review", by_kind)
        self.assertIn("skill", by_kind)
        self.assertIn("chat_followup", by_kind)
        self.assertIn("reminder", by_kind)

        res_inv = mind.resolve_action(by_kind["invoice_review"]["id"], approve=True)
        self.assertTrue(res_inv.get("ok"), res_inv)
        self.assertIs(workflows.CONFIRM, sentinel_confirm)
        approved = workflows.list_invoices_data(status="approved")
        self.assertTrue(any(x["id"] == draft["id"] for x in approved))

        res_skill = mind.resolve_action(by_kind["skill"]["id"], approve=True)
        self.assertTrue(res_skill.get("ok"), res_skill)
        saved_skills = skills.list_skills_data()
        self.assertTrue(any(s["slug"] == "beta-fatura-kontrol" for s in saved_skills))

        res_chat = mind.resolve_action(by_kind["chat_followup"]["id"], approve=True)
        self.assertTrue(res_chat.get("ok"), res_chat)
        self.assertIn("Beta Teknoloji", res_chat.get("prompt", ""))

        res_rej = mind.resolve_action(by_kind["reminder"]["id"], approve=False)
        self.assertTrue(res_rej.get("ok"), res_rej)

        with sqlite3.connect(self.db_path) as conn:
            fb_rows = conn.execute("SELECT category, decision FROM mind_feedback").fetchall()
        self.assertIn(("invoice_review", "approved"), fb_rows)
        self.assertIn(("reminder", "rejected"), fb_rows)

        weights = mind.state_snapshot().get("weights", {})
        if weights:
            self.assertGreater(weights.get("invoice_review", 1.0), weights.get("reminder", 1.0))

    def test_idle_ram_threshold_job_mind_and_yield(self):
        self.assertEqual(idle.RAM_BUSY, 93)
        self.assertGreaterEqual(idle.MAX_TOKENS, 700)
        self.assertEqual(next(iter(idle.JOBS.keys())), "longmem")
        self.assertIn("mind", idle.JOBS)
        self.assertIn("mind", idle.JOB_FUNCS)

        step_calls = []

        def fake_idle_brain(messages):
            step_calls.append(messages)
            if len(step_calls) == 1:
                return json.dumps({
                    "topic": "Sistem durumu özeti",
                    "probes": [{"tool": "goals_list", "query": ""}],
                    "skip": False,
                })
            return json.dumps({
                "insight": {
                    "title": "Arka Plan Özeti",
                    "body": "Bekleyen kritik hedef yok, sistem normal.",
                    "confidence": 0.82,
                    "importance": 2,
                },
                "next_question": "",
                "resolved": True,
                "actions": [],
            })

        mind.add_focus_thread("Sistem durumu özeti", priority=3)
        idle.brain = fake_idle_brain
        idle.job_mind()
        self.assertEqual(len(step_calls), 2)
        self.assertTrue(any("Arka Plan Özeti" in b for b in idle.pending_brief()))

        idle.PAUSE.set()
        with self.assertRaises(idle.Yield):
            idle.job_mind()

    def test_uibridge_routes_and_hud_dom_contracts(self):
        st0 = uibridge.ui_action("mind_state")
        self.assertTrue(st0.get("ok"), st0)
        self.assertIn("threads", st0.get("data", {}))

        added = uibridge.ui_action("mind_focus_add", {"topic": "Q4 bütçe kontrolü", "priority": 4})
        self.assertTrue(added.get("ok"), added)
        threads = added.get("data", {}).get("threads", [])
        self.assertTrue(any("Q4 bütçe" in t.get("topic", "") for t in threads), threads)
        tid = next(t["id"] for t in threads if "Q4 bütçe" in t.get("topic", ""))

        # Bir döngü çalıştırıp aksiyonu uibridge üzerinden çöz
        seq = [0]

        def two_step_brain(messages):
            seq[0] += 1
            if seq[0] == 1:
                return json.dumps({"topic": "Q4 bütçe kontrolü", "probes": [], "skip": False})
            return json.dumps({
                "insight": {
                    "title": "Bütçe İnceleme",
                    "body": "Q4 bütçe kalemleri için takip sorusu hazır.",
                    "confidence": 0.87,
                    "importance": 2,
                },
                "next_question": "",
                "resolved": False,
                "actions": [
                    {
                        "kind": "chat_followup",
                        "title": "Bütçe analizi başlat",
                        "rationale": "Kullanıcı odağı",
                        "payload": {"prompt": "Q4 bütçesini analiz et."},
                    }
                ],
            })

        mind.BRAIN_FN = two_step_brain
        mind.run_cognitive_cycle(topic="Q4 bütçe kontrolü", force=True)
        act_id = mind.state_snapshot()["actions"][0]["id"]

        resolved = uibridge.ui_action("mind_action_resolve", {"id": act_id, "approve": True})
        self.assertTrue(resolved.get("ok"), resolved)
        self.assertIn("Q4", resolved.get("data", {}).get("prompt", ""))

        dismissed = uibridge.ui_action("mind_thread_dismiss", {"id": tid})
        self.assertTrue(dismissed.get("ok"), dismissed)

        html = (BASE / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count("</script>"), 1)
        self.assertNotIn("backdrop-filter", html.lower())
        for dom_id in (
            "innerThinkBtn",
            "innerFocusForm",
            "innerFocusInput",
            "innerMindActions",
            "innerMindThreads",
        ):
            self.assertIn(dom_id, html, f"Eksik DOM ID: {dom_id}")

    def test_anti_repetition_fuzzy_insight_and_decided_action_dedup(self):
        step = [0]

        def scripted_brain(messages):
            step[0] += 1
            n = step[0]
            if n in (1, 3, 5):
                return json.dumps({
                    "topic": "Model Entegrasyonu" if n < 5 else "Kuzey Lojistik Fatura Takibi",
                    "probes": [],
                    "skip": False,
                }, ensure_ascii=False)
            if n == 2:
                return json.dumps({
                    "insight": {
                        "title": "Model Entegrasyonu Çelişkisi ve Veri Kayıt Gerekliliği",
                        "body": "Sistemde instruct model görünürken Uncensored dosya adı geçiyor, kayıt kontrol edilmeli.",
                        "confidence": 0.85,
                        "importance": 2,
                    },
                    "next_question": "",
                    "resolved": False,
                    "actions": [
                        {
                            "kind": "skill",
                            "title": "Yeni Model Entegrasyonu",
                            "rationale": "Kayıt doğrulama",
                            "payload": {"slug": "model-entegrasyon", "title": "Model Entegrasyonu", "instructions": "Kontrol et."},
                        },
                        {
                            "kind": "chat_followup",
                            "title": "Model Doğrulama",
                            "rationale": "Kullanıcıya sor",
                            "payload": {"question": "Detaylı soru?"},
                        },
                    ],
                }, ensure_ascii=False)
            if n == 4:
                return json.dumps({
                    "insight": {
                        "title": "Model Entegrasyonu Çelişkisi ve Kayıt Mimarisi Durumu",
                        "body": "Sistemde instruct model görünürken Uncensored dosya adı geçiyor, mimari doğrulanmalı.",
                        "confidence": 0.80,
                        "importance": 2,
                    },
                    "next_question": "",
                    "resolved": False,
                    "actions": [
                        {
                            "kind": "skill",
                            "title": "Yeni Model Entegrasyonu",
                            "rationale": "Tekrar",
                            "payload": {"slug": "model-entegrasyon", "title": "Model Entegrasyonu", "instructions": "Tekrar."},
                        },
                    ],
                }, ensure_ascii=False)
            return json.dumps({
                "insight": {
                    "title": "Kuzey Lojistik Fatura Onayı Bekliyor",
                    "body": "Taslak numarası incelendi ve onay bekliyor.",
                    "confidence": 0.88,
                    "importance": 2,
                },
                "next_question": "",
                "resolved": True,
                "actions": [
                    {
                        "kind": "skill",
                        "title": "Yeni Model Entegrasyonu",
                        "rationale": "Onaylanmış eski aksiyon tekrar önerilmemeli",
                        "payload": {"slug": "model-entegrasyon", "title": "Model Entegrasyonu", "instructions": "Tekrar."},
                    },
                    {
                        "kind": "reminder",
                        "title": "Fatura kontrolü hatırlat",
                        "rationale": "Yeni aksiyon",
                        "payload": {"when": "yarın 10:00", "text": "Fatura onayı kontrolü"},
                    },
                ],
            }, ensure_ascii=False)

        r1 = mind.run_cognitive_cycle(think_fn=scripted_brain, force=True)
        self.assertIsNotNone(r1["insight"])
        self.assertEqual(len(r1["actions_added"]), 2)
        a_skill = next(a for a in r1["actions_added"] if a["kind"] == "skill")
        a_chat = next(a for a in r1["actions_added"] if a["kind"] == "chat_followup")

        res_skill = mind.resolve_action(a_skill["id"], approve=True)
        self.assertTrue(res_skill["ok"])
        res_chat = mind.resolve_action(a_chat["id"], approve=True)
        self.assertTrue(res_chat["ok"])
        self.assertEqual(res_chat["prompt"], "Detaylı soru?")

        # Tur 2: yeniden ifade edilmiş benzer içgörü bulanık tekilleştirmeye takılmalı
        r2 = mind.run_cognitive_cycle(think_fn=scripted_brain, force=True)
        self.assertIsNone(r2["insight"])
        self.assertEqual(r2["actions_added"], [])

        # Tur 3: yepyeni içgörü kaydedilirken onaylanmış eski 'skill' aksiyonu elenmeli, yeni reminder eklenmeli
        r3 = mind.run_cognitive_cycle(topic="Kuzey Lojistik Fatura Takibi", think_fn=scripted_brain, force=True)
        self.assertIsNotNone(r3["insight"])
        added_kinds = [a["kind"] for a in r3["actions_added"]]
        self.assertNotIn("skill", added_kinds)
        self.assertIn("reminder", added_kinds)

    def test_reminder_failure_status_and_atomic_resolve_and_thread_rotation(self):
        import concurrent.futures

        t1 = mind.add_focus_thread("İstanbul Bütçe Planı", priority=4)
        t1_dup = mind.add_focus_thread("istanbul bütçe planı", priority=4)
        self.assertEqual(t1["id"], t1_dup["id"])

        draft1 = workflows.draft_invoice_data(
            customer="Acme A.Ş.", tax_id="1111111111",
            items=[{"name": "Lisans", "qty": 1, "unit_price": "100"}], vat_rate=20,
        )
        draft2 = workflows.draft_invoice_data(
            customer="Beta A.Ş.", tax_id="2222222222",
            items=[{"name": "Lisans", "qty": 1, "unit_price": "200"}], vat_rate=20,
        )

        # İlk döngüde reminder (kötü 'when'), goal ve iki farklı fatura taslağı üret
        c = [0]

        def multi_brain(messages):
            c[0] += 1
            if c[0] == 1:
                return json.dumps({"topic": "İstanbul Bütçe Planı", "probes": [], "skip": False})
            return json.dumps({
                "insight": {
                    "title": "Fatura ve Hedef İncelemesi",
                    "body": "Acme ve Beta faturaları ile yeni hedef hazır.",
                    "confidence": 0.9,
                    "importance": 2,
                },
                "next_question": "Sonraki adım?",
                "resolved": False,
                "actions": [
                    {"kind": "reminder", "title": "Hatalı tarih hatırlatıcı", "rationale": "Test",
                     "payload": {"when": "yarın 09:00", "text": "Kontrol et"}},
                    {"kind": "goal", "title": "Yıllık bütçe hedefi", "rationale": "Test",
                     "payload": {"title": "Yıllık Bütçe"}},
                    {"kind": "invoice_review", "title": "Acme A.Ş. fatura taslağını onayla", "rationale": "Test",
                     "payload": {"draft_id": draft1["id"]}},
                    {"kind": "invoice_review", "title": "Beta A.Ş. fatura taslağını onayla", "rationale": "Test",
                     "payload": {"draft_id": draft2["id"]}},
                ],
            }, ensure_ascii=False)

        r = mind.run_cognitive_cycle(topic="İstanbul Bütçe Planı", think_fn=multi_brain, force=True)
        self.assertEqual(len(r["actions_added"]), 3)  # _MAX_ACTIONS_PER_CYCLE == 3
        actions = mind.state_snapshot()["actions"]
        rem = next(a for a in actions if a["kind"] == "reminder")
        goal_act = next(a for a in actions if a["kind"] == "goal")

        res_rem = mind.resolve_action(rem["id"], approve=True)
        self.assertFalse(res_rem["ok"])
        self.assertEqual(res_rem["status"], "failed")

        # Eşzamanlı onay yarışı: goal yalnızca 1 kez eklenmeli
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(mind.resolve_action, goal_act["id"], True)
            f2 = pool.submit(mind.resolve_action, goal_act["id"], True)
            outcomes = [f1.result(), f2.result()]
        self.assertEqual(sum(1 for o in outcomes if o.get("ok")), 1, outcomes)
        with sqlite3.connect(self.db_path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM goals").fetchone()[0], 1)

        # Bozuk JSON ile ilerleme yok: ardışık force=False döngüsü sonsuz dönmeyip atlamalı
        mind.add_focus_thread("Tekrar Döngü Testi", priority=5)
        r_bad = mind.run_cognitive_cycle(think_fn=lambda m: "bozuk json", force=False)
        self.assertTrue(r_bad["ran"])
        r_skip = mind.run_cognitive_cycle(think_fn=lambda m: "bozuk json", force=False)
        # İkinci açık konu ("İstanbul Bütçe Planı") varsa ona döner; tümü durduğunda atlar
        if r_skip["ran"]:
            r_skip2 = mind.run_cognitive_cycle(think_fn=lambda m: "bozuk json", force=False)
            self.assertFalse(r_skip2["ran"])


if __name__ == "__main__":
    unittest.main()
