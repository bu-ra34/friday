import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import goals  # noqa: E402


class TestGoals(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("FRIDAY_DB")
        os.environ["FRIDAY_DB"] = str(Path(self.tmp.name) / "m.db")
        db = sqlite3.connect(os.environ["FRIDAY_DB"])
        db.execute("CREATE TABLE facts (id INTEGER PRIMARY KEY, ts TEXT, text TEXT, source TEXT)")
        db.execute("INSERT INTO facts (text) VALUES ('Kullanıcı Haziran 2027 YKS sınavına hazırlanıyor')")
        db.commit()
        db.close()

    def tearDown(self):
        if self.old is None:
            os.environ.pop("FRIDAY_DB", None)
        else:
            os.environ["FRIDAY_DB"] = self.old
        self.tmp.cleanup()

    def _log_at(self, gid, d):
        db = sqlite3.connect(os.environ["FRIDAY_DB"])
        db.execute("INSERT INTO progress VALUES (?,?,1,'')", (gid, datetime.combine(d, datetime.min.time()).isoformat()))
        db.commit()
        db.close()

    def test_add_log_status(self):
        self.assertIn("#1", goals.goal_add("YKS", "2027-06", "saat"))
        self.assertIn("+2", goals.goal_log("yks", 2, "matematik"))
        self.assertIn("Hata", goals.goal_log("piyano"))
        st = goals.goal_status()
        self.assertIn("toplam 2 saat", st)
        self.assertIn("seri 1 gün", st)
        self.assertIn("bugün", goals.goal_status("YKS"))

    def test_streak_and_coach(self):
        self.assertIsNone(goals.coach_line())
        goals.goal_add("YKS")
        self.assertIn("henüz başlamadın", goals.coach_line())
        today = date.today()
        for k in (3, 4, 5):
            self._log_at(1, today - timedelta(days=k))
        self.assertIn("3 gündür YKS", goals.coach_line())
        db = sqlite3.connect(os.environ["FRIDAY_DB"])
        self.assertEqual(goals.stats(db, 1, today - timedelta(days=2))["streak"], 3)
        db.close()
        self._log_at(1, today)
        self.assertIn("seri", goals.coach_line())

    def test_suggest_does_not_add_and_not_repeated(self):
        brain = lambda m: "- YKS | Haziran 2027\nYOK"  # noqa: E731
        out = goals.suggest(brain)
        self.assertEqual(len(out), 1)
        self.assertIn("Hedef olarak ekleyeyim mi?", out[0])
        self.assertIn("Aktif hedef yok", goals.goal_status())
        self.assertEqual(goals.suggest(brain), [])
        self.assertEqual(goals.suggest(lambda m: "YOK"), [])

    def test_turkish_casefold_and_nan_and_active_id_guard(self):
        goals.goal_add("İngilizce Konuşma", "2027-01", "saat")
        self.assertIn("+1", goals.goal_log("ingilizce", 1))
        self.assertIn("+2", goals.goal_log("İNGİLİZCE", 2))
        self.assertIn("Hata", goals.goal_log("İngilizce Konuşma", float("nan")))
        self.assertIn("Hata", goals.goal_log("İngilizce Konuşma", float("inf")))
        # Pasif hedef sayısal ID ile loglanamaz
        db = sqlite3.connect(os.environ["FRIDAY_DB"])
        db.execute("UPDATE goals SET status='done' WHERE id=1")
        db.commit()
        db.close()
        self.assertIn("Hata", goals.goal_log("1", 1))
        # suggest Türkçe büyük/küçük harf tekilleştirmesi
        goals.goal_add("Çince Öğren")
        self.assertEqual(goals.suggest(lambda m: "- çince öğren | 2027\nYOK"), [])


if __name__ == "__main__":
    unittest.main()
