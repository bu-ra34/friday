"""Yüz tanıma: kamerada sahibi ve tanıttığı misafirleri tanır, masaya gelip gitmeyi fark eder. YuNet (algılama) +
SFace (tanıma), ikisi de OpenCV içinde yerel çalışır. Diske yalnızca yüz öznitelikleri (face_owner.npy,
people/<pid>/face.npy) ve misafirin adı/hitabı (people/<pid>/info.json) yazılır, görüntü asla kaydedilmez.

Kayıt: python face.py --kaydet
"""
import json
import re
import shutil
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np

MODEL_DIR = Path(__file__).parent / "models" / "face"
OWNER_FILE = Path(__file__).parent / "face_owner.npy"
PEOPLE_DIR = Path(__file__).parent / "people"  # misafirler: people/<pid>/face.npy + info.json (sahip OWNER_FILE'da)
OWNER = "owner"  # sahibin kişi kimliği (pid)
MATCH = 0.363    # SFace kosinüs eşiği: üstü aynı kişi
SCORE = 0.8      # algılama eşiği; aşağı bakan yüz de varlık sayılsın diye 0.9'dan biraz düşük (kayıt 0.9 ister)
WIDTH = 640      # algılamadan önce kare bu genişliğe küçültülür
MAX_FACES = 3    # karede en çok kaç yüz tanınır (büyükten küçüğe)
RETRY = 30       # kamera okunamazsa kaç sn sonra yeniden açılır
GAP = 0.5        # kayıt örnekleri arası en az süre (sn), örnekler birbirinden farklı olsun
WIN = "FRIDAY"


def _models():
    log = cv2.utils.logging
    level = log.getLogLevel()
    log.setLogLevel(log.LOG_LEVEL_ERROR)  # OpenCV 5'in zararsız "Targets are not supported" uyarısını gizle
    try:
        det = cv2.FaceDetectorYN.create(str(MODEL_DIR / "face_detection_yunet_2023mar.onnx"), "", (WIDTH, 480), SCORE)
        rec = cv2.FaceRecognizerSF.create(str(MODEL_DIR / "face_recognition_sface_2021dec.onnx"), "")
    finally:
        log.setLogLevel(level)
    return det, rec


_BACKENDS = ((cv2.CAP_DSHOW, None), (cv2.CAP_DSHOW, "MJPG"), (cv2.CAP_MSMF, None))


