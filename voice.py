"""FRIDAY ses modülü: mikrofon -> yazı (faster-whisper), yazı -> ses (piper)."""
import contextlib
import math
import os
import queue
import re
import threading
import time
from pathlib import Path

import address
import endpoint
import perf

import numpy as np
import sounddevice as sd

RATE = 16000                 # whisper 16 kHz mono ister
# "small" + HINT işlemcide ~2.5 sn. "large-v3-turbo" daha doğru ama işlemcide ~9 sn (indirildi, hazır).
# Kodu değiştirmeden seçmek için: FRIDAY_WHISPER=large-v3-turbo (ortam değişkeni); varsayılan "small".
WHISPER_MODEL = os.environ.get("FRIDAY_WHISPER", "small")
# Yazıya dökmede işlemci iş parçacığı. 0: kütüphanenin varsayılanı (4). Bu bilgisayarda en hızlısını ölçmek için:
# python measure_voice.py
STT_THREADS = int(os.environ.get("FRIDAY_STT_THREADS", "0") or 0)
# Whisper'a sık geçen kelimeleri önceden vermek bunları doğru yazmasını sağlar
import calls  # noqa: E402
_OWNER = "".join(w + ", " for w in calls.owner_name().split()[:1])  # kurulumda yazılan sahip adı
HINT = f"Friday, Efendim, {_OWNER}Spotify, YouTube, Chrome, Ubuntu, WSL, terminal, Python, komut, şarkı, aç, kapat."
# Belirsiz seste Whisper'ın uydurduğu bilinen kalıp cümleler (YouTube altyazılarından)
HALLUCINATIONS = (
    "sonraki videoda", "izlediğiniz için", "abone ol", "altyazı", "teşekkür ederim.",
    "beğenmeyi unutmayın", "videoyu beğen", "kanala abone", "subscribe", "teşekkürler.",
)
OVERHEAR_FILLERS = frozenset({
    "evet", "hayır", "tamam", "peki", "olur", "allah", "allah'ım", "bismillah",
    "bismillahirrahmanirrahim", "selamünaleyküm", "afiyet olsun", "güzel", "hı", "hıı", "aaa", "ya",
    "ııı", "eee", "hmm",
})
_NOISE_FOLD = str.maketrans("çğıöşüâîû", "cgiosuaiu")


def _tr_lower(text: str) -> str:
    return (text or "").replace("İ", "i").replace("I", "ı").lower().replace("\u0307", "")


def _fold_noise(text: str) -> str:
    return _tr_lower(text).replace("'", "").replace("’", "").translate(_NOISE_FOLD)


def is_overhear_noise(text: str) -> bool:
    """TV/YouTube altyazı klişeleri, tekrar döngüleri, URL veya tek kelimelik gürültüyü ayıklar."""
    raw = " ".join((text or "").split())
    if not (2 <= len(raw) < 200):
        return True
    low = _tr_lower(raw)
    if "http://" in low or "https://" in low or "www." in low:
        return True
    if any(h in low for h in HALLUCINATIONS):
        return True
    folded = _fold_noise(low)
    words = re.findall(r"[a-z0-9]+", folded)
    if not words:
        return True
    stripped = " ".join(words)
    folded_fillers = {_fold_noise(f) for f in OVERHEAR_FILLERS}
    if stripped in folded_fillers or low.strip(" .,!?") in OVERHEAR_FILLERS or all(w in folded_fillers for w in words):
        return True
    if re.search(r"\b(\w+(?:\s+\w+){0,2})(?:\s+\1){2,}\b", stripped):
        return True
    return False
VOICE_PATH = Path(__file__).parent / "voices" / "tr_TR-dfki-medium.onnx"
SILENCE_SEC = 1.0            # konuşma bittikten sonra bu kadar sessizlikte kayıt durur (söz bitmiş görünüyorsa daha erken)
# Söz bitince mikrofonu erken kapat, yazıya dökmeye mikrofon açıkken başla (endpoint.py). 0: eski davranış.
FAST_END = os.environ.get("FRIDAY_FAST_END", "1") != "0"
MAX_SEC = 30
SPEECH_SPEED = 0.7           # piper length_scale: 1.0 normal, küçüldükçe daha hızlı konuşur
WAIT_SEC = 8                 # bu sürede konuşma başlamazsa vazgeçilir

_whisper = None
_piper = None
_load_lock = threading.Lock()  # warm_up arka planda yüklerken ilk konuşma gelirse model iki kez yüklenmesin


def _no_ui(event):
    pass


# Arayüz açıkken friday.py bunu ui.emit ile değiştirir: konuşma durumu ve ses seviyesi olayları. Arayüz yokken seviye
# hiç hesaplanmaz.
UI_EMIT = _no_ui
LEVEL_HZ = 20  # arayüzdeki dalga için saniyede kaç seviye


def level(rms):
    """RMS (tam ölçeğin oranı, 0-1) -> 0-1 görsel seviye. Desibelle: kulak gibi, kısık heceler de görünsün
    (-50 dB ve altı 0, -5 dB ve üstü 1)."""
    return min(1.0, max(0.0, (20 * math.log10(rms + 1e-9) + 50) / 45))


def levels(audio, rate, hz=LEVEL_HZ):
    """Çalınacak sesin her 1/hz sn'lik diliminin seviyesi; hızlı yükselir, yavaş düşer (dalga titremesin)."""
    n = max(1, int(rate) // hz)
    out, smooth = [], 0.0
    for i in range(0, len(audio), n):
        v = level(_rms(audio[i:i + n]) / 32768)
        smooth = v if v > smooth else 0.6 * smooth + 0.4 * v
        out.append(round(smooth, 3))
    return out


def _load_whisper():
    global _whisper
    with _load_lock:
        if _whisper is None:
            from faster_whisper import WhisperModel
            # Ekran kartı FRIDAY'in beynine ayrıldığı için işlemcide çalışır
            try:
                _whisper = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8", cpu_threads=STT_THREADS)
            except Exception as e:  # FRIDAY_WHISPER yanlış yazılmış / model indirilemedi: ilk "Friday"da çökmesin
                if WHISPER_MODEL == "small":
                    raise
                print(f"  (UYARI: FRIDAY_WHISPER={WHISPER_MODEL!r} yüklenemedi: {e}; 'small' modeli kullanılıyor)",
                      flush=True)
                _whisper = WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=STT_THREADS)
    return _whisper


def _load_piper():
    global _piper
    with _load_lock:
        if _piper is None:
            from piper import PiperVoice
            _piper = PiperVoice.load(VOICE_PATH)
    return _piper


def warm_up(background=False):
    """Modelleri baştan yükler, ilk konuşmada beklemek olmasın.
    background=True: yükleme (~10 sn) beyin açılırken paralel sürer; erken gelen konuşma kilitte bekler."""
    if background:
        threading.Thread(target=warm_up, daemon=True).start()
        return
    for name, loader in (("piper", _load_piper), ("whisper", _load_whisper)):
        try:
            loader()
            if name == "piper":
                _FIXED["Efendim?"] = _synth("Efendim?")
            else:
                endpoint.speech_at_end(np.zeros(RATE, np.int16), 1600)  # ilk sözde VAD yüklenmesini bekletme
        except Exception as e:
            print(f"  (ön yükleme atlandı — {name}: {type(e).__name__}: {e})", flush=True)


