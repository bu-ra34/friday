"""face.py birim testleri: gerçek kamera hiç açılmaz (sahte kare kaynağı / sahte VideoCapture), saat enjekte edilir,
algılama/tanıma adımı (_look) senaryoyla değiştirilir. Gerçek face_owner.npy'ye yazılmaz.

cd eval && python -m unittest test_face
"""
import contextlib
import io
import sys
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import face  # noqa: E402

cv2 = face.cv2
FRAME = np.zeros((480, 640, 3), np.uint8)
NONE, OWNER, STRANGER, BOTH = (0, set()), (1, {"owner"}), (1, set()), (2, {"owner"})  # (yüz sayısı, tanınanlar)
FAIL = None  # kare okunamadı
_guard = mock.patch.object(cv2, "VideoCapture", side_effect=AssertionError("testte gerçek kamera açılmamalı"))


def setUpModule():
    _guard.start()


def tearDownModule():
    _guard.stop()


class Rig:
    """Senaryolu Watcher: at(t, sonuç) saati t'ye alır, _look'un o kontrolde ne 'göreceğini' ayarlar, bir kontrol yapar."""

    def __init__(self, **kw):
        self.t, self.result, self.events = 0.0, NONE, []
        self.w = face.Watcher(on_arrive=lambda first: self.events.append(("arrive", first)),
                              on_leave=lambda: self.events.append("leave"),
                              on_return=lambda: self.events.append("return"),
                              source=lambda: None if self.result is FAIL else FRAME, clock=lambda: self.t, **kw)
        self.w._look = lambda frame: self.result

    def at(self, t, result):
        self.t, self.result = t, result
        self.w._step()

    def run(self, start, end, result):
        for t in range(start, end + 1):
            self.at(t, result)


class TestArrive(unittest.TestCase):
    def test_first_arrival(self):
        r = Rig()
        r.run(0, 5, NONE)
        r.at(6, OWNER)
        self.assertEqual(r.events, [("arrive", True)])
        r.run(7, 1000, OWNER)  # sürekli oradaysa yeniden gelmiş sayılmaz
        self.assertEqual(r.events, [("arrive", True)])

    def test_arrival_after_gap(self):
        r = Rig()
        r.at(0, OWNER)
        r.run(1, 299, STRANGER)
        r.at(300, OWNER)
        self.assertEqual(r.events, [("arrive", True), ("arrive", False)])

    def test_no_rearrival_within_gap(self):
        r = Rig()
        r.at(0, OWNER)
        r.run(1, 298, NONE)  # 120'de leave
        r.at(299, OWNER)
        self.assertEqual(r.events, [("arrive", True), "leave", "return"])

    def test_gap_counts_from_last_sighting(self):
        r = Rig(arrive_gap=300)
        r.run(0, 100, OWNER)
        r.at(399, OWNER)
        r.at(700, OWNER)
        self.assertEqual(r.events, [("arrive", True), ("arrive", False)])

    def test_restart_makes_first_again(self):
        r = Rig()
        r.at(0, OWNER)
        r.w._reset()  # start() bunu çağırır
        r.at(1, OWNER)
        self.assertEqual(r.events, [("arrive", True), ("arrive", True)])

    def test_stranger_does_not_arrive(self):
        r = Rig()
        r.run(0, 50, STRANGER)
        self.assertEqual(r.events, [])


class TestLeaveReturn(unittest.TestCase):
    def test_leave_after(self):
        r = Rig(leave_after=120)
        r.at(0, OWNER)
        r.run(1, 120, NONE)  # yokluk 1'de başladı
        self.assertEqual(r.events, [("arrive", True)])
        r.at(121, NONE)
        self.assertEqual(r.events, [("arrive", True), "leave"])

    def test_single_leave_per_absence(self):
        r = Rig()
        r.run(0, 1000, NONE)
        self.assertEqual(r.events, ["leave"])

    def test_return_then_next_absence(self):
        r = Rig()
        r.run(0, 130, NONE)
        r.at(131, STRANGER)  # aşağı bakan sahip tanınmayabilir; herhangi bir yüz döndü sayılır
        r.at(132, STRANGER)
        self.assertEqual(r.events, ["leave", "return"])
        r.run(133, 260, NONE)
        self.assertEqual(r.events, ["leave", "return", "leave"])

    def test_return_and_arrive_same_check(self):
        r = Rig()
        r.at(0, OWNER)
        r.run(1, 400, NONE)
        r.at(401, OWNER)
        self.assertEqual(r.events, [("arrive", True), "leave", "return", ("arrive", False)])

    def test_any_face_keeps_presence(self):
        r = Rig()
        for t in range(0, 1000):
            r.at(t, STRANGER if t % 100 == 0 else NONE)
        self.assertEqual(r.events, [])


