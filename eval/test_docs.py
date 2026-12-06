import importlib.util
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import docs  # noqa: E402

HAS_DOCX = importlib.util.find_spec("docx") is not None


class TestDocs(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp()).resolve()
        (self.home / "Documents").mkdir()
        self.p = mock.patch.object(docs, "HOME", self.home)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        shutil.rmtree(self.home, ignore_errors=True)

    def test_txt_and_query(self):
        f = self.home / "Documents" / "uzun.txt"
        f.write_text(("dolgu metni " * 400) + " ZEBRA anahtar " + ("dolgu " * 400), encoding="utf-8")
        self.assertIn("ilk 6000", docs.read_doc(str(f)))
        out = docs.read_doc(str(f), query="zebra")
        self.assertIn("ZEBRA", out)
        self.assertLessEqual(len(out), docs.CAP)

    def test_csv_stats(self):
        f = self.home / "Documents" / "t.csv"
        f.write_text("ad;tutar\na;10\nb;30\n", encoding="utf-8")
        out = docs.read_doc(str(f))
        self.assertIn("toplam 40", out)
        self.assertIn("ort 20", out)

    def test_write_backup_and_csv_roundtrip(self):
        f = self.home / "Documents" / "n.csv"
        self.assertIn("Yazıldı", docs.write_doc(str(f), "x,y\n1,2"))
        out = docs.write_doc(str(f), "x,y\n3,4")
        self.assertIn("yedek", out)
        self.assertEqual(len(list(f.parent.glob("n.yedek-*.csv"))), 1)
        self.assertIn("3 | 4", docs.read_doc(str(f)))

    @unittest.skipUnless(HAS_DOCX, "python-docx yok")
    def test_docx_roundtrip(self):
        f = self.home / "Documents" / "r.docx"
        docs.write_doc(str(f), "# Başlık\nmerhaba dünya")
        self.assertIn("merhaba dünya", docs.read_doc(str(f)))
        with mock.patch.dict(sys.modules, {"docx": None}):  # zip XML yedeği
            self.assertIn("merhaba dünya", docs.read_doc(str(f)))

    def test_xlsx_zip_fallback(self):
        f = self.home / "Documents" / "s.xlsx"
        import zipfile
        with zipfile.ZipFile(f, "w") as z:
            z.writestr("xl/workbook.xml", '<workbook><sheets><sheet name="Satış" sheetId="1"/></sheets></workbook>')
            z.writestr("xl/sharedStrings.xml", "<sst><si><t>ürün</t></si><si><t>adet</t></si></sst>")
            z.writestr("xl/worksheets/sheet1.xml", '<sheetData><row><c t="s"><v>0</v></c><c t="s"><v>1</v></c>'
                       '</row><row><c t="inlineStr"><is><t>kalem</t></is></c><c><v>5</v></c></row></sheetData>')
        with mock.patch.dict(sys.modules, {"openpyxl": None}):
            out = docs.read_doc(str(f))
        self.assertIn("Satış", out)
        self.assertIn("kalem | 5", out)
        self.assertIn("adet: toplam 5", out)

    def test_pdf(self):
        try:
            from pypdf import PdfWriter
        except ImportError:
            self.skipTest("pypdf yok")
        f = self.home / "Documents" / "b.pdf"
        w = PdfWriter()
        w.add_blank_page(100, 100)
        with open(f, "wb") as fh:
            w.write(fh)
        self.assertIn("1 sayfa", docs.read_doc(str(f)))

    def test_refusals(self):
        sec = self.home / "Documents" / "token.json"
        sec.write_text("{}")
        self.assertIn("gizli", docs.read_doc(str(sec)))
        env = self.home / "Documents" / ".env"
        env.write_text("K=1")
        self.assertIn("gizli", docs.read_doc(str(env)))
        outside = Path(tempfile.gettempdir()).resolve() / "friday_docs_dışarı.txt"
        self.assertIn("yazamam", docs.write_doc(str(outside), "x"))
        self.assertIn("yazamam", docs.write_doc(str(self.home / "Documents" / ".." / ".." / "x.txt"), "x"))
        self.assertIn("yazamam", docs.write_doc(str(self.home / "AppData" / "x.txt"), "x"))
        with mock.patch.object(docs, "CODE_DIR", self.home / "friday"):
            self.assertIn("yazamam", docs.write_doc(str(self.home / "friday" / "x.txt"), "x"))
        self.assertIn("Sadece", docs.write_doc(str(self.home / "Documents" / "a.py"), "x"))
        self.assertIn("Sadece kullanıcı", docs.read_doc(str(outside.parent / "nope.txt")))

    def test_find(self):
        d = self.home / "Documents"
        (d / "rapor_ekim.txt").write_text("a")
        (d / "notlar.md").write_text("içinde gizemli kelime")
        (d / "rapor_token.txt").write_text("a")
        out = docs.find_docs("rapor")
        self.assertIn("rapor_ekim.txt", out)
        self.assertNotIn("rapor_token", out)
        self.assertIn("notlar.md", docs.find_docs("gizemli"))
        self.assertIn("bulunamadı", docs.find_docs("rapor", ext="pdf"))


if __name__ == "__main__":
    unittest.main()