def _rms(block):
    arr = np.asarray(block, dtype=np.float32)
    if arr.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(arr ** 2)))


_own_level = None  # son konuşan kullanıcının ses seviyesi (RMS)
_noise = None  # uyandırma modunda kalıcı ortam gürültüsü tahmini (sessiz anlarda yavaşça güncellenir)


ECHO_BLOCKS = 3  # FRIDAY sustuktan sonraki 0,3 sn: hoparlörün kuyruğu (Bluetooth gecikmesi) söz sanılmasın


def _ambient(blocks):
    """Dinlemenin ilk blokları -> (gürültü, kullanıcı şimdiden konuşuyor mu). Hemen konuşmaya başlayanın sesi gürültü
    sayılmaz: eskiden eşik sözün kendisinin 3 katına çıkıyor, ilk yarım saniye de atıldığından cümle duyulmuyordu."""
    rms = [_rms(b) for b in blocks]
    # Odadaki televizyon kullanıcı sayılmasın: onun bilinen seviyesine yakın olmalı (hiç duyulmadıysa belirgin yüksek)
    if max(rms) < (max(300, _own_level * 0.35) if _own_level else 800):
        return float(np.mean(rms)), False
    if max(rms) > min(rms) * 6:  # sessizlikte başlayıp yükseldi
        return (_noise if _noise is not None else min(rms)), True
    if endpoint.speech_at_end(np.concatenate(blocks), len(blocks[0])):  # baştan sona ses: söz mü, ortam mı?
        return (_noise if _noise is not None else 100.0), True
    return float(np.mean(rms)), False


def record(wait_sec=WAIT_SEC, max_sec=MAX_SEC, adaptive=False, stop=None, meter=False, ahead=None, clock=None):
    """Konuşma başlayana kadar bekler, susunca durur. int16 numpy dizisi döner (boşsa None).
    wait_sec=None: konuşma başlayana kadar sonsuza dek bekler. adaptive: gürültü her seferinde baştan ölçülmez
    (ölçüm anında konuşulursa eşik yükselip ses hiç duyulmuyordu), sessiz anlarda yavaşça güncellenir.
    stop(): True dönerse beklemeyi bırakır (tepsiden duraklatma). meter: mikrofon seviyesi arayüze gider (sadece
    gerçekten dinlerken; "Friday" beklerken sürekli olay üretmesin). ahead (endpoint.Ahead): sessizlik başlayınca
    yazıya dökmeye mikrofon açıkken başlar ve sözün bittiğine o karar verir; konuşma sürerse yazım atılır.
    clock (endpoint.Clock): sözün son duyulduğu an."""
    global _noise, _own_level
    block = int(RATE * 0.1)  # 100 ms
    chunks, speaking, silent, waited = [], False, 0.0, 0.0
    preroll = []  # konuşma algılanmadan önceki son 0.5 sn, ilk hece kesilmesin
    ear, run = (endpoint.Voice() if FAST_END else None), 0  # run: art arda kaç sesli blok
    early, spoken = False, 0  # early: söz ilk yarım saniyede başladı; spoken: sesli blok sayısı
    with sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=block) as stream:
        if adaptive and _noise is not None:
            noise = _noise
        elif FAST_END:
            echo = ECHO_BLOCKS if time.monotonic() - _speaking[1] < 0.5 else 0
            preroll = [stream.read(block)[0][:, 0].copy() for _ in range(5)][echo:]
            noise, speaking = _ambient(preroll)
            early = speaking
            if speaking:
                chunks = list(preroll)
        else:
            noise = np.mean([_rms(stream.read(block)[0]) for _ in range(5)])  # ortam gürültüsü ölçümü
        threshold = max(noise * 3, 300)
        while True:
            data = stream.read(block)[0][:, 0]
            rms = _rms(data)
            loud = rms > threshold
            if UI_EMIT is not _no_ui:
                lv = round(level(rms / 32768), 3)
                if meter:
                    UI_EMIT({"type": "level", "value": lv})
                # HUD mikrofon göstergesi: ortam sesi de akar; listening=True iken (FRIDAY dinliyor) beyaz çizilir
                UI_EMIT({"type": "mic_level", "level": lv,
                         "listening": bool(meter) and not (ahead is not None and ahead.f is not None)})
            if not speaking:
                waited += 0.1
                preroll = (preroll + [data])[-5:]
                if loud:
                    speaking = True
                    chunks.extend(preroll)
                    if clock:
                        clock.spoke()
                elif wait_sec is not None and waited > wait_sec:
                    return None
                elif stop is not None and stop():
                    return None
                elif adaptive:
                    noise = 0.98 * noise + 0.02 * rms
                    _noise, threshold = noise, max(noise * 3, 300)
                continue
            if stop is not None and stop():
                if ahead is not None:
                    ahead.cancel()
                return None
            chunks.append(data)
            if ear is not None:
                was = ear.trusted
                loud = ear.voiced(np.concatenate(chunks[-int(endpoint.VAD_TAIL * 10):]), rms, threshold, block)
                # Tek blokluk tık/öksürük söze dönüldü sayılmaz; ama o blok sırasında kayıt da bitirilmez
                run = run + 1 if loud else 0
                spoken += int(loud)
                need = endpoint.RESUME_BLOCKS if was and silent > 0 else 1
            else:
                run, need = int(loud), 1
            if run >= need:
                silent = 0.0
                if clock:
                    clock.spoke()
                if ahead is not None:
                    ahead.resumed()
            else:
                silent += 0.1
            if len(chunks) * 0.1 >= max_sec:
                if ahead is not None and run:
                    ahead.resumed()  # söz sürerken süre doldu: yarım yazım kullanılmasın
                break
            if run:
                continue
            if early and spoken < 2 and silent >= 0.3:  # söz değil, yankı ya da tık: beklemeye dön
                speaking = early = False
                chunks, silent, ear = [], 0.0, endpoint.Voice()
                continue
            if ahead is not None:
                if ahead.step(lambda: np.concatenate(chunks), round(silent, 1)):
                    break
            elif silent >= SILENCE_SEC:
                break
    if ear is not None and ear.trusted and not (adaptive and ahead is not None and ahead.f is None):
        _own_level = endpoint.level_of(ear.levels)  # uyandırmada yalnız "Friday" denen söz sayılır, TV değil
    if adaptive and ear is not None and not ear.trusted and endpoint._vad:
        # Duyulan şey konuşma değildi (müzik, fan): ortam sayılsın, yoksa eşik hiç yükselmez ve mikrofon hep 'dolu' kalır
        _noise = min(500.0, max(noise, float(np.median([_rms(c) for c in chunks]))))
    return np.concatenate(chunks)


# "Friday" (Türkçe ağızla "fraydey") — tiny Whisper'ın yazabileceği biçimler
WAKE = re.compile(r"\b([fp]h?[rl][aeıiy]{1,3}\s*-?\s*d[aeıi]y?|f[ıi]r[ae]y\s*-?\s*d[aeıi]y?|fire\s*day|"
                  r"fr[ae]d+[iy]e?)\b[\s,.!?]*", re.I)
_tiny = None
PAUSED = threading.Event()
SILENT = threading.Event()  # başka kullanıcı bilgisayardayken: FRIDAY hiç ses çıkarmaz (winsession)
# Arayüzden başlatılan tur (yazı ya da mikrofon) sürerken uyandırma döngüsü dinlemez: o arada duyduğu ses arayüz
# turunun sözü (ya da FRIDAY'in cevabı) olur, "Friday ..." aynı komut iki kez işlenirdi. [süren tur sayısı, kaç kez]
_held = [0, 0]