class TestQueries(unittest.TestCase):
    def test_initially_nothing(self):
        r = Rig()
        self.assertFalse(r.w.owner_recent())
        self.assertFalse(r.w.someone_recent())
        self.assertFalse(r.w.stranger_only())
        self.assertFalse(r.w.available)

    def test_stranger_only(self):
        r = Rig()
        for result, expected in [(OWNER, False), (STRANGER, True), (BOTH, False), ((3, set()), True),
                                 (NONE, False), (STRANGER, True), (FAIL, False)]:
            r.at(r.t + 1, result)
            self.assertEqual(r.w.stranger_only(), expected, result)

    def test_owner_recent_window(self):
        r = Rig()
        r.at(100, OWNER)
        r.t = 120
        self.assertTrue(r.w.owner_recent(20))
        self.assertTrue(r.w.owner_recent())
        r.t = 121
        self.assertFalse(r.w.owner_recent(20))
        self.assertTrue(r.w.owner_recent(30))

    def test_someone_recent_window(self):
        r = Rig()
        r.at(50, STRANGER)
        r.t = 70
        self.assertTrue(r.w.someone_recent(20))
        self.assertFalse(r.w.owner_recent(20))
        r.t = 71
        self.assertFalse(r.w.someone_recent(20))
        r.at(80, OWNER)
        r.at(85, NONE)
        self.assertTrue(r.w.someone_recent(5))
        self.assertTrue(r.w.owner_recent(5))
        self.assertFalse(r.w.someone_recent(4))


class TestAvailability(unittest.TestCase):
    def test_read_failure_sets_unavailable(self):
        r = Rig()
        r.at(0, OWNER)
        self.assertTrue(r.w.available)
        r.at(1, FAIL)
        self.assertFalse(r.w.available)
        r.at(2, NONE)
        self.assertTrue(r.w.available)

    def test_source_exception_sets_unavailable(self):
        r = Rig()
        r.w.source = lambda: 1 / 0
        with contextlib.redirect_stdout(io.StringIO()):
            r.at(0, NONE)
        self.assertFalse(r.w.available)

    def test_look_exception_sets_unavailable(self):
        r = Rig()
        r.w._look = lambda frame: [][0]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            r.at(0, NONE)
            r.at(1, NONE)
        self.assertFalse(r.w.available)
        self.assertEqual(out.getvalue().count("[yüz]"), 1)  # aynı hata her saniye basılmaz

    def test_absence_not_counted_while_blind(self):
        r = Rig()
        r.run(0, 60, NONE)
        r.run(61, 300, FAIL)  # kamera yokken kimse yok sayılmaz
        r.run(301, 420, NONE)
        self.assertEqual(r.events, [])
        r.at(421, NONE)
        self.assertEqual(r.events, ["leave"])


class FakeCap:
    """Sahte VideoCapture: `reads` sırayla ok/başarısız döner."""
    opened = []

    def __init__(self, *args):
        self.args, self.released = args, False
        FakeCap.opened.append(self)

    def read(self):
        ok = FakeCap.reads.pop(0) if FakeCap.reads else True
        return (True, FRAME) if ok else (False, None)

    def release(self):
        self.released = True


class TestCamera(unittest.TestCase):
    def setUp(self):
        FakeCap.opened, FakeCap.reads = [], []
        p = mock.patch.object(cv2, "VideoCapture", FakeCap)
        p.start()
        self.addCleanup(p.stop)

    def test_release_and_retry_every_30s(self):
        t = [0.0]
        w = face.Watcher(clock=lambda: t[0])
        w._look = lambda frame: NONE
        FakeCap.reads = [True, False, True]
        w._step()
        self.assertEqual(FakeCap.opened[0].args, (0, cv2.CAP_DSHOW))
        self.assertTrue(w.available)
        t[0] = 1
        w._step()  # okuma başarısız: bırak, 30 sn bekle
        self.assertFalse(w.available)
        self.assertTrue(FakeCap.opened[0].released)
        for t[0] in range(2, 31):
            w._step()
        self.assertEqual(len(FakeCap.opened), 1)
        self.assertFalse(w.available)
        t[0] = 31
        w._step()
        self.assertEqual(len(FakeCap.opened), 2)
        self.assertTrue(w.available)
        w._step()
        self.assertEqual(len(FakeCap.opened), 2)  # açık tutulur, her kontrolde yeniden açılmaz

    def test_stop_releases_camera(self):
        w = face.Watcher(interval=0.01)
        seen = threading.Event()
        w._look = lambda frame: (seen.set(), NONE)[1]
        w.start()
        self.assertTrue(seen.wait(5))
        self.assertTrue(w.available)
        w.stop()
        self.assertFalse(w._thread.is_alive())
        self.assertTrue(FakeCap.opened[0].released)
        self.assertFalse(w.available)


