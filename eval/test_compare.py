"""eval/compare.py: beyin adaylarının eval özetlerini sıralama (dosya ve model gerekmez)."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compare  # noqa: E402


def summary(model, passed, total_s, tarih="2026-11-12 10:00", runs=96, ncmoe=None, tool=0.8, kirli=False):
    return {"tarih": tarih, "model_path": f"C:\\friday\\models\\{model}", "n_ctx": 16384, "vaka_sayisi": 32, "repeat": 3,
            "kirli": kirli, "ayar": {"FRIDAY_NCMOE": ncmoe} if ncmoe else {},
            "toplam": {"gecen": passed, "kosu": runs}, "metrikler": {"arac_dogrulugu": tool, "efendim_orani": 0.5,
                                                                    "turkce_orani": 1.0},
            "gecikme": {"toplam_p50": total_s, "ilk_cumle_p50": 1.2, "uretim_tok_s_medyan": 21.0},
            "ihlaller": {"döngü": 1, "çökme": 0}}


class TestCompare(unittest.TestCase):
    def rows(self, *items):
        return [compare.row(s, f"{i}.summary.json") for i, s in enumerate(items)]

    def test_quality_first_then_speed(self):
        big, small, fast = summary("buyuk.gguf", 80, 8.0), summary("kucuk.gguf", 60, 2.0), summary("hizli.gguf", 79, 3.0)
        ranked = [r["ad"].split(" ")[0] for r in compare.rank(self.rows(small, big, fast))]
        # hızlı aday 1 vaka geride: gürültü içinde, hızlı olduğu için öne geçer; küçük aday açıkça geride
        self.assertEqual(ranked, ["hizli.gguf", "buyuk.gguf", "kucuk.gguf"])
        clear = [r["ad"].split(" ")[0] for r in compare.rank(self.rows(summary("a.gguf", 80, 8.0), summary("b.gguf", 70, 1.0)))]
        self.assertEqual(clear, ["a.gguf", "b.gguf"])  # fark gürültüden büyük: hız kaliteyi geçemez

    def test_settings_distinguish_candidates_and_latest_wins(self):
        rows = self.rows(summary("m.gguf", 70, 8.0, ncmoe="26"), summary("m.gguf", 72, 6.0, ncmoe="20"),
                         summary("m.gguf", 50, 9.0, tarih="2026-11-01 10:00", ncmoe="26"))
        self.assertEqual({r["ad"] for r in rows}, {"m.gguf (ctx=16384, ncmoe=26)", "m.gguf (ctx=16384, ncmoe=20)"})
        kept = compare.latest(rows)
        self.assertEqual(sorted(r["gecen"] for r in kept), [70, 72])  # eski koşu (50) elendi

    def test_cli_table_and_warnings(self):
        tmp = Path(tempfile.mkdtemp())
        files = []
        for i, s in enumerate((summary("a.gguf", 80, 8.0, kirli=True), dict(summary("b.gguf", 20, 2.0, runs=32), repeat=1))):
            files.append(str(tmp / f"{i}.summary.json"))
            Path(files[-1]).write_text(json.dumps(s), encoding="utf-8")
        files.append(str(tmp / "bozuk.summary.json"))
        Path(files[-1]).write_text("{", encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            compare.main(files)
        text = out.getvalue()
        self.assertIn("80/96 (%83)", text)
        self.assertIn("kirli koşu", text)
        self.assertIn("doğrudan karşılaştırılamaz", text)  # farklı tekrar sayısı
        self.assertIn("Öneri: a.gguf", text)
        self.assertIn("okunamadı", err.getvalue())


if __name__ == "__main__":
    unittest.main()