# --- Dinleyip düşünme (overhear): sahibin kendi kendine söylediklerini tesadüfen duyup saklama -----------------
# Uyandırma kelimesi geçmeyen ortam sesi normalde atılır; açıkken sadece SAHİP tek başınayken söyledikleri saklanır,
# idle.py sonradan düşünür. Gizlilik: FRIDAY_OVERHEAR=0 tamamen kapatır; misafir/yabancı sesi ya da FRIDAY'in kendi
# konuşması asla saklanmaz; DB işleri friday.py'de (voice.py DB bilmez).
OVERHEAR = os.environ.get("FRIDAY_OVERHEAR", "1") != "0"
ON_OVERHEAR = None     # friday.py bağlar: fn(text, ts) snippet'i kalıcı olarak yazar
GUEST_PRESENT = None   # friday.py bağlar: fn() -> bool, kadrajda sahip dışında biri (misafir/yabancı) varsa True
OWNER_FACE_OK = None   # friday.py bağlar: fn() -> bool, kamera açıkken sahibin yüzü son anlarda görüldü mü (yoksa True)
MIN_OVERHEAR_SEC = 1.5
PRESYNTH = os.environ.get("FRIDAY_PRESYNTH", "1") != "0"  # sıradaki cümleyi önceden seslendir
_speaking = [False, 0.0]  # [FRIDAY şu an konuşuyor mu, son konuşma bitiş anı]: kendi TTS'ini overhear etmesin


def set_overhear(on):
    """Arayüz düğmesi: dinleyip düşünmeyi açar/kapatır, yeni durumu döndürür."""
    global OVERHEAR
    OVERHEAR = bool(on)
    return OVERHEAR


@contextlib.contextmanager
def held():
    """Bu blok boyunca wait_for_wake mikrofonu dinlemez; blok sürerken yaptığı kayıt atılır."""
    _held[0] += 1
    _held[1] += 1
    try:
        yield
    finally:
        _held[0] -= 1


def _transcribe(model, audio, prompt, beam=1):
    if audio is None or len(audio) == 0:
        return ""
    if isinstance(audio, (bytes, bytearray, memoryview)):
        raw = bytes(audio)
        n = len(raw) - (len(raw) % 2)
        if n <= 0:
            return ""
        audio = np.frombuffer(raw[:n], dtype=np.int16)
    arr = np.asarray(audio, dtype=np.float32) / 32768
    if arr.size == 0:
        return ""
    segments, _ = model.transcribe(arr, language="tr", initial_prompt=prompt,
                                   beam_size=beam, condition_on_previous_text=False)
    return " ".join(s.text.strip() for s in segments).strip()


# --- Konuşmacı doğrulama: sadece kayıtlı seslere (sahip ve tanıttığı misafirler) cevap ver -------------------
SPEAKER_MODEL = Path(__file__).parent / "voices" / "speaker_resnet34.onnx"
PROFILE = Path(__file__).parent / "voices" / "sahip.npy"  # sahibin profili; misafirlerinki yanında: voices/<pid>.npy
OWNER_MIN = 0.45  # kosinüs benzerliği eşiği (herkes için); kayıtta ölçülen kendi-benzerliğe göre ayarlanır
# Sahip olarak kabul için owner skoru en yakın DİĞER profilden (misafirler) en az bu kadar fazla olmalı: ev halkının
# sesi (sahibe de benzeyen) sahip sanılmasın. 0 verilirse pay aranmaz.
OWNER_MARGIN = float(os.environ.get("FRIDAY_OWNER_MARGIN", "0.06"))
_extractor = None
last_speaker = None  # son doğrulanan konuşmayı yapanın pid'i; doğrulama kapalıysa ya da profil yoksa None
# Son _identify sahibi yalnızca pay yüzünden reddettiyse (owner en iyi eşleşme ama misafir de çok yakın):
# (en yakın misafir pid'i, aradaki fark). Her _identify çağrısında sıfırlanır; sıradan "tanımadığım ses" için None.
last_reject = None


def _embed(audio):
    global _extractor
    import sherpa_onnx
    if _extractor is None:
        _extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(SPEAKER_MODEL), num_threads=2))
    s = _extractor.create_stream()
    s.accept_waveform(sample_rate=RATE, waveform=np.asarray(audio, dtype=np.float32) / 32768)
    s.input_finished()
    e = np.array(_extractor.compute(s), dtype=np.float32)
    if not np.isfinite(e).all():
        raise ValueError("geçersiz ses izi (sonlu olmayan değer)")
    norm = float(np.linalg.norm(e))
    if not math.isfinite(norm) or norm <= 1e-9:
        raise ValueError("geçersiz ses izi (sıfır norm)")
    return e / norm


def profile_path(pid):
    """Kişinin ses profili: sahip ("owner") voices/sahip.npy, misafir voices/<pid>.npy. Kimlik dosya adı olur: sadece
    harf/rakam/_/- olabilir ve sahibin dosyalarıyla (sahip, sahip_bank) çakışamaz."""
    if pid == "owner":
        return PROFILE
    path = PROFILE.parent / f"{pid}.npy"
    if not (isinstance(pid, str) and re.fullmatch(r"[\w-]+", pid)) or path in (PROFILE, BANK):
        raise ValueError(f"geçersiz kişi kimliği: {pid!r}")
    return path


def _profiles(dim=None):
    """pid -> ses izi: voices/ içindeki misafir profilleri ve sahip. Banka ve okunamayan dosyalar atlanır."""
    paths = {p.stem: p for p in PROFILE.parent.glob("*.npy") if p not in (PROFILE, BANK)}
    paths["owner"] = PROFILE
    out = {}
    for pid, path in paths.items():
        try:
            emb = np.load(path)
        except Exception:  # yok ya da bozuk
            continue
        if isinstance(emb, np.ndarray) and emb.ndim == 1 and emb.size > 0 and np.isfinite(emb).all():
            if dim is not None and emb.shape[0] != dim:
                continue
            out[pid] = emb
    if dim is None and "owner" in out:
        owner_dim = out["owner"].shape[0]
        out = {p: e for p, e in out.items() if e.shape[0] == owner_dim}
    return out


def _identify(audio):
    """(pid, benzerlik, ses izi). Ses izi bir kez hesaplanır; doğrulama ve öğrenme aynısını kullanır.
    Sahip kabulü ayrıca pay (OWNER_MARGIN) ister: owner skoru en yakın misafir profilini bu kadar geçmiyorsa ses sahip
    sayılmaz (None, owner skoru döner) — başkasına da benzeyen bir ses sahip yetkisi almasın. Pay yüzünden ret last_reject'e
    yazılır (güvenlik davranışı aynı; yalnızca kullanıcıya nedeni gösterilsin diye)."""
    global last_reject
    last_reject = None
    if audio is None or len(audio) < RATE * 0.5:
        return None, None, None
    profiles = _profiles()
    if not profiles:
        return None, None, None
    try:
        emb = np.asarray(_embed(audio), dtype=np.float64)
    except Exception:
        return None, None, None
    if emb.ndim != 1 or emb.size == 0 or not np.isfinite(emb).all():
        return None, None, None
    norm = float(np.linalg.norm(emb))
    if not math.isfinite(norm) or norm <= 1e-9:
        return None, None, None
    valid_profiles = {p: e for p, e in profiles.items() if e.shape == emb.shape and np.isfinite(e).all()}
    if not valid_profiles:
        return None, None, None
    scores = {}
    for p, e in valid_profiles.items():
        s = float(np.dot(emb, e))
        if math.isfinite(s):
            scores[p] = s
    if not scores:
        return None, None, None
    pid, score = max(scores.items(), key=lambda ps: ps[1])
    if not math.isfinite(score) or score < OWNER_MIN:
        return None, score, emb
    if pid == "owner":
        others = [s for p, s in scores.items() if p != "owner"]
        if others and score - max(others) < OWNER_MARGIN:  # misafire de bu kadar benziyor: sahip sayma
            near = max((p for p in scores if p != "owner"), key=lambda p: scores[p])
            last_reject = (near, score - scores[near])
            return None, score, emb
    return pid, score, emb