def _is_corrupted(frame) -> bool:
    """Karıncalı/bozuk RGB statik kamera karesini algılar; normal siyah veya sahne karesini bozuk saymaz."""
    if frame is None or getattr(frame, "ndim", 0) != 3 or frame.shape[0] < 32 or frame.shape[1] < 32:
        return True
    h = frame.shape[0]
    band = frame[h // 10:(h * 3) // 4, :]
    sub = band[::4, ::4].astype(np.int16)
    if sub.shape[0] < 2 or sub.shape[1] < 2:
        return False
    dx = float(np.abs(sub[:, :-1] - sub[:, 1:]).mean())
    dy = float(np.abs(sub[:-1, :] - sub[1:, :]).mean())
    std = float(sub.std())
    return dx >= 42.0 and dy >= 42.0 and std >= 40.0


def _camera(backend=cv2.CAP_DSHOW, fourcc=None):
    # DirectShow: MSMF'e göre çok daha hızlı açılır; bozuk karıncada MJPG / MSMF sırayla denenir
    cap = cv2.VideoCapture(0, backend)
    if hasattr(cap, "set"):
        if hasattr(cv2, "CAP_PROP_BUFFERSIZE"):
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        if fourcc:
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
    return cap


def _detect(det, frame):
    """Yüz satırları (N x 15), özgün kare koordinatlarında ve büyükten küçüğe sıralı."""
    h, w = frame.shape[:2]
    s = min(1.0, WIDTH / w)
    small = cv2.resize(frame, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA) if s < 1 else frame
    det.setInputSize((small.shape[1], small.shape[0]))
    faces = det.detect(small)[1]
    if faces is None:
        return np.empty((0, 15), np.float32)
    faces[:, :14] /= s  # hizalama tam çözünürlükte yapılsın
    return faces[np.argsort(-faces[:, 2] * faces[:, 3])]


def _feature(rec, frame, face):
    return rec.feature(rec.alignCrop(frame, face))


def _similarity(feat, stored):
    """Kayıtlı örneklere en yüksek kosinüs benzerliği (FaceRecognizerSF.match FR_COSINE ile aynı hesap)."""
    f = feat.ravel()
    return float((stored @ (f / np.linalg.norm(f))).max())


def _best(feat, known):
    """En benzer kişinin pid'i (benzerlik >= MATCH olanlar arasında en yüksek); kimse değilse None."""
    pid, best = None, MATCH
    for p, stored in known.items():
        s = _similarity(feat, stored)
        if s >= best:
            pid, best = p, s
    return pid


def _load_feats(path):
    """Normalize edilmiş kayıtlı öznitelikler (N x 128); kayıt yoksa ya da okunamıyorsa None."""
    try:
        f = np.load(path).reshape(-1, 128).astype(np.float32)
    except Exception:
        return None
    return f / np.linalg.norm(f, axis=1, keepdims=True) if len(f) else None


def _load_owner():
    return _load_feats(OWNER_FILE)


def _guest_id(pid):
    """Misafir kimliği klasör adı olur: sadece harf/rakam/_/- ('..' gibi bir değer başka bir yeri sildirmesin)."""
    return isinstance(pid, str) and pid != OWNER and re.fullmatch(r"[\w-]+", pid) is not None


def _guests():
    """pid -> (bilgi, normalize öznitelikler); eksik ya da bozuk kayıtlar atlanır."""
    try:
        dirs = sorted(PEOPLE_DIR.iterdir())
    except OSError:  # klasör yok: misafir yok
        return {}
    out = {}
    for d in dirs:
        if not _guest_id(d.name):
            continue
        try:
            info = json.loads((d / "info.json").read_text(encoding="utf-8"))
            name, address, role = info["name"], info["address"], info.get("role", "guest")
        except Exception:
            continue
        feats = _load_feats(d / "face.npy")
        if feats is not None and all(isinstance(v, str) for v in (name, address, role)):
            out[d.name] = ({"name": name, "address": address, "role": role}, feats)
    return out


def _load_known():
    """Tanınacak herkes: pid -> normalize öznitelikler (misafirler + kayıtlıysa sahip "owner")."""
    known = {pid: feats for pid, (_, feats) in _guests().items()}
    owner = _load_owner()
    if owner is not None:
        known[OWNER] = owner
    return known


def load_people() -> dict:
    """Misafirler (sahip hariç): pid -> {"name", "address", "role"}. Eksik ya da bozuk kayıtlar atlanır."""
    return {pid: info for pid, (info, _) in _guests().items()}


def save_person(pid: str, name: str, address: str, face_feats, role: str = "guest") -> None:
    """Misafiri kaydeder (varsa üzerine yazar). Görüntü değil, yalnızca yüz öznitelikleri ve ad/hitap yazılır.
    Watcher'ın tanıması için ardından reload_people() çağrılmalı."""
    if not _guest_id(pid):
        raise ValueError(f"geçersiz kişi kimliği: {pid!r}")
    feats = np.asarray(face_feats, np.float32).reshape(-1, 128)
    if not len(feats):
        raise ValueError("yüz örneği yok")
    d = PEOPLE_DIR / pid
    d.mkdir(parents=True, exist_ok=True)
    np.save(d / "face.npy", feats)
    (d / "info.json").write_text(json.dumps({"name": name, "address": address, "role": role}, ensure_ascii=False),
                                 encoding="utf-8")


def remove_person(pid: str) -> bool:
    """Misafirin kaydını (people/<pid>/) siler; yoksa False. Sahip buradan asla silinmez."""
    if not _guest_id(pid) or not (PEOPLE_DIR / pid).is_dir():
        return False
    shutil.rmtree(PEOPLE_DIR / pid)
    return True


def enrolled() -> bool:
    return _load_owner() is not None


def enroll(samples: int = 15) -> bool:
    """Sahibin yüzünü kaydeder: tek yüz, net (skor >= 0.9) ve yeterince büyükken aralıklı örnek toplar. Esc iptal."""
    det, rec = _models()
    font = cv2.FontFace("sans")  # Hershey yazı tipleri Türkçe harfleri çizemiyor
    cap = _camera()
    feats, last = [], 0.0
    print("Kameraya bakın, başınızı hafifçe sağa-sola çevirin; birkaç saniye sürer. İptal: Esc")
    try:
        while len(feats) < samples:
            ok, frame = cap.read()
            if not ok:
                print("Kameradan görüntü alınamadı (başka bir uygulama kullanıyor olabilir).")
                return False
            faces = _detect(det, frame)
            good = False
            if len(faces) != 1:
                msg = "Yüz bulunamadı, kameraya bakın" if len(faces) == 0 else "Kadrajda yalnızca siz olun"
            elif faces[0, 14] < 0.9:
                msg = "Yüzünüz net görünmüyor, ışığa dönün"
            elif faces[0, 2] < frame.shape[1] * 0.15:
                msg = "Biraz yaklaşın"
            else:
                good = True
                if time.monotonic() - last >= GAP:
                    feats.append(_feature(rec, frame, faces[0]))
                    last = time.monotonic()
                    print(f"  {len(feats)}/{samples}")
                msg = f"{len(feats)}/{samples}  Başınızı hafifçe sağa-sola çevirin"
            view = frame.copy()
            for x, y, w, h in faces[:, :4].astype(int):
                cv2.rectangle(view, (x, y), (x + w, y + h), (0, 200, 0) if good else (0, 140, 255), 2)
            cv2.rectangle(view, (0, 0), (view.shape[1], 40), (0, 0, 0), -1)
            cv2.putText(view, msg + "   (Esc: iptal)", (10, 28), (255, 255, 255), font, 20)
            cv2.imshow(WIN, view)
            if cv2.waitKey(1) & 0xFF == 27 or cv2.getWindowProperty(WIN, cv2.WND_PROP_VISIBLE) < 1:
                print("Kayıt iptal edildi.")
                return False
    finally:
        cap.release()
        cv2.destroyAllWindows()
    feats = np.vstack(feats)
    np.save(OWNER_FILE, feats)
    print(f"Kaydedildi: {OWNER_FILE} ({len(feats)} örnek, yalnızca öznitelik).")
    if len(feats) > 1:
        n = feats / np.linalg.norm(feats, axis=1, keepdims=True)
        sim = n @ n.T
        mean = (sim.sum() - len(sim)) / (len(sim) ** 2 - len(sim))
        np.fill_diagonal(sim, -1)
        worst = sim.max(1).min()  # her örneğin diğerlerine en iyi benzerliği; en kötüsü
        print(f"Tutarlılık: ortalama benzerlik {mean:.2f}, en zayıf örnek {worst:.2f} (eşik {MATCH}).")
        if worst < MATCH:
            print("Uyarı: bazı örnekler birbirine benzemiyor. Daha iyi ışıkta yeniden kaydedin: python face.py --kaydet")
    return True


class Watcher:
    """Arka planda ~her `interval` sn'de kameraya bakar. Ayrılma/dönüş herhangi bir yüzle, gelme sahibi tanıyarak
    belirlenir; misafirler de tanınır (people_recent). Geri çağrılar iş parçacığından çağrılır; içlerindeki hatalar
    döngüyü durdurmaz."""

    def __init__(self, on_arrive=None, on_leave=None, on_return=None,
                 leave_after=120, arrive_gap=300, interval=1.0, source=None, clock=time.monotonic):
        self.on_arrive, self.on_leave, self.on_return = on_arrive, on_leave, on_return
        self.leave_after, self.arrive_gap, self.interval = leave_after, arrive_gap, interval
        self.source, self.clock = source, clock
        self.available = False
        self.faces = 0
        self._cap = self._det = self._rec = self._thread = self._err = self._collect = None
        self._last_frame = None  # (zaman, BGR kare): FRIDAY kameradan bakmak isteyince ikinci kamera açılmaz
        self._known = {}  # pid -> normalize öznitelikler (sahip "owner" dahil)
        self._lock = threading.Lock()  # _known, _seen ve _collect başka iş parçacıklarından da kullanılır
        self._stop = threading.Event()
        self._need_reset = threading.Event()
        self._backend_idx = 0
        self._corrupt_logged = False
        self._reset()

    def _reset(self):
        self._last_owner = self._last_face = self._absent_since = None
        self._seen = {}  # pid -> son tanınma zamanı
        self._left = self._stranger = False
        self._retry_at = float("-inf")

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._reset()
        self._det = None  # modeller ve kayıt yeniden yüklensin (yeniden kayıttan sonra stop/start yeter)
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="face-watcher", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=self.interval + 5)
        self.available = False

    def reset_camera(self):
        """Kamerayı sonraki adımda güvenli biçimde sıfırlar ve farklı sürücü arka ucu dener."""
        self._last_frame = None
        self._retry_at = float("-inf")
        self._need_reset.set()

    def owner_recent(self, seconds=20) -> bool:
        return self._last_owner is not None and self.clock() - self._last_owner <= seconds

    def someone_recent(self, seconds=20) -> bool:
        return self._last_face is not None and self.clock() - self._last_face <= seconds

    def people_recent(self, seconds=20) -> set:
        """Son `seconds` sn'de tanınan kişiler (sahip "owner" dahil)."""
        now = self.clock()
        with self._lock:
            return {p for p, t in self._seen.items() if now - t <= seconds}

    def snapshot(self, max_age=5):
        """Kameradan son kare (BGR kopya); kamera yoksa ya da kare `max_age` sn'den eskiyse None."""
        last = self._last_frame
        if last is None or self.clock() - last[0] > max_age:
            return None
        return last[1].copy()

    def stranger_only(self) -> bool:
        """Kadrajda yüz var ama hiçbiri tanınmıyor (ne sahip ne misafir)."""
        return self._stranger

    def reload_people(self):
        """Sahibi ve misafirleri diskten yeniden yükler (save_person/remove_person sonrası)."""
        known = _load_known()
        with self._lock:
            self._known = known
            self._seen = {p: t for p, t in self._seen.items() if p in known}  # silinen kişi "görüldü" kalmasın

    def capture_new_face(self, samples=15, timeout=30):
        """Tanıtılan yeni kişinin yüz özniteliklerini (samples x 128) izleyicinin kendi karelerinden toplar; ikinci
        kamera açılmaz. Başka iş parçacığından çağrılır, bitene kadar bekler. Örnek yalnızca karede tanınmayan tek
        bir yüz varken alınır (tanıdık kişiler kadrajda kalabilir). Zaman aşımında ya da kamera yoksa None."""
        if not self.available:
            return None
        c = {"n": samples, "feats": [], "last": float("-inf"), "done": threading.Event()}
        with self._lock:
            if self._collect is not None:  # aynı anda iki toplama birbirinin örneklerini karıştırmasın
                return None
            self._collect = c
        try:
            c["done"].wait(timeout)
        finally:
            with self._lock:
                self._collect = None
        return np.vstack(c["feats"]).astype(np.float32) if len(c["feats"]) >= samples else None

    def _sample(self, frame, face, feat):
        """Toplanan yeni yüze örnek ekler: kayıttaki gibi net (skor >= 0.9), yeterince büyük, öncekinden GAP sn sonra."""
        if face[14] < 0.9 or face[2] < frame.shape[1] * 0.15:
            return
        now = self.clock()
        with self._lock:
            c = self._collect
            if c is None or len(c["feats"]) >= c["n"] or now - c["last"] < GAP:
                return
            c["feats"].append(feat.reshape(1, -1))
            c["last"] = now
            if len(c["feats"]) >= c["n"]:
                c["done"].set()

    def _abort_collect(self):
        """Kamera düştü ya da izleyici durdu: bekleyen toplama zaman aşımını beklemeden None dönsün."""
        with self._lock:
            c = self._collect
            if c is not None and len(c["feats"]) < c["n"]:
                c["feats"].clear()
                c["done"].set()

    def _run(self):
        try:
            while not self._stop.is_set():
                self._step()
                # Yeni yüz toplanırken daha sık bakılır: 15 örnek her saniye yerine GAP aralıkla, ~8 sn'de biter
                self._stop.wait(min(self.interval, GAP) if self._collect is not None else self.interval)
        finally:
            if self._cap is not None:
                self._cap.release()
                self._cap = None
            self.available = False
            self._abort_collect()

    def _frame(self):
        if self.source:
            return self.source()
        if self._need_reset.is_set():
            self._need_reset.clear()
            if self._cap is not None:
                self._cap.release()
                self._cap = None
            self._backend_idx = (self._backend_idx + 1) % len(_BACKENDS)
            self._retry_at = float("-inf")
        if self._cap is None:
            if self.clock() < self._retry_at:
                return None
            backend, fourcc = _BACKENDS[self._backend_idx]
            self._cap = _camera(backend, fourcc) if self._backend_idx > 0 else _camera()
        ok, frame = self._cap.read()
        if ok and frame is not None:
            if _is_corrupted(frame):
                self._cap.release()
                self._cap = None
                self._backend_idx = (self._backend_idx + 1) % len(_BACKENDS)
                self._retry_at = self.clock() + 2
                if not self._corrupt_logged:
                    print("  [yüz] bozuk/karıncalı kamera karesi algılandı; kamera sıfırlanıyor.")
                    self._corrupt_logged = True
                return None
            self._corrupt_logged = False
            return frame
        self._cap.release()  # başka uygulama almış ya da kamera kapanmış olabilir
        self._cap = None
        self._retry_at = self.clock() + RETRY
        return None

    def _look(self, frame):
        """Bir kare: (yüz sayısı, tanınan pid'ler kümesi). Yeni yüz toplanıyorsa örneği de buradan alır.
        Testler bunu değiştirir."""
        if self._det is None:
            self._det, self._rec = _models()
            self.reload_people()
        with self._lock:
            known = self._known
        faces = _detect(self._det, frame)
        pids, unknown = set(), []
        for f in faces[:MAX_FACES]:
            feat = _feature(self._rec, frame, f)
            pid = _best(feat, known)
            if pid:
                pids.add(pid)
            else:
                unknown.append((f, feat))
        # Tanınmayan tek yüz kesin olarak yeni kişidir; fazlası tanınmadıysa kimin kim olduğu belirsiz
        if self._collect is not None and len(unknown) == 1 and len(faces) <= MAX_FACES:
            self._sample(frame, *unknown[0])
        return len(faces), pids

    def _fire(self, callback, *args):
        if callback:
            try:
                callback(*args)
            except Exception as e:
                print(f"  [yüz] geri çağrı hatası: {e}")

    def _step(self):
        now = self.clock()
        try:
            frame = self._frame()
            if frame is not None:
                self._last_frame = (now, frame)
            seen = None if frame is None else self._look(frame)
        except Exception as e:
            seen = None
            if str(e) != self._err:
                print(f"  [yüz] {e}")
            self._err = str(e)
        self.available = seen is not None
        if seen is None:
            self._absent_since, self._stranger = None, False  # görüntü yokken yokluk sayılmaz
            self._abort_collect()
            return
        faces, pids = seen
        self.faces = faces  # son karedeki yüz sayısı (ses profili sadece sahip kadrajda yalnızken öğrenir)
        self._stranger = faces > 0 and not pids
        if not faces:
            if self._absent_since is None:
                self._absent_since = now
            if not self._left and now - self._absent_since >= self.leave_after:
                self._left = True
                self._fire(self.on_leave)
            return
        self._last_face, self._absent_since = now, None
        with self._lock:
            for p in pids:
                self._seen[p] = now
        if self._left:
            self._left = False
            self._fire(self.on_return)
        if OWNER in pids:
            last, self._last_owner = self._last_owner, now
            if last is None or now - last >= self.arrive_gap:
                self._fire(self.on_arrive, last is None)


def gate_ok(watcher) -> bool:
    """Sesli komut kabul edilsin mi? Tanıdık biri (sahip ya da misafir) son 20 sn'de göründüyse evet. Kamera yoksa ya da
    okunamıyorsa açık kalır ki kullanıcı dışarıda kalmasın."""
    return watcher is None or not watcher.available or bool(watcher.people_recent(20))


if __name__ == "__main__":
    if "--kaydet" not in sys.argv:
        sys.exit("Kullanım: python face.py --kaydet")
    sys.exit(0 if enroll() else 1)
