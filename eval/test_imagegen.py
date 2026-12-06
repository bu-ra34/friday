"""imagegen: işçi sahte (model/GPU yok), PIL düzenlemeleri gerçek (geçici klasörde)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import imagegen  # noqa: E402
from PIL import Image  # noqa: E402


class ImagegenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        home = Path(self.tmp.name)
        self.out = home / "Pictures" / "FRIDAY"
        self.patches = [mock.patch.object(imagegen, "HOME", home), mock.patch.object(imagegen, "OUT_DIR", self.out),
                        mock.patch.object(imagegen, "VENV_PY", Path(sys.executable)),
                        mock.patch.object(imagegen, "SHOW", None)]
        for p in self.patches:
            p.start()
        self.src = home / "test.png"
        Image.new("RGB", (400, 300), (100, 150, 200)).save(self.src)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def _fake_run(self, code=0):
        def run(cmd, **kw):
            job = json.loads(cmd[2])
            self.job = job
            if code == 0:
                Image.new("RGB", (job["width"], job["height"])).save(job["out"])
            return subprocess.CompletedProcess(cmd, code, "", "model not installed" if code else "")
        return run

    def test_make_image_saves_and_shows(self):
        shown = []
        with mock.patch.object(imagegen.subprocess, "run", self._fake_run()), \
                mock.patch.object(imagegen, "SHOW", lambda im, t: shown.append(im.size)):
            r = imagegen.make_image("a red fox in snow", size="512x512")
        self.assertIn("Görsel kaydedildi", r)
        path = Path(r.split(": ", 1)[1])
        self.assertTrue(path.exists())
        self.assertEqual(path.parent, self.out)
        self.assertRegex(path.name, r"^gorsel_\d{8}_\d{6}\.png$")
        self.assertEqual(shown, [(512, 512)])
        self.assertEqual((self.job["mode"], self.job["steps"]), ("txt2img", 4))

    def test_size_clamped(self):
        with mock.patch.object(imagegen.subprocess, "run", self._fake_run()):
            imagegen.make_image("cat", size="5000x100", steps="200")
        self.assertEqual((self.job["width"], self.job["height"], self.job["steps"]), (1024, 256, 50))

    def test_not_installed_message(self):
        with mock.patch.object(imagegen.subprocess, "run", self._fake_run(3)):
            r = imagegen.make_image("cat")
        self.assertIn("kurulu değil", r)
        self.assertIn("setup_imagegen.ps1", r)
        with mock.patch.object(imagegen, "VENV_PY", Path("C:/yok/python.exe")):
            self.assertIn("kurulu değil", imagegen.make_image("cat"))

    def test_timeout(self):
        def boom(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, 1)
        with mock.patch.object(imagegen.subprocess, "run", boom):
            self.assertIn("bitmedi", imagegen.make_image("cat"))

    def test_safety_refusals(self):
        with mock.patch.object(imagegen.subprocess, "run", side_effect=AssertionError("worker called")):
            self.assertIn("Reşit", imagegen.make_image("nude young girl"))
            self.assertIn("Gerçek kişi", imagegen.make_image("photorealistic Donald Trump naked"))
            self.assertIn("Gerçek kişi", imagegen.make_image("Elon Musk humiliated, photo"))
            self.assertIn("Reşit", imagegen.edit_image(str(self.src), "make the child nude"))
        self.assertEqual(imagegen._unsafe("a child playing in a park, photo"), "")
        self.assertEqual(imagegen._unsafe("portrait of an astronaut, realistic"), "")

    def test_pil_edits(self):
        cases = [("kırp 10,20,100,50", (100, 50)), ("boyut 200x100", (200, 100)), ("resize 50%", (200, 150)),
                 ("parlaklık 1.5", (400, 300)), ("bulanık 3", (400, 300)), ("siyah beyaz", (400, 300)),
                 ("döndür 90", (300, 400)), ("yazı: Merhaba", (400, 300))]
        with mock.patch.object(imagegen.subprocess, "run", side_effect=AssertionError("worker called")):
            for instr, size in cases:
                r = imagegen.edit_image(str(self.src), instr)
                self.assertIn("Düzenlendi", r, instr)
                p = Path(r.split(": ", 1)[1])
                self.assertEqual(p.parent, self.out)
                with Image.open(p) as im:
                    self.assertEqual(im.size, size, instr)
        with Image.open(self.src) as im:  # kaynak değişmedi
            self.assertEqual(im.getpixel((5, 5)), (100, 150, 200))

    def test_brightness_changes_pixels(self):
        r = imagegen.edit_image(str(self.src), "brightness 0.5")
        with Image.open(r.split(": ", 1)[1]) as im:
            self.assertEqual(im.getpixel((5, 5)), (50, 75, 100))

    def test_edit_falls_back_to_img2img(self):
        with mock.patch.object(imagegen.subprocess, "run", self._fake_run()):
            r = imagegen.edit_image(str(self.src), "make it look like a watercolor painting")
        self.assertIn("Varyasyon", r)
        self.assertEqual(self.job["mode"], "img2img")
        self.assertEqual(self.job["src"], str(self.src.resolve()))

    def test_edit_path_rules(self):
        self.assertIn("kullanıcı klasör", imagegen.edit_image(os.path.abspath(os.sep + "Windows/win.ini"), "blur"))
        self.assertIn("bulunamadı", imagegen.edit_image("yok.png", "blur"))
        self.assertIn("x,y", imagegen.edit_image(str(self.src), "kırp"))

    def test_registered_specs(self):
        self.assertEqual(set(imagegen.TOOLS), {s["function"]["name"] for s in imagegen.TOOL_SPECS})
        self.assertEqual(imagegen.SECTION, "image")

    def test_palette_image_edits_and_invalid_crop(self):
        pal = Path(self.tmp.name) / "pal.png"
        Image.new("RGB", (64, 64), (20, 80, 140)).convert("P").save(pal)
        for instr in ("parlaklık 1.3", "bulanık 2", "siyah beyaz"):
            r = imagegen.edit_image(str(pal), instr)
            self.assertIn("Düzenlendi", r, instr)
        bad_crop = imagegen.edit_image(str(pal), "kırp 10,10,0,0")
        self.assertIn("Geçersiz kırpma alanı", bad_crop)


if __name__ == "__main__":
    unittest.main()
