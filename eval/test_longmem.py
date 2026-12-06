"""longmem: oturum özetleme, recall, hata defteri, dürüstlük koruması. Geçici DB, sahte beyin."""
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import longmem  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.old = os.environ.get("FRIDAY_DB")
        os.environ["FRIDAY_DB"] = str(Path(self.tmp.name) / "m.db")
        self.assertNotIn("friday" + os.sep + "memory.db", longmem.db_path())

    def tearDown(self):
        if self.old is None:
            os.environ.pop("FRIDAY_DB", None)
        else:
            os.environ["FRIDAY_DB"] = self.old
        self.tmp.cleanup()

    def add_log(self, t, role, text, rating=None):
        db = longmem._db()
        db.execute("INSERT INTO log (ts, role, text, rating) VALUES (?,?,?,?)", (t.isoformat(), role, text, rating))
        db.commit()
        db.close()


class TestSummarize(Base):
    def test_sessions_split_and_pending(self):
        t0 = datetime(2026, 11, 1, 10, 0)
        for i in range(3):
            self.add_log(t0 + timedelta(minutes=i), "user", f"FRIDAY projesi hafıza modülü {i}")
            self.add_log(t0 + timedelta(minutes=i, seconds=5), "assistant", "Tamam Efendim")
        t1 = t0 + timedelta(hours=2)  # ikinci oturum hâlâ sürüyor
        self.add_log(t1, "user", "Spotify çal")
        self.add_log(t1, "user", "sesi aç")
        calls = []

        def fake(msgs):
            calls.append(msgs)
            return "Hafıza modülü konuşuldu. SQLite FTS5 seçildi.\nKonular: hafıza, sqlite"

        self.assertEqual(longmem.summarize_pending(fake, now=t1 + timedelta(minutes=1)), 1)
        self.assertEqual(len(calls), 1)
        db = longmem._db()
        row = db.execute("SELECT start_ts, end_ts, summary, topics FROM episodes").fetchone()
        self.assertTrue(row[0].startswith("2026-11-01T10:00"))
        self.assertEqual(row[3], "hafıza, sqlite")
        self.assertNotIn("Konular", row[2])
        db.close()
        # tekrar çağrı: özetlenmiş oturum yeniden işlenmez; süren oturum bitince işlenir
        self.assertEqual(longmem.summarize_pending(fake, now=t1 + timedelta(minutes=2)), 0)
        self.assertEqual(longmem.summarize_pending(fake, now=t1 + timedelta(minutes=30)), 1)

    def test_brain_failure_retries_later(self):
        t0 = datetime(2026, 11, 1, 10, 0)
        self.add_log(t0, "user", "a b")
        self.add_log(t0, "user", "c d")

        def boom(msgs):
            raise OSError("down")

        self.assertEqual(longmem.summarize_pending(boom, now=t0 + timedelta(hours=1)), 0)
        self.assertEqual(longmem.summarize_pending(lambda m: "Özet.", now=t0 + timedelta(hours=1)), 1)

    def test_migrates_old_episodes_schema(self):
        db = sqlite3.connect(longmem.db_path())
        db.execute("CREATE TABLE episodes (id INTEGER PRIMARY KEY, ts TEXT, summary TEXT)")
        db.execute("INSERT INTO episodes (ts, summary) VALUES ('2026-10-01T09:00', 'Eski özet: araba bakımı konuşuldu')")
        db.commit()
        db.close()
        self.assertIn("araba", longmem.recall("araba bakımı"))


