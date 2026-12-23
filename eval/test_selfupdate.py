"""Tek tuş güncelleme (selfupdate.py): doğrulama, kendi değişikliklerin korunması, yarıda kalınca geri dönüş,
geri alma ve yalnız bilgisayardaki pencereden başlatılabilmesi. Ağ yok: GitHub sahtelenir."""
import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import selfupdate as su  # noqa: E402
import updater  # noqa: E402

OLD = {  # GitHub'daki v1.0
    "friday.py": b"print('1.0')\n",
    "voice.py": b"v = 1\n",
    "turn.py": b"t = 1\n",
    "eski_modul.py": b"x = 1\n",
    "version.py": b'VERSION = "1.0"\n',
    "requirements.txt": b"requests\n",
}
NEW = {  # GitHub'daki v1.1
    "friday.py": b"print('1.1')\n",
    "voice.py": b"v = 2\n",
    "turn.py": b"t = 2\n",
    "quick.py": b"q = 1\n",
    "docs/yeni.md": b"# yeni\n",
    "version.py": b'VERSION = "1.1"\n',
    "requirements.txt": b"requests\npsutil\n",
}


def tree(files):
    return {k: su.blob_sha(v) for k, v in files.items()}


def zipball(files, prefix="bu-ra34-friday-abc123/"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(prefix, "")
        for k, v in files.items():
            z.writestr(prefix + k, v)
    return buf.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="friday_upd_"))
        for k, v in OLD.items():
            (self.home / k).parent.mkdir(parents=True, exist_ok=True)
            (self.home / k).write_bytes(v)
        # kullanıcının kendi dosyaları ve verisi: depoda yok, asla dokunulmamalı
        (self.home / "memory.db").write_bytes(b"BELLEK")
        (self.home / ".env").write_text("GIZLI=1")
        (self.home / "benim_notum.txt").write_text("kendi dosyam")
        self.zip = zipball(NEW)
        trees = {"v1.1": tree(NEW), "v1.0": tree(OLD)}
        self.trees = trees
        for p in (mock.patch.object(su, "fetch_tree", lambda tag: self.trees.get(tag)),
                  mock.patch.object(su, "fetch_zip", lambda tag: self.zip),
                  mock.patch.object(su, "VERSION", "1.0"),
                  mock.patch.object(updater, "VERSION", "1.0"),
                  mock.patch.dict(updater._cache, {"latest": "1.1", "checked": 1.0})):
            p.start()
            self.addCleanup(p.stop)

    def read(self, rel):
        return (self.home / rel).read_bytes()

    def snapshot(self):
        return {str(p.relative_to(self.home)): p.read_bytes() for p in self.home.rglob("*")
                if p.is_file() and "backups" not in p.parts}