class TestCallbacksAndThread(unittest.TestCase):
    def test_callback_exception_in_step(self):
        r = Rig()
        r.w.on_arrive = lambda first: 1 / 0
        r.w.on_leave = lambda: 1 / 0
        with contextlib.redirect_stdout(io.StringIO()):
            r.at(0, OWNER)
            r.run(1, 200, NONE)
        self.assertTrue(r.w.owner_recent(200))
        self.assertTrue(r.w._left)

    def test_callback_exception_does_not_kill_thread(self):
        calls, looks, enough = [], [], threading.Event()

        def boom(first):
            calls.append(first)
            raise RuntimeError("callback patladı")

        def look(frame):
            looks.append(1)
            if len(looks) >= 10:
                enough.set()
            return OWNER

        w = face.Watcher(on_arrive=boom, arrive_gap=0, interval=0.005, source=lambda: FRAME)
        w._look = look
        with contextlib.redirect_stdout(io.StringIO()):
            w.start()
            self.assertTrue(enough.wait(5))
            self.assertTrue(w._thread.is_alive())
            w.stop()
        self.assertFalse(w._thread.is_alive())
        self.assertGreaterEqual(len(calls), 5)
        self.assertEqual(calls[0], True)

    def test_start_twice_one_thread(self):
        w = face.Watcher(interval=0.01, source=lambda: None)
        w.start()
        t = w._thread
        w.start()
        self.assertIs(w._thread, t)
        w.stop()


class TestGate(unittest.TestCase):
    def test_gate(self):
        self.assertTrue(face.gate_ok(None))
        r = Rig()
        self.assertTrue(face.gate_ok(r.w))  # hiç kare okunmadı: açık
        r.at(0, OWNER)
        self.assertTrue(face.gate_ok(r.w))
        r.at(21, STRANGER)
        self.assertFalse(face.gate_ok(r.w))
        r.at(22, NONE)
        self.assertFalse(face.gate_ok(r.w))
        r.at(23, FAIL)  # kamera düştü: kullanıcı dışarıda kalmasın
        self.assertTrue(face.gate_ok(r.w))
        r.at(24, OWNER)
        self.assertTrue(face.gate_ok(r.w))
        r.w.stop()
        self.assertTrue(face.gate_ok(r.w))


def unit(v):
    v = np.asarray(v, np.float32).reshape(1, -1)
    return v / np.linalg.norm(v)


class TestRecognition(unittest.TestCase):
    """Gerçek _look: algılama ve öznitelik sahte, eşleştirme gerçek."""

    def setUp(self):
        rng = np.random.default_rng(0)
        self.a, self.b, self.x = (unit(rng.normal(size=128)) for _ in range(3))
        self.w = face.Watcher(source=lambda: FRAME)
        self.w._det = self.w._rec = object()
        self.w._known = {"owner": np.vstack([self.a, self.b])}

    def look(self, feats):
        faces = np.zeros((len(feats), 15), np.float32)
        faces[:, 14] = np.arange(len(feats))  # hangi yüz olduğunu taşır
        with mock.patch.object(face, "_detect", lambda det, frame: faces), \
                mock.patch.object(face, "_feature", lambda rec, frame, f: feats[int(f[14])]):
            return self.w._look(FRAME)

    def test_max_over_stored_samples(self):
        self.assertEqual(self.look([self.x, self.b]), (2, {"owner"}))

    def test_threshold(self):
        near = unit(self.x * 0.6 + self.a * 0.45)  # kosinüs ~0.6
        far = unit(self.x * 0.95 + self.a * 0.2)   # kosinüs ~0.2
        self.assertGreater(face._similarity(near, self.w._known["owner"]), face.MATCH)
        self.assertLess(face._similarity(far, self.w._known["owner"]), face.MATCH)
        self.assertEqual(self.look([near]), (1, {"owner"}))
        self.assertEqual(self.look([far]), (1, set()))

    def test_only_three_faces_recognized(self):
        self.assertEqual(self.look([self.x, self.x, self.x, self.a, self.b]), (5, set()))

    def test_not_enrolled_never_owner(self):
        self.w._known = {}
        self.assertEqual(self.look([self.a]), (1, set()))

    def test_detect_downscales_and_sorts(self):
        class Det:
            def setInputSize(self, size):
                self.size = size

            def detect(self, img):
                self.shape = img.shape
                return 1, np.array([[10, 10, 20, 20] + [15] * 10 + [0.95],
                                    [50, 50, 100, 100] + [60] * 10 + [0.90]], np.float32)

        det = Det()
        faces = face._detect(det, np.zeros((720, 1280, 3), np.uint8))
        self.assertEqual(det.size, (640, 360))
        self.assertEqual(det.shape[:2], (360, 640))
        np.testing.assert_allclose(faces[0, :4], [100, 100, 200, 200])  # büyük yüz önce, özgün ölçekte
        np.testing.assert_allclose(faces[:, 14], [0.90, 0.95])         # skor ölçeklenmez
        np.testing.assert_allclose(faces[0, 4:14], [120] * 10)