class TestRecall(Base):
    def setUp(self):
        super().setUp()
        db = longmem._db()
        for start, s, t in [("2026-11-02T14:00", "Kullanıcıyla Orion projesinin veritabanı tasarımı konuşuldu.", "orion"),
                            ("2026-10-10T09:00", "Tatil planı: Antalya'ya gitme kararı verildi.", "tatil"),
                            ("2026-11-07T20:00", "Akşam müzik listesi hazırlandı.", "müzik")]:
            db.execute("INSERT INTO episodes (ts, start_ts, end_ts, summary, topics) VALUES (?,?,?,?,?)",
                       (start, start, start, s, t))
        db.commit()
        db.close()

    def test_keyword(self):
        out = longmem.search("o orion projesi neydi", datetime(2026, 11, 8))
        self.assertIn("Orion", out)
        self.assertIn("2026-11-02", out)
        self.assertNotIn("Antalya", out)

    def test_time_only(self):
        out = longmem.search("geçen hafta ne konuşmuştuk", datetime(2026, 11, 8, 12))
        self.assertIn("Orion", out)
        self.assertNotIn("Antalya", out)

    def test_nothing(self):
        self.assertIn("bulamadım", longmem.search("kuantum fiziği", datetime(2026, 11, 8)))

    def test_raw_log_fallback(self):
        self.add_log(datetime(2026, 11, 3, 8), "user", "zeplin modelini boyadım")
        self.assertIn("zeplin", longmem.search("zeplin", datetime(2026, 11, 8)))

    def test_like_fallback(self):
        orig = longmem.has_fts
        longmem.has_fts = lambda db: False
        try:
            self.assertIn("Antalya", longmem.search("tatil antalya", datetime(2026, 11, 8)))
        finally:
            longmem.has_fts = orig


class TestMistakes(Base):
    def test_tool_error_and_guard(self):
        turn = longmem.note_user("hava nasıl")
        longmem.note_tool(turn, "web_search", "Hata: HTTP Error 503")
        self.assertTrue(longmem.guard_reply(turn, "Hava 20 derece, güneşli Efendim."))
        self.assertEqual(longmem.guard_reply(turn, "Maalesef hava bilgisi alınamadı Efendim."), "")
        m = longmem.recent_mistakes(5)
        self.assertEqual(m[0]["kind"], "tool_error")
        self.assertEqual(m[0]["tool"], "web_search")

    def test_later_success_clears(self):
        turn = longmem.note_user("x")
        longmem.note_tool(turn, "read_url", "HTTP 404 Not Found")
        longmem.note_tool(turn, "read_url", "Sayfa metni...")
        self.assertEqual(longmem.guard_reply(turn, "İşte özet."), "")

    def test_no_error_detection_on_normal(self):
        self.assertFalse(longmem.is_tool_error("Tamam, açıldı"))
        self.assertTrue(longmem.is_tool_error("Spotify bağlantısı kurulamadı"))
        self.assertTrue(longmem.is_tool_error("Araç hatası: boom"))

    def test_correction_rating_claim_mark(self):
        self.add_log(datetime.now(), "assistant", "Toplantı saat 3'te")
        longmem.note_user("yanlış, uydurma")
        self.add_log(datetime.now(), "user", "dolar ne")
        self.add_log(datetime.now(), "assistant", "35 TL", rating=-1)
        longmem.note_claim(longmem.Turn("spotify aç"), "Açtım Efendim")
        kinds = [m["kind"] for m in longmem.recent_mistakes(10)]
        self.assertCountEqual(kinds, ["user_correction", "negative_rating", "claimed_without_tool"])
        self.assertEqual(len(longmem.recent_mistakes(10)), 3)  # puan iki kez aktarılmaz
        mid = longmem.recent_mistakes(10)[0]["id"]
        self.assertTrue(longmem.mark_mistake(mid, "reviewed"))
        self.assertEqual(len(longmem.recent_mistakes(10, status="new")), 2)

    def test_hooks_never_raise(self):
        os.environ["FRIDAY_DB"] = str(Path(self.tmp.name) / "yok" / "m.db")  # açılamayan DB
        turn = longmem.note_user("yanlış")
        longmem.note_tool(turn, "x", "Hata: y")
        longmem.note_claim(turn, "z")
        self.assertTrue(longmem.guard_reply(turn, "tamam"))


if __name__ == "__main__":
    unittest.main()