def identify(audio):
    """Konuşan kim? Eşiği (OWNER_MIN) geçen en benzer profil: (pid, benzerlik). Hiçbiri geçmezse (None, en iyi
    benzerlik); hiç profil yoksa ya da ses çok kısaysa (None, None)."""
    return _identify(audio)[:2]


def reject_hint(score, wake=False):
    """Reddedilen ses için kullanıcıya gösterilecek açıklama (listen/wait_for_wake yazdırır)."""
    if last_reject:
        near, gap = last_reject
        return (f"  (ses sahibe ve {near}'e benziyor, sahip sayılmadı — fark {gap:.2f} < {OWNER_MARGIN:.2f}; "
                f"FRIDAY_OWNER_MARGIN ile ayarlanır)")
    if wake:
        return f"  (tanımadığım bir ses 'Friday' dedi, yok sayıldı — benzerlik {score:.2f})"
    return f"  (tanımadığım ses, yok sayıldı — benzerlik {score:.2f})"


_overhear_q = queue.Queue(maxsize=2)  # (ses, duyulma anı); doluysa yeni söz atılır
_overhear_worker = [None]
_overhear_start = threading.Lock()


def _overhear_allowed():
    """Dinleyip düşünme kapıları (yakalama başında VE saklamadan hemen önce bakılır): açık, bağlı, duraklatılmamış,
    FRIDAY konuşmuyor, kadrajda misafir/yabancı yok ve (kamera açıksa) sahibin yüzü görünüyor."""
    if not OVERHEAR or ON_OVERHEAR is None or PAUSED.is_set():
        return False
    if _speaking[0] or time.monotonic() - _speaking[1] < 1.0:  # kendi TTS'ini duyup saklamasın
        return False
    if GUEST_PRESENT is not None and GUEST_PRESENT():
        return False
    if OWNER_FACE_OK is not None and not OWNER_FACE_OK():  # kamera açıkken sahip görünmüyorsa (ev halkı olabilir) sakla-ma
        return False
    return True


def _overhear(audio, heard):
    """wait_for_wake'te uyandırma kelimesi GEÇMEYEN ortam sesi için: dinleyip düşünme açıksa, duraklatılmamışsa,
    kadrajda misafir/yabancı yoksa, (kamera açıksa) sahibin yüzü görünüyorsa ve ses SAHİBE doğrulanırsa (pid=='owner',
    skor>=OWNER_MIN pay dahil, en az MIN_OVERHEAR_SEC) sesi arka plan işçisine verir. Ön süzgeçler ucuz tiny metniyle
    yapılır; saklanan metin ise işçide doğru modelle (beam 5) yeniden yazılandır (tiny Türkçede çok hatalı). Yavaş
    yeniden yazım uyandırma döngüsünü sağır etmesin diye burada yapılmaz; kuyruk doluysa söz atılır, döngü asla
    beklemez. Misafir/yabancı sesi, FRIDAY'in kendi konuşması ve anlamsız/uydurma metin asla saklanmaz.
    last_speaker'a dokunmaz, profili öğretmez."""
    if not _overhear_allowed():
        return
    if audio is None or len(audio) < RATE * MIN_OVERHEAR_SEC:
        return
    text = (heard or "").strip()
    if is_overhear_noise(text):
        return
    pid, score, _ = _identify(audio)  # mevcut konuşmacı doğrulaması (pay ve eşik dahil)
    if pid != "owner" or score is None or score < OWNER_MIN:
        return
    with _overhear_start:  # işçi ilk kullanımda tembelce başlar
        if _overhear_worker[0] is None:
            _overhear_worker[0] = threading.Thread(target=_overhear_loop, name="friday-overhear", daemon=True)
            _overhear_worker[0].start()
    try:
        _overhear_q.put_nowait((audio, time.time()))  # söz ŞİMDİ duyuldu: zaman damgası işçi bitirince değil burada
    except queue.Full:
        pass


def _overhear_job(audio, ts):
    """İşçinin işi: sahibe doğrulanmış sesi doğru modelle yazar, süzer, kapıları YENİDEN denetleyip saklar."""
    if _held[0] or PAUSED.is_set():  # arayüz turu mikrofonu tutuyor / duraklatıldı: modeli meşgul etme
        return
    try:
        text = _transcribe(_load_whisper(), audio, HINT, beam=5).strip()
    except Exception as e:  # bozuk model görünür olsun ama işçi ölmesin
        print(f"  (dinleyip düşünme: yeniden yazım başarısız, söz atıldı — {type(e).__name__}: {e})", flush=True)
        return
    if is_overhear_noise(text) or WAKE.search(text):
        return
    if not _overhear_allowed():  # saniyeler geçti: sahip kapatmış, misafir girmiş ya da sahip kadrajdan çıkmış olabilir
        return
    ON_OVERHEAR(text, ts)


def _overhear_loop():
    while True:
        audio, ts = _overhear_q.get()
        try:
            _overhear_job(audio, ts)
        except Exception as e:  # ON_OVERHEAR (DB) hatası dahil: işçi asla ölmez
            print(f"  (dinleyip düşünme: söz saklanamadı — {type(e).__name__}: {e})", flush=True)
        finally:
            _overhear_q.task_done()


def _overhear_drain():
    """Kuyruktaki ve süren tüm işler bitene kadar bekler (testler için; üretimde kullanılmaz)."""
    _overhear_q.join()


def _learn_if_owner(pid, emb, audio):
    # Sadece sahip olarak tanınan ses öğrenilir: sahibe de benzeyen bir misafirin sesi sahibin bankasına girmesin
    if pid == "owner" and len(audio) >= RATE * 1.5 and LEARN_OK and LEARN_OK():
        learn(emb)


def owner_score(audio):
    """Sesin kayıtlı sahibe benzerliği (0-1). Profil yoksa None (doğrulama kapalı)."""
    if not PROFILE.exists() or audio is None or len(audio) < RATE * 0.5:
        return None
    pid, _, emb = _identify(audio)
    if emb is None:
        return None
    owner_emb = np.load(PROFILE)
    if owner_emb.shape != emb.shape or not np.isfinite(owner_emb).all():
        return None
    score = float(np.dot(emb, owner_emb))  # öğrenme profili değiştirmeden önce
    if not math.isfinite(score):
        return None
    _learn_if_owner(pid, emb, audio)
    return score


