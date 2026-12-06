"""Dinleyip düşünme (overhear) testleri: sahte ses/kimlik, geçici FRIDAY_DB, sahte beyin. Gerçek mikrofon, model,
kamera ya da GERÇEK memory.db yok.

& $PY -m unittest discover -s eval -p "test_*.py"
"""
import contextlib
import io
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(BASE))
os.environ.setdefault("FRIDAY_DB", os.path.join(tempfile.mkdtemp(prefix="friday_overhear_test_"), "test.db"))

import voice      # noqa: E402
import overhear   # noqa: E402
import idle       # noqa: E402

_guard = mock.patch.object(voice.sd, "InputStream", side_effect=AssertionError("testte gerçek mikrofon açılmamalı"))


def setUpModule():
    _guard.start()


def tearDownModule():
    _guard.stop()


def unit(v):
    v = np.asarray(v, dtype=np.float64)
    return v / np.linalg.norm(v)


OWNER, ANNE, STRANGER = 1, 2, 3  # sesin ilk örneği kimin konuştuğunu taşır (sahte _embed)
EMB = {OWNER: unit([1, 0.05, 0]), ANNE: unit([0, 1, 0]), STRANGER: unit([0, 0, 1])}


def audio(who, sec=2.0):
    a = np.zeros(int(voice.RATE * sec), np.int16)
    a[0] = who
    return a