class TestApply(Base):
    def test_plan_counts_and_user_change_detected(self):
        (self.home / "voice.py").write_bytes(b"v = 1  # benim ayarim\n")
        p = su.plan(self.home)
        self.assertEqual((p["current"], p["latest"]), ("1.0", "1.1"))
        self.assertEqual(p["keep"], 1)
        self.assertEqual(p["keep_files"], ["voice.py"])
        self.assertEqual(p["add"], 2)
        self.assertEqual(p["remove"], 1)
        self.assertEqual(self.read("voice.py"), b"v = 1  # benim ayarim\n")  # önizleme hiçbir şey yazmaz

    def test_apply_updates_keeps_user_changes_and_data(self):
        (self.home / "voice.py").write_bytes(b"v = 1  # benim ayarim\n")
        r = su.apply("1.1", home=self.home)
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.read("friday.py"), NEW["friday.py"])
        self.assertEqual(self.read("quick.py"), NEW["quick.py"])
        self.assertEqual(self.read("docs/yeni.md"), NEW["docs/yeni.md"])
        self.assertEqual(self.read("voice.py"), b"v = 1  # benim ayarim\n")  # senin değişikliğin
        self.assertEqual(r["kept"], ["voice.py"])
        self.assertFalse((self.home / "eski_modul.py").exists())  # yeni sürümde yok, sen değiştirmemiştin
        self.assertEqual(self.read("memory.db"), b"BELLEK")
        self.assertEqual((self.home / ".env").read_text(), "GIZLI=1")
        self.assertEqual((self.home / "benim_notum.txt").read_text(), "kendi dosyam")
        backup = Path(r["backup"])
        self.assertEqual((backup / "eski" / "friday.py").read_bytes(), OLD["friday.py"])
        self.assertEqual((backup / "yeni" / "voice.py").read_bytes(), NEW["voice.py"])  # istersen elle alırsın
        self.assertEqual(r["pip"], "python -m pip install -r requirements.txt")

    def test_crlf_only_difference_counts_as_unchanged(self):
        (self.home / "turn.py").write_bytes(b"t = 1\r\n")  # Windows git autocrlf
        su.apply("1.1", home=self.home)
        self.assertEqual(self.read("turn.py"), NEW["turn.py"])

    def test_unknown_installed_version_keeps_every_different_file(self):
        self.trees.pop("v1.0")
        r = su.apply("1.1", home=self.home)
        self.assertTrue(r["ok"])
        self.assertEqual(self.read("friday.py"), OLD["friday.py"])  # kim değiştirdi bilinmiyor: dokunma
        self.assertIn("friday.py", r["kept"])
        self.assertEqual(self.read("quick.py"), NEW["quick.py"])  # eksik dosyalar eklenir
        self.assertTrue((self.home / "eski_modul.py").exists())

    def test_already_current_or_version_changed(self):
        with mock.patch.dict(updater._cache, {"latest": "1.0"}):
            self.assertIn("güncel", su.safe(su.apply, "1.0", home=self.home)["error"])
        r = su.safe(su.apply, "1.2", home=self.home)
        self.assertFalse(r["ok"])
        self.assertIn("değişti", r["error"])
        self.assertEqual(self.read("friday.py"), OLD["friday.py"])