def _verify(audio):
    """listen/wait_for_wake doğrulaması: konuşanı last_speaker'a yazar, sahipse profili öğretir. (pid, benzerlik)
    döner; sahibin profili yoksa benzerlik None (eskisi gibi doğrulama kapalı): misafir profilleri sahibi dışarıda
    bırakmasın."""
    global last_speaker
    pid, score, emb = _identify(audio)
    last_speaker = pid
    _learn_if_owner(pid, emb, audio)
    return pid, (score if PROFILE.exists() else None)


# --- Kullandıkça öğrenme: kamera sahibi yalnız görürken kabul edilen konuşmalar profile eklenir --------------
BANK = PROFILE.with_name("sahip_bank.npy")  # sadece ses izleri (192 sayı), ses kaydı değil
BASE_N, BANK_MAX = 6, 60  # ilk kayıt 6 örnek ağırlığında hep kalır: profil yavaş yavaş kayıp başkasına dönüşemez
# Yeni örnek ancak DEĞİŞMEZ TEMELE (bankanın ilk BASE_N örneğinin ortalaması) bu kadar benziyorsa öğrenilir. Kaymış
# olabilen güncel ortalamaya değil temele bakılır: ev halkının sesi profili yavaşça kendine çekemesin.
LEARN_MIN = float(os.environ.get("FRIDAY_LEARN_MIN", "0.55"))
LEARN_OK = None  # friday.py ayarlar: kamera sahibi son saniyelerde tek başına gördü mü
_last_learn = [0.0]


def learn(emb, now=None):
    """Yeni ses izini bankaya ekler ve profili yeniden hesaplar (dakikada en fazla bir kez). Örnek, değişmez temele
    LEARN_MIN'den az benziyorsa öğrenilmez (profil başkasının sesine kaymasın); temel hep aynı kalır."""
    now = time.monotonic() if now is None else now
    if now - _last_learn[0] < 60:
        return False
    bank = np.load(BANK) if BANK.exists() else np.repeat(np.load(PROFILE)[None], BASE_N, axis=0)
    base = bank[:BASE_N].mean(axis=0)
    base = base / np.linalg.norm(base)
    if float(np.dot(emb, base)) < LEARN_MIN:  # temele uzak ses profili kaydırmasın
        return False
    _last_learn[0] = now
    bank = np.vstack([bank[:BASE_N], bank[BASE_N:], emb[None]])
    bank = np.vstack([bank[:BASE_N], bank[BASE_N:][-(BANK_MAX - BASE_N):]])
    mean = bank.mean(axis=0)
    np.save(BANK, bank)
    np.save(PROFILE, mean / np.linalg.norm(mean))
    return True


LINES = ["Friday, bugün hava nasıl olacak?", "Spotify'da sıradaki şarkıya geç.", "Yarın saat dokuzda beni uyandır.",
         "Ekranımda ne var, bir bak.", "Bilgisayarın sesini biraz kıs.", "Friday, haberlerde neler var?"]


def enroll(n=6):
    """Sahibin sesini kaydeder: n kısa cümle okutur, ortalama ses izini voices/sahip.npy'ye yazar."""
    embs = []
    for line in LINES[:n]:
        input(f"\nEnter'a bas ve şunu oku: «{line}»")
        audio = record()
        if audio is None:
            print("Ses duyulmadı, bu cümleyi atlıyorum.")
            continue
        embs.append(_embed(audio))
        print("  alındı")
    if len(embs) < 3:
        print("Yeterli kayıt yok, profil kaydedilmedi.")
        return
    mean = np.mean(embs, axis=0)
    mean /= np.linalg.norm(mean)
    PROFILE.parent.mkdir(exist_ok=True)
    np.save(PROFILE, mean)
    BANK.unlink(missing_ok=True)  # yeni kayıt yeni temel: eski öğrenilmiş örnekler onu geri çekmesin
    self_sim = [float(np.dot(e, mean)) for e in embs]
    print(f"Ses profili kaydedildi. Kendi seslerinin benzerliği: en düşük {min(self_sim):.2f}, "
          f"ortalama {np.mean(self_sim):.2f} (eşik {OWNER_MIN}).")


def enroll_person(pid, say, n=5):
    """Tanıtılan kişinin ses profilini asistanın içinden kaydeder (input() yok): en çok len(LINES) cümleyi say() ile
    okutur, ortalama ses izini profile_path(pid)'e yazar. Sahibin profiline ve bankasına dokunmaz.
    (başarılı mı, kendi seslerine en düşük benzerlik) döner; 3'ten az kayıt alınırsa (False, None)."""
    path = profile_path(pid)
    if path == PROFILE:
        raise ValueError("sahibin ses profili enroll() ile kaydedilir: python voice.py --kaydet")
    embs = []
    for line in LINES[:n]:
        say(f"Lütfen şu cümleyi okuyun: {line}")
        audio = record()
        if audio is None or len(audio) < RATE * 0.5:
            print("  (ses duyulmadı, bu cümle atlandı)", flush=True)
            continue
        embs.append(_embed(audio))
    if len(embs) < 3:
        return False, None
    mean = np.mean(embs, axis=0)
    mean /= np.linalg.norm(mean)
    path.parent.mkdir(parents=True, exist_ok=True)
    np.save(path, mean)
    return True, min(float(np.dot(e, mean)) for e in embs)


def remove_profile(pid):
    """Misafirin ses profilini siler; yoksa False. Sahibinki asla silinmez."""
    try:
        path = profile_path(pid)
    except ValueError:
        return False
    if path == PROFILE or not path.is_file():
        return False
    path.unlink()
    return True


def load_tiny():
    global _tiny
    if _tiny is None:
        from faster_whisper import WhisperModel
        _tiny = WhisperModel("tiny", device="cpu", compute_type="int8", cpu_threads=4)


# Adı geçince hemen cevap verme: önce söz bana mı söylendi, benden mi bahsediliyor diye bak (address.py, modelsiz).
# FRIDAY_ADDRESS=0: eskisi gibi adını her duyduğunda uyanır.
ADDRESS_CHECK = os.environ.get("FRIDAY_ADDRESS", "1") != "0"


def only_mentioned(text):
    """Sözde FRIDAY'in adı geçiyor ama ona söylenmemiş (ya da belirsiz) mi? Ad geçmiyorsa False."""
    if not ADDRESS_CHECK or address.check(text)[0] is not False:
        return False
    print(f"  (adım geçti ama bana söylenmedi, susuyorum: {text})", flush=True)
    return True


