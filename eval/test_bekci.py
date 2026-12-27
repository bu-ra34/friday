"""Bekçi (sunucu/bekci.py) testleri: site zorlanınca FRIDAY'i durdurma, düzelince açma kararı ve yanıt süresi ölçümü."""
import http.server
import importlib.util
import sys
import threading
import unittest
from pathlib import Path

KOK = Path(__file__).resolve().parent.parent
_s = importlib.util.spec_from_file_location("bekci", KOK / "sunucu" / "bekci.py")
B = importlib.util.module_from_spec(_s)
_s.loader.exec_module(B)

IYI = {"ms": 10, "bellek": 2000, "disk": 40, "baski": 0}
YAVAS, YOK = {**IYI, "ms": 900}, {**IYI, "ms": None}


class KararTest(unittest.TestCase):
    def setUp(self):
        self.t = 0
        self.k = B.Karar(100, 0)

    def ver(self, *olcumler, elle=False):
        """Beşer saniye arayla ölçüm verir; None olmayan kararları döner."""
        cikan = []
        for o in olcumler:
            self.t += B.ARALIK
            cikan.append(self.k.adim(o, self.t, elle))
        return [c for c in cikan if c]

    def ac(self):
        self.assertEqual(self.ver(*[IYI] * 13), ["baslat"])

    def test_acilista_once_site_oturur(self):
        self.assertEqual(self.ver(*[IYI] * 12), [])
        self.assertEqual(self.ver(IYI), ["baslat"])

    def test_tek_yavas_istek_durdurmaz(self):
        self.ac()
        self.assertEqual(self.ver(YAVAS, *[IYI] * 5, YAVAS, IYI, YAVAS, IYI, IYI, IYI), [])

    def test_surekli_yavaslik_durdurur(self):
        self.ac()
        self.assertEqual(self.ver(YAVAS, YAVAS), [])
        self.assertEqual(self.ver(YAVAS), ["dur"])
        self.assertIn("yavaşladı", self.k.neden)

    def test_iki_yanitsiz_istek_durdurur(self):
        self.ac()
        self.assertEqual(self.ver(YOK, IYI, YOK), [])
        self.assertEqual(self.ver(YOK), ["dur"])

    def test_bellek_disk_baski_hemen_durdurur(self):
        for sorun in ({"bellek": 300}, {"disk": 1}, {"baski": 30}):
            with self.subTest(sorun):
                self.setUp()
                self.ac()
                self.assertEqual(self.ver({**IYI, **sorun}), ["dur"])

    def test_yer_yoksa_acilmaz(self):
        self.assertEqual(self.ver(*[{**IYI, "bellek": 1000}] * 50), [])
        self.assertEqual(self.ver(IYI), ["baslat"])

    def test_her_durdurmada_bekleme_uzar(self):
        self.ac()
        for bekleme in (120, 240, 480):
            self.assertEqual(self.ver(YAVAS, YAVAS, YAVAS), ["dur"])
            self.assertEqual(self.ver(*[IYI] * (bekleme // 5)), [])
            self.assertEqual(self.ver(IYI), ["baslat"])
        self.assertEqual(self.ver(*[IYI] * 721, YAVAS, YAVAS, YAVAS), ["dur"])  # bir saat sorunsuz: ceza sıfırlanır
        self.assertEqual(self.k.bekleme, 120)

    def test_beklerken_tek_yavas_istek_saymaz(self):
        self.assertEqual(self.ver(*[IYI] * 6, YAVAS, *[IYI] * 6), ["baslat"])

    def test_yavasken_acilmaz(self):
        self.assertEqual(self.ver(*[YAVAS] * 100), [])

    def test_elle(self):
        self.ac()
        self.assertEqual(self.ver(IYI, elle=True), ["dur"])
        self.assertEqual(self.ver(*[IYI] * 500, elle=True), [])
        self.assertEqual(self.ver(*[IYI] * 3), ["baslat"])


class OlcumTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                kod = {"/yok": 503, "/git": 302}.get(self.path, 200)
                self.send_response(kod)
                self.send_header("Location", "http://127.0.0.1:1/")
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *_):
                pass
        cls.s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.s.serve_forever, daemon=True).start()
        cls.adres = f"http://127.0.0.1:{cls.s.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.s.shutdown()
        cls.s.server_close()

    def test_sure(self):
        self.assertGreater(B.sure(self.adres + "/"), 0)
        self.assertGreater(B.sure(self.adres + "/git"), 0)  # yönlendirme izlenmez
        self.assertIsNone(B.sure(self.adres + "/yok"))
        self.assertIsNone(B.sure("http://127.0.0.1:1/"))

    def test_yalniz_bu_sunucuya_baglanir(self):
        self.assertGreater(B.sure(f"http://ornek.invalid:{self.s.server_port}/"), 0)
        self.assertTrue(B.yerel_mi("http://127.0.0.1:8000/healthz"))
        self.assertFalse(B.yerel_mi("https://ornek.com/healthz"))

    def test_esik_ve_kiyas(self):
        self.assertEqual(B.esik([5] * 40), 55)
        self.assertEqual(B.esik([5] * 39 + [900]), 55)  # tek uç değer sınırı bozmaz
        self.assertEqual(B.esik([100] * 40), 300)
        o = B.olc({"saglik": self.adres + "/"}, adet=3, ara=0)
        self.assertEqual(o["saglik"]["hata"], 0)
        bir = {"sayfa": {"ortanca": 100, "p95": 120, "hata": 0}}
        self.assertTrue(B.kiyasla(bir, {"sayfa": {"ortanca": 110, "p95": 300, "hata": 0}})[0])
        self.assertFalse(B.kiyasla(bir, {"sayfa": {"ortanca": 140, "p95": 150, "hata": 0}})[0])
        self.assertFalse(B.kiyasla(bir, {"sayfa": {"ortanca": 100, "p95": 120, "hata": 1}})[0])

    @unittest.skipIf(sys.platform != "linux", "yalnız Linux")
    def test_sunucu_degerleri(self):
        self.assertGreater(B.bos_bellek(), 0)
        self.assertEqual(B.baski("/yok"), 0.0)


if __name__ == "__main__":
    unittest.main()