# --- 1) voice.py: yakalama kapıları ---------------------------------------------------------------------------
class CaptureTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = Path(self.dir.name)
        np.save(d / "sahip.npy", unit([1, 0, 0]))
        np.save(d / "anne.npy", unit([0, 1, 0]))  # sahibe benzemeyen bir ev halkı profili
        self.captured = []
        for p in (mock.patch.object(voice, "PROFILE", d / "sahip.npy"),
                  mock.patch.object(voice, "BANK", d / "sahip_bank.npy"),
                  mock.patch.object(voice, "_embed", lambda a: EMB[int(a[0])]),
                  mock.patch.object(voice, "last_speaker", None),
                  mock.patch.object(voice, "_speaking", [False, 0.0]),
                  mock.patch.object(voice, "OVERHEAR", True),
                  mock.patch.object(voice, "ON_OVERHEAR", lambda t, ts: self.captured.append((t, ts))),
                  mock.patch.object(voice, "GUEST_PRESENT", lambda: False),
                  mock.patch.object(voice, "OWNER_FACE_OK", lambda: True)):
            p.start()
            self.addCleanup(p.stop)
        voice.PAUSED.clear()
        self.addCleanup(voice.PAUSED.clear)

    def over(self, who, text="bugün toplantı var saat üçte", sec=2.0, accurate=None):
        """tiny metni `text`; doğru model metni `accurate` (verilmezse aynısı). Gerçek whisper yüklenmez."""
        self.accurate_calls = []

        def fake(model, a, prompt, beam=1):
            self.accurate_calls.append((model, prompt, beam))
            if isinstance(accurate, Exception):
                raise accurate
            return text if accurate is None else accurate
        with mock.patch.object(voice, "_load_whisper", lambda: "ACCURATE"), \
                mock.patch.object(voice, "_transcribe", fake):
            voice._overhear(audio(who, sec), text)
            voice._overhear_drain()  # yeniden yazım arka plan işçisinde: bitmesini bekle (yamalar aktifken)
        return self.captured

    def test_wake_loop_not_blocked_by_accurate_model(self):
        gate, called, tids = threading.Event(), [], []

        def slow(model, a, prompt, beam=1):
            tids.append(threading.get_ident())
            called.append(beam)
            gate.wait(5)
            return "yarın sabah koşuya çıkacağım"
        with mock.patch.object(voice, "_load_whisper", lambda: "ACCURATE"), \
                mock.patch.object(voice, "_transcribe", slow):
            t0 = time.monotonic()
            voice._overhear(audio(OWNER), "yarın sabah koşuya çıkacağım")
            self.assertLess(time.monotonic() - t0, 1.0)  # çağıran beklemedi
            self.assertEqual(self.captured, [])          # henüz saklanmadı: model hâlâ çalışıyor
            gate.set()
            voice._overhear_drain()
        self.assertEqual(called, [5])
        self.assertNotIn(threading.get_ident(), tids)  # doğru model çağıran iş parçacığında DEĞİL
        self.assertEqual(len(self.captured), 1)

    def test_timestamp_is_when_heard(self):
        gate = threading.Event()

        def slow(model, a, prompt, beam=1):
            gate.wait(5)
            return "yarın sabah koşuya çıkacağım"
        with mock.patch.object(voice, "_load_whisper", lambda: "ACCURATE"), \
                mock.patch.object(voice, "_transcribe", slow):
            before = time.time()
            voice._overhear(audio(OWNER), "yarın sabah koşuya çıkacağım")
            after = time.time()
            time.sleep(0.3)
            gate.set()
            voice._overhear_drain()
        self.assertTrue(before <= self.captured[0][1] <= after)

    def test_queue_full_drops_without_blocking(self):
        gate = threading.Event()

        def slow(model, a, prompt, beam=1):
            gate.wait(5)
            return "yarın sabah koşuya çıkacağım"
        with mock.patch.object(voice, "_load_whisper", lambda: "ACCURATE"), \
                mock.patch.object(voice, "_transcribe", slow):
            t0 = time.monotonic()
            for _ in range(8):  # işçi 1 işte takılı, kuyruk 2: gerisi atılır
                voice._overhear(audio(OWNER), "yarın sabah koşuya çıkacağım")
            self.assertLess(time.monotonic() - t0, 2.0)
            gate.set()
            voice._overhear_drain()
        self.assertLessEqual(len(self.captured), 3)
        self.assertGreaterEqual(len(self.captured), 1)

    def _gate_changes_while_queued(self, change):
        gate = threading.Event()

        def slow(model, a, prompt, beam=1):
            gate.wait(5)
            return "yarın sabah koşuya çıkacağım"
        with mock.patch.object(voice, "_load_whisper", lambda: "ACCURATE"), \
                mock.patch.object(voice, "_transcribe", slow):
            voice._overhear(audio(OWNER), "yarın sabah koşuya çıkacağım")  # kapılar açıkken kuyruğa girdi
            change()
            gate.set()
            voice._overhear_drain()
        return self.captured

    def test_switched_off_before_store_not_stored(self):
        self.addCleanup(voice.set_overhear, True)
        self.assertEqual(self._gate_changes_while_queued(lambda: voice.set_overhear(False)), [])

    def test_paused_before_store_not_stored(self):
        self.assertEqual(self._gate_changes_while_queued(voice.PAUSED.set), [])

    def test_guest_arrives_before_store_not_stored(self):
        state = {"guest": False}
        with mock.patch.object(voice, "GUEST_PRESENT", lambda: state["guest"]):
            self.assertEqual(self._gate_changes_while_queued(lambda: state.update(guest=True)), [])

    def test_owner_face_lost_before_store_not_stored(self):
        state = {"ok": True}
        with mock.patch.object(voice, "OWNER_FACE_OK", lambda: state["ok"]):
            self.assertEqual(self._gate_changes_while_queued(lambda: state.update(ok=False)), [])

    def test_ui_turn_holding_mic_skips_job(self):
        with voice.held():
            self.over(OWNER)
        self.assertEqual(self.captured, [])
        self.assertEqual(self.accurate_calls, [])  # model hiç çalıştırılmadı

    def test_worker_survives_transcription_and_store_errors(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.over(OWNER, accurate=RuntimeError("model bozuk"))
        self.assertEqual(self.captured, [])
        self.assertIn("yeniden yazım başarısız", out.getvalue())  # bozuk model görünür
        self.over(OWNER)  # işçi hâlâ yaşıyor ve sıradaki işi yapıyor
        self.assertEqual(len(self.captured), 1)

        def boom(t, ts):
            raise OSError("disk dolu")
        with mock.patch.object(voice, "ON_OVERHEAR", boom), contextlib.redirect_stdout(io.StringIO()):
            self.over(OWNER)
        self.over(OWNER)
        self.assertEqual(len(self.captured), 2)

    def test_owner_captured(self):
        self.over(OWNER)
        self.assertEqual(len(self.captured), 1)
        self.assertEqual(self.captured[0][0], "bugün toplantı var saat üçte")
        self.assertIsInstance(self.captured[0][1], float)
        self.assertIsNone(voice.last_speaker)  # tur değil: konuşmacı yazılmaz
        self.assertFalse(voice.BANK.exists())  # overhear profili öğretmez

    def test_non_owner_ignored(self):
        self.over(ANNE)
        self.over(STRANGER)
        self.assertEqual(self.captured, [])

    def test_guest_present_ignored(self):
        with mock.patch.object(voice, "GUEST_PRESENT", lambda: True):
            self.over(OWNER)
        self.assertEqual(self.captured, [])

    def test_owner_face_missing_ignored(self):
        with mock.patch.object(voice, "OWNER_FACE_OK", lambda: False):  # sahip kamerada görünmüyor (ev halkı olabilir)
            self.over(OWNER)
        self.assertEqual(self.captured, [])

    def test_disabled_by_flag(self):
        voice.set_overhear(False)
        self.addCleanup(voice.set_overhear, True)
        self.over(OWNER)
        self.assertEqual(self.captured, [])

    def test_paused_ignored(self):
        voice.PAUSED.set()
        self.over(OWNER)
        self.assertEqual(self.captured, [])

    def test_speaking_skipped(self):
        voice._speaking[0] = True  # FRIDAY konuşuyor: kendi sesini saklamasın
        self.over(OWNER)
        self.assertEqual(self.captured, [])

    def test_short_or_meaningless_ignored(self):
        self.over(OWNER, sec=1.0)                 # 1.5 sn'den kısa
        self.over(OWNER, text="")                 # boş
        self.over(OWNER, text="ab")               # çok kısa metin değil ama... (2 karakter sınırda, kabul) -> ayrı
        self.over(OWNER, text="teşekkür ederim.")  # HALLUCINATIONS
        self.over(OWNER, text="x" * 250)          # çok uzun
        self.assertEqual([c[0] for c in self.captured], ["ab"])  # sadece geçerli olan

    def test_stores_accurate_text_not_tiny(self):
        self.over(OWNER, text="yarın sabah kosuya çıkacam", accurate="Yarın sabah koşuya çıkacağım.")
        self.assertEqual([c[0] for c in self.captured], ["Yarın sabah koşuya çıkacağım."])
        self.assertEqual(self.accurate_calls, [("ACCURATE", voice.HINT, 5)])

    def test_accurate_text_rechecked(self):
        for bad in ("", "x", "x" * 250, "teşekkür ederim.", "Friday ışığı kapat"):
            self.over(OWNER, accurate=bad)
        self.assertEqual(self.captured, [])

    def test_retranscribe_error_stores_nothing(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.over(OWNER, accurate=RuntimeError("model yok"))
        self.assertEqual(self.captured, [])

    def test_accurate_model_not_used_when_earlier_gate_fails(self):
        self.over(ANNE)
        self.over(STRANGER)
        self.over(OWNER, sec=1.0)
        self.over(OWNER, text="")
        with mock.patch.object(voice, "GUEST_PRESENT", lambda: True):
            self.over(OWNER)
        with mock.patch.object(voice, "OWNER_FACE_OK", lambda: False):
            self.over(OWNER)
        self.assertEqual(self.accurate_calls, [])
        self.assertEqual(self.captured, [])

    def test_transcribe_passes_beam(self):
        class Fake:
            def transcribe(self, a, **kw):
                self.kw = kw
                return [mock.Mock(text=" merhaba ")], None
        m = Fake()
        self.assertEqual(voice._transcribe(m, audio(OWNER), "p"), "merhaba")
        self.assertEqual(m.kw["beam_size"], 1)
        voice._transcribe(m, audio(OWNER), "p", beam=5)
        self.assertEqual(m.kw["beam_size"], 5)

    def test_wait_for_wake_captures_owner_sidespeech(self):
        wake_audio = audio(OWNER)
        wake_audio[1] = 7  # ikinci kayıt: "Friday" diyen; ilki yan konuşma
        records = [audio(OWNER), wake_audio]
        calls = []

        def fake(model, a, prompt, beam=1):  # tiny: model None; doğru model "ACC"; ses ikisini de ayırt eder
            calls.append((model, int(a[1]), beam))
            if model is None:
                return "Friday" if a[1] == 7 else "yarin sabah kosuya cikacam"
            return "Friday, saat kaç" if a[1] == 7 else "yarın sabah koşuya çıkacağım"
        with mock.patch.object(voice, "record", lambda *a, **k: records.pop(0) if records else None), \
                mock.patch.object(voice, "load_tiny", lambda: None), \
                mock.patch.object(voice, "_tiny", None), \
                mock.patch.object(voice, "_transcribe", fake), \
                mock.patch.object(voice, "_load_whisper", lambda: "ACC"), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(voice.wait_for_wake(), "saat kaç")
            voice._overhear_drain()
        self.assertEqual(len(self.captured), 1)
        self.assertIn("koşuya", self.captured[0][0])
        self.assertIn((None, 7, 1), calls)       # uyandırma taraması: tiny, beam 1
        self.assertIn(("ACC", 7, 5), calls)      # komut yeniden yazımı: doğru model, beam 5
        self.assertIn(("ACC", 0, 5), calls)      # yan konuşma da doğru modelle, beam 5
        self.assertNotIn(("ACC", 7, 1), calls)


# --- 2) overhear.py: depo ve dönüşüm --------------------------------------------------------------------------
class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_ovh_"))
        self.old = os.environ.get("FRIDAY_DB")
        os.environ["FRIDAY_DB"] = str(self.tmp / "t.db")
        overhear._db = None

    def tearDown(self):
        assert Path(os.environ["FRIDAY_DB"]).resolve() != (BASE / "memory.db").resolve()
        overhear._db and overhear._db.close()
        overhear._db = None
        if self.old is None:
            os.environ.pop("FRIDAY_DB", None)
        else:
            os.environ["FRIDAY_DB"] = self.old

    def test_store_recent_mark(self):
        overhear.store("ilk söz", ts=1700000000)
        overhear.store("ikinci söz")
        overhear.store("   ")  # boş/boşluk saklanmaz
        rows = overhear.recent_unprocessed(10)
        self.assertEqual([r["text"] for r in rows], ["ilk söz", "ikinci söz"])
        self.assertTrue(rows[0]["ts"])
        overhear.mark_processed([rows[0]["id"]])
        self.assertEqual([r["text"] for r in overhear.recent_unprocessed()], ["ikinci söz"])

    def test_rotation(self):
        for i in range(overhear.MAX_ROWS + 20):
            overhear.store(f"s{i}")
        n = overhear.db().execute("SELECT COUNT(*) FROM overheard").fetchone()[0]
        self.assertEqual(n, overhear.MAX_ROWS)
        self.assertEqual(overhear.recent_unprocessed(1)[0]["text"], "s20")  # ilk 20 atıldı

    def test_propose_dedup_case_and_punctuation(self):
        fid = overhear.propose_fact("Kullanıcı İstanbul'da yaşıyor.")
        self.assertIsInstance(fid, int)
        for dup in ("kullanıcı istanbul'da yaşıyor", "  KULLANICI   İSTANBUL'DA YAŞIYOR!!  ",
                    "\"Kullanıcı İstanbul'da yaşıyor\"…"):
            self.assertIsNone(overhear.propose_fact(dup), dup)
        self.assertEqual([f["text"] for f in overhear.pending_facts()], ["Kullanıcı İstanbul'da yaşıyor."])
        self.assertIsNone(overhear.propose_fact("  . "))  # boş
        self.assertEqual(overhear.norm("IŞIK İyi"), "ışık iyi")  # Türkçe-güvenli küçük harf

    def test_propose_dedup_against_known(self):
        self.assertIsNone(overhear.propose_fact("Çayı şekersiz içer.", known=["çayı şekersiz içer"]))
        self.assertEqual(overhear.pending_facts(), [])
        self.assertIsInstance(overhear.propose_fact("Kahveyi sever.", known=["çayı şekersiz içer"]), int)

    def test_rejected_not_asked_again(self):
        fid = overhear.propose_fact("Kedisi var.")
        self.assertIsNone(overhear.resolve_fact(fid, False))
        self.assertIsNone(overhear.propose_fact("kedisi var"))
        self.assertEqual(overhear.pending_facts(), [])
        fid2 = overhear.propose_fact("Köpeği var.")
        self.assertEqual(overhear.resolve_fact(fid2, True), "Köpeği var.")
        self.assertIsNone(overhear.propose_fact("köpeği var."))  # onaylanan da tekrar önerilmez

    def test_pending_cap_and_text_limit(self):
        for i in range(overhear.MAX_PENDING):
            self.assertIsNotNone(overhear.propose_fact(f"bilgi {i}"))
        self.assertIsNone(overhear.propose_fact("yeni bilgi"))  # 20 bekliyor: yenisi atılır
        self.assertEqual(len(overhear.pending_facts()), overhear.MAX_PENDING)
        first = overhear.pending_facts()[0]["id"]
        overhear.resolve_fact(first, False)
        self.assertIsNotNone(overhear.propose_fact("yeni bilgi"))  # yer açıldı

    def test_pending_full_and_is_duplicate(self):
        self.assertFalse(overhear.pending_full())
        for i in range(overhear.MAX_PENDING):
            overhear.propose_fact(f"bilgi {i}")
        self.assertTrue(overhear.pending_full())
        fid = overhear.pending_facts()[0]["id"]
        self.assertEqual(overhear.resolve_fact(fid, True), "bilgi 0")
        self.assertFalse(overhear.pending_full())
        self.assertTrue(overhear.is_duplicate("BİLGİ 3!"))
        self.assertFalse(overhear.is_duplicate("başka bir şey"))

    def test_approve_is_atomic_with_facts(self):
        fid = overhear.propose_fact("Kedisinin adı Pamuk.")
        self.assertEqual(overhear.approve_fact(fid), "Kedisinin adı Pamuk.")
        rows = overhear.db().execute("SELECT text, source FROM facts").fetchall()
        self.assertEqual(rows, [("Kedisinin adı Pamuk.", "@overhear")])
        self.assertIsNone(overhear.approve_fact(fid))  # ikinci kez: bekleyen değil, tekrar yazılmaz
        self.assertEqual(len(overhear.db().execute("SELECT * FROM facts").fetchall()), 1)
        # facts'te aynısı zaten varsa (sadeleştirilmiş) yazılmaz ama onaylanır
        fid2 = overhear.propose_fact("Köpeği var.")
        overhear.db().execute("INSERT INTO facts (ts, text, source) VALUES ('t', 'köpeği VAR', 'x')")
        overhear.db().commit()
        self.assertEqual(overhear.approve_fact(fid2), "Köpeği var.")
        self.assertEqual(len(overhear.db().execute("SELECT * FROM facts").fetchall()), 2)
        self.assertEqual(overhear.pending_facts(), [])

    def test_reject_never_touches_facts(self):
        fid = overhear.propose_fact("Kedisi var.")
        self.assertIsNone(overhear.resolve_fact(fid, False))
        self.assertIsNone(overhear.approve_fact(fid))  # reddedilen sonradan onaylanamaz
        has = overhear.db().execute("SELECT name FROM sqlite_master WHERE name='facts'").fetchone()
        self.assertTrue(not has or overhear.db().execute("SELECT COUNT(*) FROM facts").fetchone()[0] == 0)

    def test_long_text_truncated(self):
        overhear.propose_fact("a" * 900)
        self.assertEqual(len(overhear.pending_facts()[0]["text"]), overhear.MAX_FACT)

    def test_resolve_approve_reject_unknown_double(self):
        a, b = overhear.propose_fact("birinci bilgi"), overhear.propose_fact("ikinci bilgi")
        self.assertEqual(overhear.resolve_fact(a, True), "birinci bilgi")
        self.assertIsNone(overhear.resolve_fact(a, True))   # zaten karara bağlandı
        self.assertIsNone(overhear.resolve_fact(a, False))
        self.assertIsNone(overhear.resolve_fact(b, False))
        self.assertIsNone(overhear.resolve_fact(b, True))   # reddedilen sonradan onaylanamaz
        self.assertIsNone(overhear.resolve_fact(9999, True))
        status = dict(overhear.db().execute("SELECT id, status FROM overheard_facts"))
        self.assertEqual(status, {a: "approved", b: "rejected"})
        self.assertEqual(overhear.pending_facts(), [])

    def test_enabled_setting_roundtrip(self):
        self.assertTrue(overhear.get_enabled())           # kaydedilmemiş: varsayılan açık
        self.assertFalse(overhear.get_enabled(default=False))
        overhear.set_enabled(False)
        self.assertFalse(overhear.get_enabled())
        self.assertFalse(overhear.get_enabled(default=True))
        overhear.set_enabled(True)
        self.assertTrue(overhear.get_enabled(default=False))
        overhear._db.close()
        overhear._db = None  # yeniden başlatma: aynı dosyadan okunur
        overhear.set_enabled(False)
        overhear._db.close()
        overhear._db = None
        self.assertFalse(overhear.get_enabled())

    def test_store_dedup_over_1000_chars(self):
        long_txt = "bu çok uzun bir tekrar cümlesi " * 50  # >1000 chars
        overhear.store(long_txt, ts=1700000000)
        overhear.store(long_txt, ts=1700000010)
        self.assertEqual(len(overhear.recent_unprocessed(10)), 1)


# --- 3) + 4) idle.py: düşünme, bilgi çıkarma, sesli söyleme kapıları ------------------------------------------
class IdleOverhearTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="friday_idle_ovh_"))
        self.old_db = os.environ.get("FRIDAY_DB")
        os.environ["FRIDAY_DB"] = str(self.tmp / "t.db")
        idle._db = None
        overhear._db = None
        self.events, self.spoken = [], []
        self.patches = [mock.patch.object(idle, "emit", self.events.append),
                        mock.patch.object(idle, "last_input", time.time() - 3600),
                        mock.patch.object(idle, "busy", lambda: False),
                        mock.patch.object(idle, "say", self.spoken.append),
                        mock.patch.object(idle, "at_screen", lambda: True),
                        mock.patch.object(idle, "voice_ready", lambda: True),
                        mock.patch.object(idle, "longmem", None),
                        mock.patch.object(idle, "tools", {})]
        for p in self.patches:
            p.start()
        idle.PAUSE.clear()
        if hasattr(idle, "_stop"):
            idle._stop.clear()
        idle._last_overhear_speak[0] = -1e9

    def tearDown(self):
        for p in self.patches:
            p.stop()
        idle.PAUSE.clear()
        if hasattr(idle, "_stop"):
            idle._stop.clear()
        idle._db and idle._db.close()
        overhear._db and overhear._db.close()
        idle._db = overhear._db = None
        if self.old_db is None:
            os.environ.pop("FRIDAY_DB", None)
        else:
            os.environ["FRIDAY_DB"] = self.old_db

    def kinds(self, k):
        return [e for e in self.events if e.get("type") == k]

    def facts_rows(self):
        d = idle.db()
        if not d.execute("SELECT name FROM sqlite_master WHERE name='facts'").fetchone():
            return []
        return d.execute("SELECT text, source FROM facts").fetchall()

    def test_extracts_fact_and_rates(self):
        overhear.store("yarın sabah dokuzda dişçi randevum var")
        reply = "BİLGİ: Kullanıcının yarın dişçi randevusu var.\nÖNEM: 2\nNOT: Yarın 9'da dişçi randevun var."
        with mock.patch.object(idle, "brain", lambda m: reply):
            idle.job_overhear()
        self.assertEqual(self.facts_rows(), [])  # onaysız hafızaya girmez
        pending = overhear.pending_facts()
        self.assertEqual([p["text"] for p in pending], ["Kullanıcının yarın dişçi randevusu var."])
        ev = self.kinds("overheard_facts")[-1]  # arayüze bekleyenler yollandı
        self.assertEqual(ev["items"], [{"id": pending[0]["id"], "text": pending[0]["text"]}])
        self.assertTrue(any("dişçi" in b for b in idle.pending_brief()))   # önem>=2 -> sabah özeti
        self.assertEqual(overhear.recent_unprocessed(), [])                # işlendi işaretlendi
        self.assertTrue(self.kinds("inner"))                              # İç ses'e yazıldı
        self.assertEqual(self.spoken, [])                                 # önem 3 değil: sesli söylenmedi

    def test_known_fact_not_proposed_and_dedup(self):
        idle.db().execute("CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, ts TEXT, text TEXT, source TEXT)")
        idle.db().execute("INSERT INTO facts (ts, text, source) VALUES ('t', 'Çayı şekersiz içer.', 'x')")
        idle.db().commit()
        overhear.store("çay şekersiz")
        reply = "BİLGİ: çayı şekersiz içer\nBİLGİ: Bisiklete biner.\nBİLGİ: yok\nÖNEM: 0\nNOT: yok"
        with mock.patch.object(idle, "brain", lambda m: reply):
            idle.job_overhear()
        self.assertEqual([p["text"] for p in overhear.pending_facts()], ["Bisiklete biner."])

    def test_full_queue_logs_drop_but_not_for_duplicates(self):
        for i in range(overhear.MAX_PENDING):
            overhear.propose_fact(f"eski bilgi {i}")
        overhear.store("söz")
        reply = "BİLGİ: Eski bilgi 1.\nÖNEM: 0\nNOT: yok"  # tekrar: kuyruk dolu olsa da 'atıldı' denmez
        with mock.patch.object(idle, "brain", lambda m: reply):
            idle.job_overhear()
        self.assertFalse(any("kuyruğu dolu" in e["text"] for e in self.kinds("inner")))
        overhear.store("söz 2")
        reply = "BİLGİ: Yepyeni bir bilgi.\nBİLGİ: Bir tane daha.\nÖNEM: 0\nNOT: yok"
        with mock.patch.object(idle, "brain", lambda m: reply):
            idle.job_overhear()
        drops = [e["text"] for e in self.kinds("inner") if "kuyruğu dolu" in e["text"]]
        self.assertEqual(len(drops), 1)
        self.assertIn("2 bilgi atıldı", drops[0])
        self.assertEqual(len(overhear.pending_facts()), overhear.MAX_PENDING)

    def test_empty_brain_keeps_snippets_for_retry(self):
        overhear.store("bir söz")
        for empty in ("", "  \n "):
            with mock.patch.object(idle, "brain", lambda m, e=empty: e):
                idle.job_overhear()
            self.assertEqual([s["text"] for s in overhear.recent_unprocessed()], ["bir söz"])
        self.assertIn("tekrar denenecek", self.kinds("inner")[-1]["text"])
        with mock.patch.object(idle, "brain", lambda m: "ÖNEM: 0\nNOT: yok"):
            idle.job_overhear()
        self.assertEqual(overhear.recent_unprocessed(), [])  # sonraki turda işlendi

    def test_approved_fact_saved_with_provenance_and_dedup(self):
        overhear.store("kedimin adı Pamuk")
        with mock.patch.object(idle, "brain", lambda m: "BİLGİ: Kedisinin adı Pamuk.\nÖNEM: 0\nNOT: yok"):
            idle.job_overhear()
        self.assertEqual(self.facts_rows(), [])  # onaydan önce hafızada yok
        fid = overhear.pending_facts()[0]["id"]
        self.assertEqual(overhear.resolve_fact(fid, True), "Kedisinin adı Pamuk.")
        self.assertEqual(self.facts_rows(), [("Kedisinin adı Pamuk.", "@overhear")])
        overhear.store("kedi")  # aynı bilgi tekrar önerilmez (hafızada var ve onaylandı)
        with mock.patch.object(idle, "brain", lambda m: "BİLGİ: kedisinin adı pamuk\nÖNEM: 0\nNOT: yok"):
            idle.job_overhear()
        self.assertEqual(overhear.pending_facts(), [])
        self.assertEqual(len(self.facts_rows()), 1)

    def test_no_snippets_noop(self):
        def boom(m):
            raise AssertionError("snippet yokken beyin çağrılmamalı")
        with mock.patch.object(idle, "brain", boom):
            idle.job_overhear()
        self.assertTrue(self.kinds("inner"))

    def test_brain_gets_text_only_no_tools_no_action(self):
        seen = {}
        overhear.store("bir şeyler mırıldandım")

        def brain(messages):
            seen["messages"] = messages
            return "ÖNEM: 0\nNOT: yok"
        with mock.patch.object(idle, "brain", brain):
            idle.job_overhear()
        self.assertEqual([m["role"] for m in seen["messages"]], ["system", "user"])  # araç yok, sadece metin
        self.assertIn("bir şeyler mırıldandım", seen["messages"][1]["content"])
        self.assertEqual(self.spoken, [])                       # önem 0: konuşma yok
        self.assertEqual(idle.pending_brief(), [])              # brief yok
        self.assertEqual(overhear.recent_unprocessed(), [])    # yine de işlendi

    def test_speaks_at_importance_3_and_rate_limited(self):
        overhear.store("a")
        with mock.patch.object(idle, "brain", lambda m: "ÖNEM: 3\nNOT: Önemli bir not."):
            idle.job_overhear()
        self.assertEqual(len(self.spoken), 1)
        self.assertIn("Önemli bir not", self.spoken[0])
        overhear.store("b")
        with mock.patch.object(idle, "brain", lambda m: "ÖNEM: 3\nNOT: Başka not."):
            idle.job_overhear()
        self.assertEqual(len(self.spoken), 1)  # 10 dk geçmedi: ikincisi söylenmez

    def test_overhear_speak_gates(self):
        self.assertTrue(idle._overhear_speak("x"))
        self.assertEqual(len(self.spoken), 1)
        self.assertFalse(idle._overhear_speak("y"))  # hız sınırı
        idle._last_overhear_speak[0] = -1e9
        with mock.patch.object(idle, "at_screen", lambda: False):
            self.assertFalse(idle._overhear_speak("z"))   # sahip ekranda değil
        with mock.patch.object(idle, "busy", lambda: True):
            self.assertFalse(idle._overhear_speak("z"))   # tur sürüyor
        with mock.patch.object(idle, "voice_ready", lambda: False):
            self.assertFalse(idle._overhear_speak("z"))   # sesli mod kapalı/duraklatılmış
        idle.PAUSE.set()
        self.assertFalse(idle._overhear_speak("z"))
        idle.PAUSE.clear()
        self.assertEqual(len(self.spoken), 1)  # kapılar sadece ilk çağrıya izin verdi


if __name__ == "__main__":
    unittest.main()