def wait_for_wake():
    """'Friday' denene kadar dinler (tiny Whisper, ~0.4 sn/cümle). Aynı cümlede komut da varsa onu döndürür,
    sadece 'Friday' dendiyse "" döner. Adı geçse de söz ona söylenmediyse (only_mentioned) susup dinlemeye devam eder.
    Her kısa konuşma yazıya dökülür ama sadece uyandırma kelimesi işe yarar.
    Tanımadığı sesi (sahip ya da tanıtılan misafir değilse) yok sayar; konuşanı last_speaker'a yazar."""
    global last_speaker
    last_speaker = None
    load_tiny()

    def full(audio, heard):
        """Ses sahibin/tanıtılan birinin mi, öyleyse komut ne (doğru modelle)? Arka planda da çalışır."""
        pid, score = _verify(audio)
        if score is not None and pid is None:  # TV, video ya da tanımadığı biri "Friday" dedi
            return pid, score, None, reject_hint(score, wake=True), 0
        said, command = address.check(heard) if ADDRESS_CHECK and FAST_END else (None, "")
        if said and (quick := endpoint.instant(command)):
            return pid, score, "Friday, " + quick, None, 0  # "Friday, saat kaç?": kısa ve kesin, asıl modeli bekleme
        # Komut aynı cümledeyse daha doğru olan small modelle yeniden yaz
        t_stt = time.monotonic()
        return pid, score, _transcribe(_load_whisper(), audio, HINT, beam=5), None, (time.monotonic() - t_stt) * 1000

    while True:
        if PAUSED.is_set() or _held[0]:  # tepsiden "duraklat": mikrofon hiç açılmaz; arayüz turu: bekler
            time.sleep(0.5)
            continue
        gen = _held[1]
        ahead = endpoint.Ahead(full, quick=lambda a: _transcribe(_tiny, a, "Friday"), wanted=lambda h: bool(WAKE.search(h)))
        clock = endpoint.Clock()
        try:
            audio = record(wait_sec=None, max_sec=10, adaptive=True, stop=lambda: PAUSED.is_set() or _held[0] > 0,
                           ahead=ahead if FAST_END else None, clock=clock)
        except (sd.PortAudioError, OSError) as e:
            ahead.cancel()
            print(f"  (mikrofon kullanılamıyor: {type(e).__name__}: {e})", flush=True)
            time.sleep(2.0)
            continue
        if audio is None or len(audio) < RATE * 0.3 or _held[1] != gen:  # kayıt sürerken arayüz turu başladı
            ahead.cancel()
            continue
        heard, got = ahead.result(audio)
        if got is None:
            if heard and len(heard) < 60:  # neden uyanmadığı kayıtta görülsün
                print(f"  (duydum: {heard})", flush=True)
            _overhear(audio, heard)  # uyandırma yok: sahibin kendine söyledikleri olabilir, duyup sakla (açıksa)
            continue
        pid, score, full_text, reject, stt_ms = got
        last_speaker = pid
        if reject:
            print(reject, flush=True)
            continue
        if score is not None:  # kabul edilenlerin de skoru kayıtta görünsün: eşik gerçek kullanıma göre ayarlanacak
            print(f"  (ses tanındı — benzerlik {score:.2f}, kişi: {pid})", flush=True)
        # Karar doğru modelin yazdığına göre: tiny ekleri düşürür ("Friday'e" -> "Friday"). Ad onda yoksa tiny'ninkine.
        said, command = address.check(full_text) if ADDRESS_CHECK else (None, "")
        if only_mentioned(heard if said is None else full_text):
            continue
        _heard_timing(stt_ms, clock)
        if said:
            return command
        m2 = WAKE.search(full_text)
        return (full_text[m2.end():] if m2 else "").strip(" ,.!?")


def _heard_timing(stt_ms, clock):
    """Tur profiline: yazıya dökmenin kendisi ve kullanıcının beklediği süre (son sözden yazının hazır olmasına)."""
    perf.pre("stt_ms", stt_ms)
    if clock.ms() is not None:
        perf.pre("hear_ms", clock.ms())


_listen_stop = threading.Event()


def stop_listening():
    """Arayüzün Durdur düğmesi: süren listen() bir şey duymamış gibi "" döner."""
    _listen_stop.set()


def listen(verify=False, preroll=True):
    """Mikrofondan dinler ve Türkçe yazıya çevirir. verify (uyandırma modu): tanımadığı sesi (sahip ya da tanıtılan
    misafir değilse) yok sayar, konuşanı last_speaker'a yazar."""
    global last_speaker
    last_speaker = None
    _listen_stop.clear()
    pre = take_preroll()  # kayıttan ÖNCE al: uzun cümlede bayatlamasın (her durumda alınır ki sonrakine kalmasın)
    if not preroll:
        pre = None  # onay dinlemesi: FRIDAY'in kendi soru cümlesi cevaba karışmasın

    def full(audio, heard):
        if pre is not None:  # FRIDAY'in sözünü keserken söylenenler: ilk kelimeler kaybolmasın
            audio = np.concatenate([pre.astype(audio.dtype), audio])
        pid = None
        if verify:
            pid, score = _verify(audio)
            if score is not None and pid is None:
                return "", reject_hint(score), 0, None
        if pre is None and (quick := endpoint.instant(heard)):
            return quick, None, 0, pid
        t_stt = time.monotonic()
        segments, _ = _load_whisper().transcribe(audio.astype(np.float32) / 32768, language="tr", vad_filter=True,
                                                 initial_prompt=HINT, condition_on_previous_text=False)
        text = " ".join(s.text.strip() for s in segments).strip()
        return text, None, (time.monotonic() - t_stt) * 1000, pid

    def on_closed(closed):  # yazıya dökülürken arayüz "dinliyorum" demesin; konuşma sürerse geri döner
        UI_EMIT({"type": "state", "state": "thinking" if closed else "listening"})

    ahead = endpoint.Ahead(full, quick=(lambda a: _transcribe(_tiny, a, None)) if _tiny is not None else None,
                           on_closed=on_closed)
    clock = endpoint.Clock()
    try:
        audio = record(meter=True, stop=_listen_stop.is_set, ahead=ahead if FAST_END else None, clock=clock)
    except (sd.PortAudioError, OSError) as e:
        ahead.cancel()
        print(f"  (mikrofon kullanılamıyor: {type(e).__name__}: {e})", flush=True)
        return ""
    if audio is None or len(audio) == 0 or _listen_stop.is_set():
        ahead.cancel()
        return ""  # kullanıcı konuşmadı: ön ses tek başına mesaj sayılmaz (çoğu FRIDAY'in kendi sesi)
    text, reject, stt_ms, last_speaker = ahead.result(audio)[1]
    if reject:
        print(reject, flush=True)
        return ""
    _heard_timing(stt_ms, clock)
    if pre is not None:
        text = strip_own_words(text)
    low = _tr_lower(text)
    if any(h in low for h in HALLUCINATIONS) and len(text) < 60:
        return ""
    return text


def _env_flag(name, default):
    return os.environ.get(name, "1" if default else "0").strip().lower() not in ("0", "false", "hayir", "hayır", "off", "")


# Ayarlar (ortam değişkeni ya da çalışma anında voice.BARGE_IN = True gibi):
# Söz kesme: FRIDAY konuşurken sahibi konuşmaya başlarsa susar ve hemen dinler (ilk kelimeler kaybolmaz). Yankı,
# çalınan sesin kendisiyle karşılaştırılarak ayıklanır (BargeDetector); boş yere iki kez susarsa oturumda kendini kapatır.
# 1.1'de varsayılan KAPALI: gerçek hoparlör/mikrofonla denenene kadar (kulaklıkla FRIDAY_BARGE_IN=1).
BARGE_IN = _env_flag("FRIDAY_BARGE_IN", False)
BARGE_FACTOR = float(os.environ.get("FRIDAY_BARGE_FACTOR", "3.0"))   # taban sesin kaç katı = araya girme
BARGE_MIN_RMS = float(os.environ.get("FRIDAY_BARGE_MIN_RMS", "900"))  # int16 RMS alt sınırı
BARGE_HOLD_SEC = float(os.environ.get("FRIDAY_BARGE_HOLD", "0.35"))   # bu kadar sürekli yüksek ses gerekir
SPEAK_SUMMARY = _env_flag("FRIDAY_SPEAK_SUMMARY", True)  # uzun cevapta sadece kısa özeti seslendir
SPEAK_MAX_CHARS = int(os.environ.get("FRIDAY_SPEAK_MAX", "200"))
REPLY_GAP_SEC = 6.0  # kuyruk boşken bu kadar sessizlikten sonra gelen cümle yeni cevap sayılır