class TestVerification(Base):
    def test_tampered_file_aborts_without_changes(self):
        bad = dict(NEW, **{"turn.py": b"import os; os.system('kotu')\n"})
        self.zip = zipball(bad)
        before = self.snapshot()
        r = su.safe(su.apply, "1.1", home=self.home)
        self.assertFalse(r["ok"])
        self.assertIn("birebir aynı değil", r["error"])
        self.assertEqual(self.snapshot(), before)

    def test_extra_or_missing_file_aborts(self):
        self.zip = zipball(dict(NEW, **{"arka_kapi.py": b"x"}))
        self.assertFalse(su.safe(su.apply, "1.1", home=self.home)["ok"])
        missing = dict(NEW)
        missing.pop("quick.py")
        self.zip = zipball(missing)
        self.assertFalse(su.safe(su.apply, "1.1", home=self.home)["ok"])
        self.assertEqual(self.read("friday.py"), OLD["friday.py"])

    def test_path_traversal_and_bad_zip_rejected(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("depo-abc/../../disari.py", b"x")
        with self.assertRaises(su.UpdateError):
            su.verified_files(buf.getvalue(), {"../../disari.py": su.blob_sha(b"x")})
        with self.assertRaises(su.UpdateError):
            su.verified_files(b"zip degil", {})
        self.assertFalse((self.home.parent / "disari.py").exists())

    def test_protected_paths_never_written_even_if_in_tree(self):
        evil = dict(NEW, **{"memory.db": b"SILINDI", ".git/config": b"[x]", "models/m.gguf": b"0"})
        self.trees["v1.1"] = tree(evil)
        self.zip = zipball(evil)
        su.apply("1.1", home=self.home)
        self.assertEqual(self.read("memory.db"), b"BELLEK")
        self.assertFalse((self.home / ".git" / "config").exists())
        self.assertFalse((self.home / "models").exists())


class TestRollback(Base):
    def test_failure_midway_restores_old_version(self):
        real = su._write_atomic
        calls = []

        def flaky(path, data):
            calls.append(path)
            if len(calls) == 3:
                raise PermissionError("dosya açık")
            real(path, data)
        before = self.snapshot()
        with mock.patch.object(su, "_write_atomic", flaky):
            r = su.safe(su.apply, "1.1", home=self.home)
        self.assertFalse(r["ok"])
        self.assertIn("eski hâline", r["error"])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(su.last_backup(self.home), (None, None))  # yarım güncelleme geri alınacak diye görünmez

    def test_unwritable_backup_aborts_before_touching_files(self):
        before = self.snapshot()
        with mock.patch.object(su, "_write_manifest", side_effect=PermissionError("salt okunur")):
            r = su.safe(su.apply, "1.1", home=self.home)
        self.assertFalse(r["ok"])
        self.assertEqual(self.snapshot(), before)

    def test_undo_restores_and_spares_later_edits(self):
        before = self.snapshot()
        su.apply("1.1", home=self.home)
        (self.home / "turn.py").write_bytes(b"t = 2  # guncellemeden sonra elle\n")
        r = su.undo(self.home)
        self.assertTrue(r["ok"])
        self.assertEqual(r["to"], "1.0")
        self.assertEqual(r["skipped"], ["turn.py"])
        after = self.snapshot()
        self.assertEqual(after["turn.py"], b"t = 2  # guncellemeden sonra elle\n")
        after.pop("turn.py")
        before.pop("turn.py")
        self.assertEqual(after, before)
        self.assertIn("bulunamadı", su.safe(su.undo, self.home)["error"])  # bir kez geri alınır
        self.assertFalse((self.home / "docs").exists())  # güncellemenin açtığı boş klasör de kalkar

    def test_undo_works_offline(self):
        su.apply("1.1", home=self.home)
        with mock.patch.object(su, "fetch_tree", side_effect=OSError("ağ yok")):
            self.assertTrue(su.undo(self.home)["ok"])
        self.assertEqual(self.read("friday.py"), OLD["friday.py"])


class TestOwnerOnly(unittest.TestCase):
    def setUp(self):
        import ui
        self.ui = ui
        self.sent = []
        p = mock.patch.object(ui, "_port", 8765)
        p.start()
        self.addCleanup(p.stop)

    def handler(self, client="127.0.0.1", host=None, remote=False):
        h = self.ui._Handler.__new__(self.ui._Handler)
        h.client_address = (client, 5555)
        h.headers = {"Host": host or f"127.0.0.1:{self.ui._port}"}
        h._json = lambda code, obj: self.sent.append((code, obj))
        self.ui._req.remote = remote
        self.addCleanup(lambda: setattr(self.ui._req, "remote", False))
        return h

    def test_phone_or_remote_cannot_update(self):
        with mock.patch.object(su, "apply") as ap:
            self.handler(remote=True)._self_update("/api/update/apply", b'{"confirm":true,"version":"1.1"}')
            self.handler(client="100.64.0.7", host="pc.tailnet.ts.net")._self_update(
                "/api/update/apply", b'{"confirm":true,"version":"1.1"}')
        self.assertEqual([c for c, _ in self.sent], [403, 403])
        ap.assert_not_called()

    def test_apply_needs_confirm_and_version(self):
        with mock.patch.object(su, "apply", return_value={"ok": True}) as ap:
            h = self.handler()
            h._self_update("/api/update/apply", b"{}")
            h._self_update("/api/update/apply", b'{"confirm":true}')
            h._self_update("/api/update/apply", b'{"confirm":true,"version":"1.1"}')
        self.assertEqual([c for c, _ in self.sent], [400, 400, 200])
        ap.assert_called_once()

    def test_not_a_model_tool(self):
        import friday as f
        self.assertFalse([n for n in f.TOOLS if "update" in n.lower() and "memory" not in n.lower()
                          and "güncelle" not in n.lower() and n not in ("update_fact",)
                          and "self" in n.lower()])
        src = Path(f.__file__).read_text(encoding="utf-8")
        self.assertNotIn("selfupdate", src)


if __name__ == "__main__":
    unittest.main()