class TestOwnerFile(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        p = mock.patch.object(face, "OWNER_FILE", Path(self.dir.name) / "face_owner.npy")
        p.start()
        self.addCleanup(p.stop)

    def test_enrolled(self):
        self.assertFalse(face.enrolled())
        np.save(face.OWNER_FILE, np.ones((3, 128), np.float32))
        self.assertTrue(face.enrolled())
        np.testing.assert_allclose(np.linalg.norm(face._load_owner(), axis=1), 1, rtol=1e-6)
        face.OWNER_FILE.write_bytes(b"bozuk")
        self.assertFalse(face.enrolled())
        np.save(face.OWNER_FILE, np.ones((0, 128), np.float32))
        self.assertFalse(face.enrolled())


class TestEnroll(unittest.TestCase):
    """Kayıt döngüsü: sahte kamera, sahte algılama, pencere fonksiyonları susturulmuş; putText gerçek."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.keys = []
        self.frames = []  # her kare için _detect sonucu
        rng = np.random.default_rng(1)
        base = rng.normal(size=128)
        feats = iter([(base + rng.normal(scale=0.3, size=128)).astype(np.float32).reshape(1, -1) for _ in range(50)])
        FakeCap.opened, FakeCap.reads = [], []
        for p in [mock.patch.object(face, "OWNER_FILE", Path(self.dir.name) / "face_owner.npy"),
                  mock.patch.object(face, "GAP", 0),
                  mock.patch.object(cv2, "VideoCapture", FakeCap),
                  mock.patch.object(face, "_detect", lambda det, frame: self.frames.pop(0)),
                  mock.patch.object(face, "_feature", lambda rec, frame, f: next(feats)),
                  mock.patch.object(cv2, "imshow", lambda *a: None),
                  mock.patch.object(cv2, "waitKey", lambda *a: self.keys.pop(0) if self.keys else -1),
                  mock.patch.object(cv2, "getWindowProperty", lambda *a: 1.0),
                  mock.patch.object(cv2, "destroyAllWindows", lambda: None)]:
            p.start()
            self.addCleanup(p.stop)

    @staticmethod
    def row(score=0.95, width=200):
        return np.array([[200, 100, width, width] + [250] * 10 + [score]], np.float32)

    def test_collects_only_good_samples_and_saves(self):
        bad = [np.empty((0, 15), np.float32), np.vstack([self.row(), self.row()]),
               self.row(score=0.85), self.row(width=50)]
        self.frames = bad + [self.row()] * 4
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertTrue(face.enroll(samples=4))
        self.assertEqual(np.load(face.OWNER_FILE).shape, (4, 128))
        self.assertTrue(face.enrolled())
        self.assertTrue(FakeCap.opened[0].released)
        self.assertIn("Tutarlılık", out.getvalue())
        self.assertEqual(self.frames, [])

    def test_esc_cancels_without_saving(self):
        self.frames = [self.row()] * 3
        self.keys = [-1, 27]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(face.enroll(samples=10))
        self.assertFalse(face.OWNER_FILE.exists())
        self.assertTrue(FakeCap.opened[0].released)

    def test_camera_failure(self):
        FakeCap.reads = [False]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(face.enroll(samples=3))
        self.assertFalse(face.OWNER_FILE.exists())


class TestRealModels(unittest.TestCase):
    """Duman testi: gerçek ONNX modelleri yüklenir, sentetik karelerde çalışır (kamera yok)."""

    def test_blank_frame(self):
        with mock.patch.object(face, "OWNER_FILE", Path(tempfile.gettempdir()) / "yok_face_owner.npy"), \
                mock.patch.object(face, "PEOPLE_DIR", Path(tempfile.gettempdir()) / "yok_people"):
            w = face.Watcher(source=lambda: np.zeros((720, 1280, 3), np.uint8))
            w._step()
        self.assertTrue(w.available)
        self.assertEqual(w._look(np.zeros((480, 640, 3), np.uint8)), (0, set()))

    def test_feature_pipeline_matches_opencv_cosine(self):
        det, rec = face._models()
        rng = np.random.default_rng(2)
        img1 = rng.integers(0, 255, (480, 640, 3), dtype=np.uint8)
        img2 = np.full((480, 640, 3), 128, np.uint8)
        row = np.array([200, 100, 200, 240, 250, 180, 350, 180, 300, 230, 260, 290, 340, 290, 0.99], np.float32)
        f1, f2 = face._feature(rec, img1, row), face._feature(rec, img2, row)
        self.assertEqual(f1.shape, (1, 128))
        owner = f1 / np.linalg.norm(f1)
        self.assertAlmostEqual(face._similarity(f1, owner), 1.0, places=5)
        self.assertAlmostEqual(face._similarity(f2, owner), rec.match(f1, f2, cv2.FaceRecognizerSF_FR_COSINE), places=5)
        self.assertEqual(len(face._detect(det, img1)), 0)


ALI = (1, {"ali"})  # yalnız misafir


def rows(*specs):
    """Sahte algılama satırları; her biri (öznitelik sırası, skor, genişlik). Sıra 4. sütunda taşınır."""
    r = np.zeros((len(specs), 15), np.float32)
    for i, (k, score, width) in enumerate(specs):
        r[i, [2, 3, 4, 14]] = width, width, k, score
    return r


class FakeFaces:
    """_detect/_feature yerine: algılama `self.rows`'u döner, öznitelik satırdaki sıradan `feats` içinden seçilir."""

    def __init__(self, test, feats):
        self.rows, self.feats = rows(), feats
        for p in (mock.patch.object(face, "_detect", lambda det, frame: self.rows),
                  mock.patch.object(face, "_feature", lambda rec, frame, f: self.feats[int(f[4])])):
            p.start()
            test.addCleanup(p.stop)


class TestPeople(unittest.TestCase):
    """Birden çok kişi: gerçek _look ve eşleştirme (sahte algılama/öznitelik), sonuçların izleyiciye etkisi."""

    def setUp(self):
        rng = np.random.default_rng(3)
        self.o, self.g, self.x = (unit(rng.normal(size=128)) for _ in range(3))  # sahip, misafir, yabancı
        self.t, self.events = 0.0, []
        self.w = face.Watcher(on_arrive=lambda first: self.events.append("arrive"), source=lambda: FRAME,
                              clock=lambda: self.t)
        self.w._det = self.w._rec = object()
        self.w._known = {"owner": self.o, "ali": self.g}
        self.fake = FakeFaces(self, [self.o, self.g, self.x])

    def look(self, *feats):
        self.fake.feats = list(feats)
        self.fake.rows = rows(*((i, 0.95, 200 - i) for i in range(len(feats))))
        return self.w._look(FRAME)

    def test_each_face_gets_its_person(self):
        self.assertEqual(self.look(self.x, self.g, self.o), (3, {"owner", "ali"}))
        self.assertEqual(self.look(self.g), (1, {"ali"}))
        self.assertEqual(self.look(self.x), (1, set()))

    def test_highest_similarity_wins(self):
        more_guest = unit(self.o * 0.55 + self.g * 0.83)
        more_owner = unit(self.o * 0.83 + self.g * 0.55)
        for f in (more_guest, more_owner):  # ikisine de eşiğin üstünde benziyor
            self.assertGreater(min(face._similarity(f, self.o), face._similarity(f, self.g)), face.MATCH)
        self.assertEqual(self.look(more_guest), (1, {"ali"}))
        self.assertEqual(self.look(more_owner), (1, {"owner"}))

    def test_threshold(self):
        near = unit(self.x * 0.6 + self.g * 0.45)
        far = unit(self.x * 0.95 + self.g * 0.2)
        self.assertGreater(face._similarity(near, self.g), face.MATCH)
        self.assertLess(face._similarity(far, self.g), face.MATCH)
        self.assertEqual(self.look(near), (1, {"ali"}))
        self.assertEqual(self.look(far), (1, set()))

    def test_guest_alone_is_known_but_not_owner(self):
        self.fake.feats, self.fake.rows = [self.g], rows((0, 0.95, 200))
        self.w._step()
        self.assertEqual(self.w.people_recent(), {"ali"})
        self.assertFalse(self.w.owner_recent())
        self.assertFalse(self.w.stranger_only())
        self.assertTrue(face.gate_ok(self.w))
        self.assertEqual(self.events, [])  # misafir sahip gibi karşılanmaz


class TestPeopleRecent(unittest.TestCase):
    def test_window(self):
        r = Rig()
        self.assertEqual(r.w.people_recent(), set())
        r.at(100, ALI)
        r.at(105, OWNER)
        r.at(110, NONE)  # boş kare kimseyi silmez
        r.t = 120
        self.assertEqual(r.w.people_recent(20), {"owner", "ali"})
        r.t = 121
        self.assertEqual(r.w.people_recent(20), {"owner"})
        self.assertEqual(r.w.people_recent(30), {"owner", "ali"})
        r.t = 126
        self.assertEqual(r.w.people_recent(), set())
        r.at(127, (2, {"owner", "ali"}))
        self.assertEqual(r.w.people_recent(0), {"owner", "ali"})
        r.w._reset()  # start() bunu çağırır
        self.assertEqual(r.w.people_recent(), set())

    def test_guest_counts_as_face_not_owner(self):
        r = Rig()
        r.run(0, 50, ALI)
        self.assertEqual(r.events, [])  # gelme sadece sahiple
        self.assertFalse(r.w.stranger_only())
        r.at(51, (2, {"ali"}))  # misafir + tanınmayan biri: yalnız yabancı değil
        self.assertFalse(r.w.stranger_only())
        r.run(52, 172, NONE)
        r.at(173, ALI)  # ayrılma/dönüş herhangi bir yüzle
        self.assertEqual(r.events, ["leave", "return"])

    def test_gate_with_guest(self):
        r = Rig()
        r.at(0, ALI)
        self.assertTrue(face.gate_ok(r.w))
        self.assertFalse(r.w.owner_recent(20))
        r.at(20, STRANGER)
        self.assertTrue(face.gate_ok(r.w))
        r.at(21, STRANGER)
        self.assertFalse(face.gate_ok(r.w))
        r.at(22, (2, {"ali"}))
        self.assertTrue(face.gate_ok(r.w))


GOOD, BLURRY, SMALL = (0.95, 200), (0.85, 200), (0.95, 50)  # (skor, genişlik); 640'lık karede en az 96 px


class TestCaptureNewFace(unittest.TestCase):
    """Yeni yüz toplama: çağıran ayrı iş parçacığında bekler, _step elle ve sahte saatle sürülür."""

    def setUp(self):
        rng = np.random.default_rng(4)
        self.o, self.g, self.x, self.y = (unit(rng.normal(size=128)) for _ in range(4))
        self.t, self.frame = 0.0, FRAME
        self.fake = FakeFaces(self, [self.o, self.g, self.x, self.y])  # 0 sahip, 1 misafir, 2 yeni, 3 başka yabancı
        self.w = face.Watcher(source=lambda: self.frame, clock=lambda: self.t)
        self.w._det = self.w._rec = object()
        self.w._known = {"owner": self.o, "ali": self.g}
        self.step(0)  # kamera çalışıyor (available)

    def step(self, t, *faces, frame=FRAME):
        self.t, self.frame, self.fake.rows = t, frame, rows(*faces)
        self.w._step()

    def begin(self, **kw):
        out = {}
        th = threading.Thread(target=lambda: out.update(result=self.w.capture_new_face(**kw)), daemon=True)
        th.start()
        end = time.monotonic() + 5
        while self.w._collect is None and th.is_alive() and time.monotonic() < end:
            time.sleep(0.001)
        return th, out, self.w._collect

    def finish(self, th, out):
        th.join(5)
        self.assertFalse(th.is_alive())
        return out["result"]

    def test_only_single_unknown_face_sampled(self):
        th, out, c = self.begin(samples=3, timeout=10)
        script = [((), 0),
                  (((2, *GOOD), (3, *GOOD)), 0),                          # iki yabancı: hangisi yeni kişi belli değil
                  (((2, *BLURRY),), 0),
                  (((2, *SMALL),), 0),
                  (((0, *GOOD), (1, *GOOD)), 0),                          # hepsi tanıdık
                  (((0, *GOOD), (2, *GOOD)), 1),                          # sahip yanındayken alınır
                  (((2, *GOOD), (3, *BLURRY)), 1),                        # bulanık yabancı da belirsizlik
                  (((0, *GOOD), (1, *GOOD), (2, *GOOD), (3, *SMALL)), 1),  # 3'ten fazla yüz: dördüncü tanınmadı
                  (((0, *GOOD), (1, *GOOD), (2, *GOOD)), 2),
                  (((2, *GOOD),), 3)]
        for i, (faces, n) in enumerate(script):
            self.step(1 + i, *faces)
            self.assertEqual(len(c["feats"]), n, faces)
        result = self.finish(th, out)
        self.assertEqual(result.shape, (3, 128))
        self.assertEqual(result.dtype, np.float32)
        np.testing.assert_allclose(result, np.repeat(self.x, 3, axis=0))
        self.assertIsNone(self.w._collect)
        self.assertEqual(self.w.people_recent(), {"owner", "ali"})  # tanıma toplama sırasında da sürer

    def test_samples_spaced(self):
        th, out, c = self.begin(samples=2, timeout=10)
        for t, n in ((1.0, 1), (1.2, 1), (1.49, 1)):
            self.step(t, (2, *GOOD))
            self.assertEqual(len(c["feats"]), n, t)
        self.step(1.5, (2, *GOOD))
        self.assertEqual(self.finish(th, out).shape, (2, 128))

    def test_timeout(self):
        th, out, c = self.begin(samples=3, timeout=0.2)
        self.step(1, (2, *GOOD))
        self.assertIsNone(self.finish(th, out))  # yarım kalan toplama kaydedilmez
        self.assertIsNone(self.w._collect)
        self.step(2, (2, *GOOD))  # sonraki kareler eski toplamaya eklenmez
        self.assertEqual(len(c["feats"]), 1)
        th, out, _ = self.begin(samples=1, timeout=10)  # yeniden denenebilir
        self.step(3, (2, *GOOD))
        self.assertEqual(self.finish(th, out).shape, (1, 128))

    def test_camera_unavailable(self):
        w = face.Watcher(source=lambda: FRAME)  # hiç kare okunmadı
        start = time.monotonic()
        self.assertIsNone(w.capture_new_face(timeout=5))
        th, out, _ = self.begin(samples=3, timeout=10)
        self.step(1, (2, *GOOD))
        self.step(2, frame=None)  # kamera düştü: zaman aşımı beklenmez
        self.assertIsNone(self.finish(th, out))
        self.assertLess(time.monotonic() - start, 4)

    def test_one_capture_at_a_time(self):
        th, out, _ = self.begin(samples=1, timeout=10)
        self.assertIsNone(self.w.capture_new_face(timeout=5))  # beklemeden döner
        self.step(1, (2, *GOOD))
        self.assertEqual(self.finish(th, out).shape, (1, 128))

    def test_running_watcher_looks_faster_while_capturing(self):
        known = {"owner": self.o, "ali": self.g}
        self.fake.rows = rows((0, *GOOD), (2, *GOOD))
        with mock.patch.object(face, "_models", lambda: (object(), object())), \
                mock.patch.object(face, "_load_known", lambda: known), mock.patch.object(face, "GAP", 0.01):
            w = face.Watcher(interval=0.5, source=lambda: FRAME)
            w.start()
            self.addCleanup(w.stop)  # test düşse de iş parçacığı sahte algılama kalkınca çalışmaya devam etmesin
            end = time.monotonic() + 5
            while not w.available and time.monotonic() < end:
                time.sleep(0.005)
            start = time.monotonic()
            result = w.capture_new_face(samples=5, timeout=5)
            took = time.monotonic() - start
            self.assertEqual(result.shape, (5, 128))
            self.assertLess(took, 1.5)  # her 0.5 sn'de bir baksaydı en az 2 sn sürerdi
            self.fake.rows = rows((0, *GOOD))  # yeni yüz yok: toplama izleyici durunca bitmeli
            out = {}
            th = threading.Thread(target=lambda: out.update(result=w.capture_new_face(timeout=10)), daemon=True)
            th.start()
            while w._collect is None and th.is_alive() and time.monotonic() < end + 5:
                time.sleep(0.005)
            w.stop()
            th.join(5)
        self.assertFalse(th.is_alive())
        self.assertIsNone(out["result"])


class TestPeopleFiles(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for p in (mock.patch.object(face, "PEOPLE_DIR", Path(self.dir.name) / "people"),
                  mock.patch.object(face, "OWNER_FILE", Path(self.dir.name) / "face_owner.npy")):
            p.start()
            self.addCleanup(p.stop)
        self.feats = np.random.default_rng(5).normal(size=(4, 128)).astype(np.float32)

    def test_save_and_load_utf8(self):
        self.assertEqual(face.load_people(), {})  # klasör yok
        face.save_person("ayse", "Ayşe Yılmaz", "Ayşe Hanım", self.feats)
        face.save_person("çağrı", "Çağrı Öztürk", "Çağrı Bey", self.feats[:2], role="aile")
        d = face.PEOPLE_DIR / "ayse"
        np.testing.assert_array_equal(np.load(d / "face.npy"), self.feats)
        self.assertIn("Ayşe Hanım", (d / "info.json").read_bytes().decode("utf-8"))  # kaçışsız, okunur UTF-8
        self.assertEqual(face.load_people(), {
            "ayse": {"name": "Ayşe Yılmaz", "address": "Ayşe Hanım", "role": "guest"},
            "çağrı": {"name": "Çağrı Öztürk", "address": "Çağrı Bey", "role": "aile"}})
        face.save_person("ayse", "Ayşe Yılmaz", "Ayşe", self.feats[:1])  # üzerine yazar
        self.assertEqual(face.load_people()["ayse"]["address"], "Ayşe")
        self.assertEqual(np.load(d / "face.npy").shape, (1, 128))
        self.assertFalse(face.OWNER_FILE.exists())  # sahibe dokunulmaz
        self.assertEqual(set(face._load_known()), {"ayse", "çağrı"})
        np.save(face.OWNER_FILE, self.feats)
        known = face._load_known()
        self.assertEqual(set(known), {"ayse", "çağrı", "owner"})
        np.testing.assert_allclose(np.linalg.norm(known["ayse"], axis=1), 1, rtol=1e-6)

    def test_corrupt_entries_skipped(self):
        face.save_person("iyi", "İyi", "İyi Bey", self.feats)
        ok = json.dumps({"name": "X", "address": "X"}).encode()
        for pid, info, feats in (("bozukjson", b"{", self.feats),
                                 ("adsiz", json.dumps({"address": "X"}).encode(), self.feats),
                                 ("liste", b"[1, 2]", self.feats),
                                 ("sayi", json.dumps({"name": 5, "address": "X"}).encode(), self.feats),
                                 ("yuzsuz", ok, None),
                                 ("bosyuz", ok, np.zeros((0, 128), np.float32)),
                                 ("owner", ok, self.feats)):  # sahip misafir klasöründen gelemez
            d = face.PEOPLE_DIR / pid
            d.mkdir()
            (d / "info.json").write_bytes(info)
            if feats is not None:
                np.save(d / "face.npy", feats)
        (face.PEOPLE_DIR / "bozukyuz").mkdir()
        (face.PEOPLE_DIR / "bozukyuz" / "info.json").write_bytes(ok)
        (face.PEOPLE_DIR / "bozukyuz" / "face.npy").write_bytes(b"bozuk")
        (face.PEOPLE_DIR / "dosya").write_text("klasör değil")
        self.assertEqual(list(face.load_people()), ["iyi"])
        self.assertEqual(set(face._load_known()), {"iyi"})

    def test_invalid_ids(self):
        for pid in ("owner", "..", "../x", "a/b", "a\\b", "a b", "", None):
            with self.assertRaises(ValueError, msg=pid):
                face.save_person(pid, "X", "X", self.feats)
            self.assertFalse(face.remove_person(pid), pid)
        with self.assertRaises(ValueError):
            face.save_person("x", "X", "X", np.zeros((0, 128), np.float32))
        self.assertTrue(Path(self.dir.name).exists())

    def test_remove(self):
        face.save_person("ayse", "Ayşe", "Ayşe Hanım", self.feats)
        np.save(face.OWNER_FILE, self.feats)
        (face.PEOPLE_DIR / "owner").mkdir()
        self.assertTrue(face.remove_person("ayse"))
        self.assertFalse((face.PEOPLE_DIR / "ayse").exists())
        self.assertFalse(face.remove_person("ayse"))
        self.assertFalse(face.remove_person("owner"))
        self.assertTrue(face.OWNER_FILE.exists())
        self.assertTrue((face.PEOPLE_DIR / "owner").exists())
        self.assertEqual(face.load_people(), {})

    def test_reload_people(self):
        rng = np.random.default_rng(6)
        o, g = unit(rng.normal(size=128)), unit(rng.normal(size=128))
        np.save(face.OWNER_FILE, o)
        t = [0.0]
        w = face.Watcher(source=lambda: FRAME, clock=lambda: t[0])
        w._det = w._rec = object()
        w.reload_people()
        fake = FakeFaces(self, [o, g])
        fake.rows = rows((0, *GOOD), (1, *GOOD))
        self.assertEqual(w._look(FRAME), (2, {"owner"}))
        face.save_person("ali", "Ali", "Ali Bey", g)
        self.assertEqual(w._look(FRAME), (2, {"owner"}))  # yeniden yüklenene kadar tanınmaz
        w.reload_people()
        self.assertEqual(w._look(FRAME), (2, {"owner", "ali"}))
        w._step()
        self.assertEqual(w.people_recent(), {"owner", "ali"})
        face.remove_person("ali")
        w.reload_people()
        self.assertEqual(w.people_recent(), {"owner"})  # silinen kişi "yakında görüldü" kalmaz
        self.assertEqual(w._look(FRAME), (2, {"owner"}))


class TestSnapshot(unittest.TestCase):
    def test_latest_frame_copy_and_stale(self):
        r = Rig()
        self.assertIsNone(r.w.snapshot())  # henüz kare yok
        r.at(10, NONE)
        snap = r.w.snapshot()
        self.assertEqual(snap.shape, FRAME.shape)
        self.assertIsNot(snap, FRAME)  # kopya: izleyici kareyi değiştirse de etkilenmez
        r.at(14, FAIL)  # kamera düştü: son kare 4 sn önce
        self.assertIsNotNone(r.w.snapshot())
        r.at(16, FAIL)
        self.assertIsNone(r.w.snapshot())  # 6 sn eski kare gösterilmez


class TestCorruptedCameraHealing(unittest.TestCase):
    def test_corrupted_static_frame_detection(self):
        rng = np.random.default_rng(42)
        snow = rng.integers(0, 256, size=(480, 640, 3), dtype=np.uint8)
        snow[-40:] = 0  # alt siyah şeritli karıncalı kare
        self.assertTrue(face._is_corrupted(snow))
        self.assertFalse(face._is_corrupted(np.zeros((480, 640, 3), np.uint8)))
        smooth = np.tile(np.linspace(20, 220, 640, dtype=np.uint8)[None, :, None], (480, 1, 3))
        self.assertFalse(face._is_corrupted(smooth))

    def test_watcher_auto_heals_corrupted_frame_and_resets(self):
        rng = np.random.default_rng(7)
        snow = rng.integers(0, 256, size=(480, 640, 3), dtype=np.uint8)
        clean = np.full((480, 640, 3), 120, dtype=np.uint8)
        opened = []
        frames = [snow, clean, clean]

        class SeqCap:
            def __init__(self, *args):
                self.args, self.released, self.sets = args, False, []
                opened.append(self)

            def set(self, prop, val):
                self.sets.append((prop, val))

            def read(self):
                return True, frames.pop(0) if frames else clean

            def release(self):
                self.released = True

        t = [0.0]
        w = face.Watcher(clock=lambda: t[0])
        w._look = lambda frame: NONE
        with mock.patch.object(cv2, "VideoCapture", SeqCap), contextlib.redirect_stdout(io.StringIO()):
            w._step()  # karıncalı kare: serbest bırakılır, MJPG arka ucuna geçilir
            self.assertFalse(w.available)
            self.assertIsNone(w.snapshot())
            self.assertTrue(opened[0].released)
            t[0] = 3.0  # 2 sn sonra yeniden açılır
            w._step()
            self.assertTrue(w.available)
            self.assertEqual(len(opened), 2)
            self.assertEqual(opened[1].args, (0, cv2.CAP_DSHOW))
            self.assertTrue(any(p == cv2.CAP_PROP_FOURCC for p, _ in opened[1].sets))

            w.reset_camera()
            w._step()
            self.assertEqual(len(opened), 3)
            self.assertEqual(opened[2].args, (0, cv2.CAP_MSMF))


if __name__ == "__main__":
    unittest.main()