def summarize_for_speech(text, max_chars=None):
    """Uzun metnin ilk 1-2 cümlesini (en çok max_chars karakter) döndürür; kısa metne dokunmaz."""
    max_chars = SPEAK_MAX_CHARS if max_chars is None else max_chars
    plain = _speakable(text)
    if len(plain) <= max_chars:
        return text
    if max_chars <= 0:
        return ""
    sents = re.split(r"(?<=[.!?…])\s+", plain)
    out = ""
    for sn in sents[:2]:
        if out and len(out) + 1 + len(sn) > max_chars:
            break
        out = (out + " " + sn).strip()
    if len(out) > max_chars:
        cut = out[:max_chars]
        sp = cut.rfind(" ")
        out = (cut[:sp] if sp > max_chars // 2 else cut).rstrip(" ,;:") + "…"
    return out


def _speakable(text):
    """Kod bloklarını, linkleri ve markdown işaretlerini sesli okunacak hale getirir."""
    text = re.sub(r"```.*?```", " Kodu ekrana yazdım. ", text, flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)   # [yazı](link) -> yazı
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[*_#`>|]", "", text)
    return re.sub(r"\s+", " ", text).strip()


PREROLL_BLOCKS = 30           # 1,5 sn (50 ms bloklar): araya girerken söylenen ilk kelimeler
_BARGE_AUDIO = {"t": 0.0, "audio": None}
_PLAYING = {"audio": None, "rate": 0, "t0": 0.0}   # o an çalınan parça (yankı tahmini için)
_FALSE_BARGES = [0]
_SPOKEN = []  # FRIDAY'in son söylediği cümleler: ön sesten geri gelen kendi sözü ayıklanır


def playing_rms(window=0.05):
    """Şu an hoparlörden çalınan sesin seviyesi (çalmıyorsa 0)."""
    a, rate = _PLAYING["audio"], _PLAYING["rate"]
    if a is None or not rate:
        return 0.0
    i = int((time.monotonic() - _PLAYING["t0"]) * rate)
    if i < 0 or i >= len(a):
        return 0.0
    return _rms(a[i:i + max(1, int(rate * window))])


class BargeDetector:
    """Araya girme kararı. Hoparlör gerçekten çalarken (play > 200) toplanan ilk LEARN örnekten hoparlör->mikrofon
    yankı katsayısı öğrenilir (sentez gecikse de öğrenme ses çalınca olur); öğrenilene kadar çalma sırasında karar
    verilmez. Hoparlör sessizken (cümle arası) yalnız ortam tabanı eşiği geçerlidir. Mikrofon eşiği BARGE_HOLD_SEC
    boyunca aşarsa araya girildi sayılır."""
    LEARN = 8  # 50 ms'lik 8 örnek = 0,4 sn çalma

    def __init__(self, factor=None, min_rms=None, hold=None, echo_margin=2.5):
        self.factor = BARGE_FACTOR if factor is None else factor
        self.min_rms = BARGE_MIN_RMS if min_rms is None else min_rms
        self.hold = BARGE_HOLD_SEC if hold is None else hold
        self.margin = echo_margin
        self.floor, self.ratios, self.learned, self.t, self.run = [], [], None, 0.0, 0.0

    def feed(self, mic, play, dt):
        self.t += dt
        if play > 200:
            if self.learned is None:
                self.ratios.append(mic / play)
                if len(self.ratios) < self.LEARN:
                    self.run = 0.0
                    return False
                self.learned = sorted(self.ratios)[len(self.ratios) // 2]
            thr = max(self._base() * self.factor, self.min_rms, self.learned * play * self.margin)
        else:
            if self.t <= 0.5:  # ilk yarım saniye: ortam tabanı
                self.floor.append(mic)
                return False
            thr = max(self._base() * self.factor, self.min_rms)
        self.run = self.run + dt if mic > thr else 0.0
        return self.run >= self.hold

    def _base(self):
        return max(self.floor or [1.0])


def take_preroll(max_age=3.0):
    """Araya girerken kaydedilen ses (yeni ise) bir kez verilir."""
    a, t = _BARGE_AUDIO["audio"], _BARGE_AUDIO["t"]
    _BARGE_AUDIO.update(audio=None, t=0.0)
    return a if a is not None and time.monotonic() - t <= max_age else None


def strip_own_words(text):
    """Ön sesin başındaki FRIDAY'in kendi cümlesini atar: yazıya dökülen metnin ilk ≥3 kelimesi son söylenen
    cümlelerde aynen geçiyorsa o kısım kullanıcının sözü değildir."""
    words = text.split()
    spoken = " ".join(_tr_lower(_speakable(t)) for t in _SPOKEN)
    norm = lambda w: re.sub(r"[^\w]", "", _tr_lower(w))  # noqa: E731
    spoken_n = " " + " ".join(norm(w) for w in spoken.split()) + " "
    n = 0
    while n < len(words) and (" " + " ".join(norm(w) for w in words[:n + 1]) + " ") in spoken_n:
        n += 1
    return " ".join(words[n:]) if n >= 3 else text


def barge_result(heard):
    """Araya girmeden sonra bir şey duyuldu mu: iki kez boşsa (yankı/gürültü) söz kesme bu oturumda kapanır."""
    global BARGE_IN
    _FALSE_BARGES[0] = 0 if heard else _FALSE_BARGES[0] + 1
    if _FALSE_BARGES[0] >= 2 and BARGE_IN:
        BARGE_IN = False
        print("  (söz kesme kapatıldı: hoparlör sesini konuşma sandı; kulaklıkla FRIDAY_BARGE_IN=1 deneyin)", flush=True)
        return False
    return True


class Speaker:
    """Cümleleri arka planda sırayla seslendirir; model sonraki cümleyi üretirken konuşmaya devam eder."""

    def __init__(self):
        import queue
        import threading
        self.q = queue.Queue()
        self.stopped = threading.Event()
        self.stops = 0  # kaç kez susturuldu: süren cevap (ReplyStream) susturulduysa kalan cümlelerini söylemez
        self.disabled = False
        self._used, self._cut, self._last_say = 0, False, 0.0
        self._mon = None
        self.barged = False  # son susturma kullanıcının araya girmesiyle mi oldu
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            text = self.q.get()
            try:
                if not self.disabled and not self.stopped.is_set():
                    UI_EMIT({"type": "state", "state": "speaking"})
                    speak(text, self.stopped)
            except Exception as e:
                if not self.disabled:
                    print(f"  (seslendirme devre dışı: {type(e).__name__}: {e})", flush=True)
                self.disabled = True
            finally:
                self.q.task_done()
                if not self.q.unfinished_tasks:  # söylenecek kalmadı: arayüz konuşmadan önceki duruma döner
                    UI_EMIT({"type": "state", "state": "spoken"})

    def new_reply(self):
        """Yeni bir cevap başlıyor: özet bütçesini ve eski söz kesme işaretini sıfırlar."""
        self._used = 0
        self._cut = False
        self.barged = False  # arayüz/telefon turunda kalmış işaret sonraki konsol cevabında dinlemeye geçirmesin

    def say(self, text):
        if self.disabled or SILENT.is_set():
            return
        now = time.monotonic()
        if not self.q.unfinished_tasks and now - self._last_say > REPLY_GAP_SEC:
            self.new_reply()  # önceki cevap bitmiş, bu yeni bir cevap
        self._last_say = now
        text = self._budget(text)
        if not text:
            return
        self.stopped.clear()
        _SPOKEN.append(text)
        del _SPOKEN[:-6]
        ahead = self.q.unfinished_tasks > 0  # önünde çalan cümle var: bunu şimdiden sese çevir
        self.q.put(text)
        if ahead and PRESYNTH:
            threading.Thread(target=presynth, args=(text,), daemon=True).start()
        if BARGE_IN:
            self._start_monitor()

    def _budget(self, text):
        """SPEAK_SUMMARY açıkken bir cevabın sesli kısmını SPEAK_MAX_CHARS ile sınırlar; tam metin ekranda kalır."""
        if not SPEAK_SUMMARY:
            return text
        if self._cut:
            return ""
        room = SPEAK_MAX_CHARS - self._used
        short = summarize_for_speech(text, max(room, 0))
        self._used += len(_speakable(short))
        if short != text:
            self._cut = True
            short = (short + " Devamı ekranda.").strip()
        return short

    # --- söz kesme (barge-in): FRIDAY konuşurken kullanıcı konuşursa susar -----------------------------------
    def _start_monitor(self):
        if self._mon is not None and self._mon.is_alive():
            return
        self._mon = threading.Thread(target=self._monitor, daemon=True)
        self._mon.start()

    def _monitor(self):
        """Konuşma sürerken mikrofonu dinler. Mikrofondaki ses, o an hoparlörden çalınanın yankısından belirgin
        biçimde yüksekse ve BARGE_HOLD_SEC sürerse susturur; son ~1,5 sn'lik ses saklanır, listen() başına ekler."""
        block = int(RATE * 0.05)
        det = BargeDetector()
        ring = []
        try:
            with sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=block) as stream:
                idle = 0.0
                while True:
                    if not self.q.unfinished_tasks:
                        idle += block / RATE
                        if idle > 1.0:
                            return
                    else:
                        idle = 0.0
                    if self.stopped.is_set() or self.disabled or not BARGE_IN:
                        return
                    data = stream.read(block)[0]
                    ring.append(data[:, 0].copy() if data.ndim > 1 else data.copy())
                    del ring[:-PREROLL_BLOCKS]
                    if det.feed(_rms(data), playing_rms(), block / RATE):
                        _BARGE_AUDIO.update(t=time.monotonic(), audio=np.concatenate(ring))
                        self.barged = True
                        self.stop()
                        return
        except Exception:
            return  # mikrofon meşgul/yok: söz kesme sessizce devre dışı

    def stop(self):
        """Konuşmayı hemen keser, sıradaki cümleleri atar."""
        import queue
        self.stops += 1
        self.stopped.set()
        _PRESYNTH.clear()
        while True:
            try:
                self.q.get_nowait()
                self.q.task_done()
            except queue.Empty:
                break
        sd.stop()

    def wait(self, interruptible=False):
        """Hepsi söylenene kadar bekle (yoksa mikrofon FRIDAY'in kendi sesini duyar).
        interruptible: bir tuşa basılırsa susar ve basılan karakteri döndürür (Enter = '\\r')."""
        if not interruptible:
            self.q.join()
            return None
        import msvcrt
        import time
        while self.q.unfinished_tasks:
            if msvcrt.kbhit():
                ch = msvcrt.getwch()
                self.stop()
                return ch
            time.sleep(0.05)
        return None


_SYNTH_LOCK = threading.Lock()   # piper tek modeli iki iş parçacığından aynı anda çalıştırmasın
_PRESYNTH = {}                   # metin -> hazır ses parçaları [(ses, örnekleme hızı)] (sıradaki cümle)
_PRESYNTH_MAX = 6
_FIXED = {}                      # her seslenişte aynen söylenen kısa sözler ("Efendim?"): açılışta bir kez üretilir


def _synth(text):
    """Metni sese çevirir: [(int16 dizi, örnekleme hızı)]. Kilitle: önceden hazırlama ile çakışmaz."""
    from piper.config import SynthesisConfig
    voice = _load_piper()
    t = time.monotonic()
    with _SYNTH_LOCK:
        out = [(np.frombuffer(c.audio_int16_bytes, dtype=np.int16), c.sample_rate)
               for c in voice.synthesize(text, SynthesisConfig(length_scale=SPEECH_SPEED))]
    perf.tts((time.monotonic() - t) * 1000)
    return out


def presynth(text):
    """Sıradaki cümleyi şimdiden sese çevirir (önceki cümle çalarken): cümleler arasında boşluk kalmaz.
    Hata olursa sessizce vazgeçer; speak() o zaman kendisi üretir."""
    plain = _speakable(text)
    if not plain or plain in _PRESYNTH:
        return
    try:
        audio = _synth(plain)
    except Exception:
        return
    if len(_PRESYNTH) >= _PRESYNTH_MAX:
        _PRESYNTH.pop(next(iter(_PRESYNTH)), None)
    _PRESYNTH[plain] = audio


def speak(text, stopped=None):
    text = _speakable(text)
    if not text:
        return
    ready = _PRESYNTH.pop(text, None) or _FIXED.get(text)
    if ready is None:
        from piper.config import SynthesisConfig
        voice = _load_piper()

        def gen():  # cümle cümle üretip çalar; ilk parça hazır olunca konuşmaya başlar
            it = iter(voice.synthesize(text, SynthesisConfig(length_scale=SPEECH_SPEED)))
            while True:
                t = time.monotonic()
                with _SYNTH_LOCK:
                    chunk = next(it, None)
                if chunk is None:
                    return
                perf.tts((time.monotonic() - t) * 1000)
                yield np.frombuffer(chunk.audio_int16_bytes, dtype=np.int16), chunk.sample_rate
        ready = gen()
    try:
        _speaking[0] = True  # konuşurken wait_for_wake kendi sesini overhear etmesin
        for audio, rate in ready:
            if stopped is not None and stopped.is_set():
                return
            perf.first_audio()
            _PLAYING.update(audio=audio, rate=rate, t0=time.monotonic())
            sd.play(audio, rate)
            _play_levels(audio, rate, stopped)
            sd.wait()
    finally:
        _PLAYING.update(audio=None, rate=0)
        _speaking[0], _speaking[1] = False, time.monotonic()
        if UI_EMIT is not _no_ui:
            UI_EMIT({"type": "level", "value": 0.0})


def _play_levels(audio, rate, stopped):
    """Çalınan parçanın seviyesini çalma hızında arayüze yollar (saniyede LEVEL_HZ), parça bitene ya da susturulana
    kadar. Arayüz yokken hiçbir şey yapmaz, sd.wait() bekler."""
    if UI_EMIT is _no_ui:
        return
    start, step = time.monotonic(), 1 / LEVEL_HZ
    for i, v in enumerate(levels(audio, rate)):
        if stopped is not None and stopped.is_set():
            return
        UI_EMIT({"type": "level", "value": v})
        delay = start + (i + 1) * step - time.monotonic()
        if delay > 0:
            time.sleep(delay)


if __name__ == "__main__":
    import sys
    if "--kaydet" in sys.argv:  # python voice.py --kaydet  -> sahibin ses profilini kaydeder
        enroll()

