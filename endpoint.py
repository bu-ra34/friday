"""Söz bitti mi? Konuşma bitince mikrofonu erken kapatıp yazıya dökmeye hemen başlar, düşünmek için duranı kesmez.

Eskiden kayıt 1 sn sessizlik bekler, yazıya dökme ondan SONRA başlardı; yüksek her ses de süreyi sıfırlardı (müzik,
klavye, televizyon varken mikrofon 10-30 sn açık kalabiliyordu). Burada üç parça var:

1. voiced(): sesin insan konuşması olup olmadığına Silero VAD bakar (faster-whisper paketiyle zaten geliyor, yeni
   indirme yok). VAD yoksa eskisi gibi ses yüksekliğine bakılır.
2. finished(): sözün metni bitmiş mi duruyor ("ışığı kapat"), yarım mı ("yarın saat dokuzda", "ve", "Spotify'dan")?
   Modelsiz, yalnız metin kuralı; address.py'nin sözcüklerini kullanır.
3. Ahead: sessizlik başlar başlamaz küçük model (tiny) ön yazım yapar, finished() ona bakar; söz bitmiş görünüyorsa asıl
   yazım mikrofon hâlâ dinlerken başlar. Kullanıcı bu arada konuşmaya devam ederse o yazım atılır, söz baştan sona tek
   parça olarak yeniden yazılır: erken başlamak cümleyi ikiye bölmez.

FRIDAY_FAST_END=0 eski davranışa döndürür. Ölçüm: python measure_voice.py
"""
import os
import re
import threading
import time

import numpy as np

import address

RATE = 16000
TRY_SEC = 0.2     # dinlerken bu kadar sessizlikte ön yazım (tiny) başlar
WAKE_TRY_SEC = 0.3  # "Friday" beklerken: ortamdaki her konuşmada çalıştığı için biraz daha seyrek
IDLE_TRY_SEC = 0.6  # aynı sözün önceki parçasında "Friday" geçmediyse (televizyon) işlemciyi yormasın
LATE_SEC = 0.8    # ön yazım bu ana kadar yetişmediyse asıl yazım onu beklemez
# finished() sonucu -> (asıl yazım bu kadar sessizlikte başlar, kayıt en erken bu kadar sessizlikte biter)
WAITS = {True: (0.3, 0.6), None: (0.5, 1.0), False: (1.0, 1.6)}
VAD_TAIL = 2.0    # VAD'ın her seferinde baktığı son parça (sn)
RESUME_BLOCKS = 2  # konuşmaya dönüldü saymak için art arda sesli blok (tek blokluk öksürük/tık sayılmaz)

FAST_WORDS = os.environ.get("FRIDAY_FAST_WORDS", "1") != "0"  # 0: kısa komutlar da asıl modelle yazılsın

_vad = None  # None: denenmedi, False: yok


def _load_vad():
    """faster-whisper'ın içindeki Silero VAD (1.0-1.2 sürümlerinde aynı adla)."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    opts = VadOptions(min_silence_duration_ms=32, speech_pad_ms=0, min_speech_duration_ms=0)
    return lambda audio: get_speech_timestamps(audio, opts)


def speech_at_end(audio, block):
    """int16 sesin son `block` örneğinde insan konuşması var mı? VAD kullanılamıyorsa None."""
    global _vad
    if _vad is None:
        try:
            _vad = _load_vad()
            _vad(np.zeros(RATE // 2, dtype=np.float32))  # model yüklensin, bozuksa burada belli olsun
        except Exception as e:
            print(f"  (konuşma algılayıcı yok, ses yüksekliğine bakılıyor: {type(e).__name__}: {e})", flush=True)
            _vad = False
    if not _vad:
        return None
    tail = np.asarray(audio[-int(RATE * VAD_TAIL):], dtype=np.float32) / 32768
    try:
        parts = _vad(tail)
    except Exception:
        _vad = False
        return None
    return bool(parts) and parts[-1]["end"] > len(tail) - block


def level_of(levels):
    """Konuşanın seviyesi: sesli blokların üst çeyreği (heceler arası çukurlar düşürmesin)."""
    return sorted(levels)[len(levels) * 3 // 4] if levels else None


class Voice:
    """Bir sözün blok blok 'konuşuyor mu' kararı. VAD bu sözde en az bir kez konuşma duyana kadar güvenilmez, eski ses
    yüksekliği eşiği geçerlidir (VAD'ın duymadığı bir mikrofonda söz ortadan kesilmesin)."""

    def __init__(self):
        self.trusted = False
        self.levels = []

    def voiced(self, tail, rms, threshold, block):
        loud = rms > threshold
        speech = speech_at_end(tail, block)
        if speech is None:
            return loud
        if not self.trusted:
            self.trusted = speech and loud
            if self.trusted:
                self.levels.append(rms)
            return loud
        # Arkadaki televizyon da insan sesidir: konuşanın kendi seviyesinin 20 dB altı ve ortam gürültüsü söz sayılmaz.
        # Sessiz odada alçalan cümle sonu, eşiğin altında kalsa da sözdür.
        own = level_of(self.levels)
        if not speech or rms < max(threshold / 2 if threshold <= 300 else threshold * 0.85, own * 0.1):
            return False
        self.levels.append(rms)
        return True


# --- Söz metinden bitmiş görünüyor mu ------------------------------------------------------------------------------

_OPEN = address._set(  # bunlarla biten söz sürecektir
    "ve veya yahut ama fakat ancak cunku yani bir bu su o icin ile gibi kadar diye sonra once hem ya de da en daha cok "
    "ki eger mesela sey ee eee iii ii hmm hani iste her hangi olan olarak gore dogru ise bana sana ona bize benim senin "
    "onun bizim yarin bugun aksam sabah saat friday")
_CASE = re.compile(r"\w+'(?:[dt][ae]n?|y?[aeiu]|n[iu]n|y?l[ae]|n[ae]|n[iu]|[iu]n)$")  # "Spotify'dan", "Ahmet'e"
_CONVERB = re.compile(
    r"\w{2,}(?:[iu]nc[ae]|[ae]r[ae]k|m[ae]d[ae]n|d[iu]g[iu]nd[ae]|d[iu]kt[ae]n|rken|[aeiu]rs[ae][mnk]?|"
    r"[dt][iu]ys[ae]|yors[ae]|m[ae]k|m[ae]y[iae]|y[iu]p)$")
_NUMBER_CASE = re.compile(r"(?:bir|iki|uc|dort|bes|alti|yedi|sekiz|dokuz|on|yirmi|otuz|kirk|elli|bucuk)"
                          r"(?:[dt][ae]|[ae]|y[ae]|y[iu])$")
_ASK_END = address._set("kac nedir neydi ne neler kim kimdir nerede")
_FINITE = re.compile(r"(?:var|yok)$")
_UP = re.compile(r"\w+[^aeiu][iu]p$")  # "açıp", "arayıp" (isimler hariç)
_UP_NOT = address._set("ekip takip sahip garip galip kulup grup klip tertip rakip katip")


def finished(text):
    """Söz bitmiş mi: True (emir, soru ya da çekimli fiille bitiyor), False (yarım), None (belirsiz)."""
    raw = (text or "").strip()
    if raw.endswith(("...", "…", ",", "-", ":")):
        return False
    low = address.fold(raw)
    words = address._words(low)
    if not words:
        return None
    sent = [s for s in address._SENT.split(low) if address._words(s)][-1]
    clause = [c for c in re.split(r"[,;:]", sent) if address._words(c)][-1]
    words = address._words(clause)
    last = words[-1]
    end = address._core_end(words)
    if address.NAME.fullmatch(last):
        words, end = words[:-1], address._core_end(words[:-1])
        if not words:  # yalnız "Friday": komutu arkadan gelebilir
            return None
        last = words[-1]
    if words[-2:] in (["ne", "kadar"], ["ne", "demek"], ["kac", "lira"], ["bu", "ne"]):
        return True
    if last in _OPEN and not (end[-1] != last and _verb(end)):
        return False
    if _verb(end) or last in _ASK_END or (last in ("mi", "mu") and len(words) > 1):
        return True
    if _UP.match(last) and last not in _UP_NOT:
        return False
    if _CASE.match(last) or _CONVERB.match(last) or _NUMBER_CASE.match(last):
        return False
    return None


def _verb(end):
    last = end[-1]
    if last in address._IMPERATIVE or last[-2:] in ("ma", "me") and last[:-2] in address._IMPERATIVE:
        return True
    if address._IMPERATIVE_SFX.match(last) or _FINITE.match(last):
        return True
    if re.search(r"(?:" + address._YOU.pattern + r")$", " ".join(end)):
        return True
    if _CONVERB.match(last) or re.search(r"l[ae]r[iu]m$", last):  # "projelerim": isim, "severim" gibi değil
        return False
    return address._third(end) is not None or bool(address._ME.match(last) and last not in address._ME_NOT)


# Tiny'nin yazımı bunlardan birinin AYNISIYSA asıl model beklenmez: hepsi modelsiz cevaplanan (friday.quick_command),
# zararsız ve geri alınabilir komutlar. Başka her söz eskisi gibi doğru modelle yazılır.
INSTANT = {address.fold(p): p for p in (
    "saat kaç", "saat kaç oldu", "şimdi saat kaç", "şu an saat kaç", "bugün günlerden ne",
    "bugün ayın kaçı", "sesi aç", "sesi kıs", "müziği durdur", "müziği duraklat", "şarkıyı durdur", "sonraki şarkı",
    "sonraki şarkıya geç", "sıradaki şarkı", "sıradaki şarkıya geç", "şarkıyı geç", "önceki şarkı")}


def instant(command):
    """Kısa komutun düzgün yazılmış hâli (tiny Türkçe harfleri düşürebilir) ya da None."""
    return INSTANT.get(" ".join(address._words(address.fold(command or "")))) if FAST_WORDS else None


# --- Dinlerken yazıya dökme ----------------------------------------------------------------------------------------

class _Job:
    """Arka planda tek iş. Aynı modelin işleri sıraya girer; sırası gelmeden bayatlayan hiç çalışmaz."""

    def __init__(self, fn, lock, *args):
        self.stale, self.value, self.error, self.done = False, None, None, threading.Event()
        threading.Thread(target=self._run, args=(fn, lock, args), daemon=True, name="friday-yazim").start()

    def _run(self, fn, lock, args):
        try:
            with lock:
                if not self.stale:
                    self.value = fn(*args)
        except BaseException as e:
            self.error = e
        finally:
            self.done.set()

    def get(self):
        self.done.wait()
        if self.error is not None:
            raise self.error
        return self.value


_QUICK_LOCK, _FULL_LOCK = threading.Lock(), threading.Lock()


class Ahead:
    """record() sessizlik sürerken step() çağırır; konuşma yeniden başlarsa resumed(). Kayıt bitince result(audio)
    hazır yazımı verir (yoksa o an yapar), böylece record() sahte olduğunda da (testler) aynı sonuç çıkar.

    quick(audio) -> metin: hızlı ön yazım (tiny) ya da None. full(audio, ön metin) -> sonuç: asıl yazım.
    wanted(ön metin): verilirse asıl yazım yalnız o True derse yapılır (uyandırma modunda "Friday" geçtiyse).
    on_closed(bool): mikrofon kapanmış sayılıyor mu (arayüz "dinliyorum"dan çıksın diye)."""

    def __init__(self, full, quick=None, wanted=None, on_closed=None):
        self.full, self.quick = full, quick
        self.wanted = wanted
        self.on_closed = on_closed or (lambda closed: None)
        self.q = self.f = None
        self.idle = False
        self.hits = self.redone = 0  # ölçüm: hazır yazım kullanıldı / konuşma sürdüğü için atıldı

    def step(self, audio, silence):
        """Sessizlik `silence` sn'dir sürüyor. True: söz bitti, sonuç da hazır, kayıt durabilir. audio(): o ana dek ses."""
        if self.quick is not None and self.q is None and silence >= self._try_after():
            self.q = _Job(self.quick, _QUICK_LOCK, audio())
        ready = self.q is not None and self.q.done.is_set()
        heard = self.q.value if ready else None
        if self.quick is not None and self.f is None and not ready and (self.wanted is not None or silence < LATE_SEC):
            return False  # ön yazım birazdan biter; "Friday" geçti mi bilmeden asıl modeli çalıştırma
        if self.wanted is not None and self.f is None and not self.wanted(heard or ""):
            self.idle = True
            return silence >= WAITS[None][1]  # komut değil (ya da ön yazım hata verdi): acele yok, eski süre
        verdict = finished(heard) if heard else None
        start, least = WAITS[verdict]
        if self.f is None and silence >= start:
            self.f = _Job(self.full, _FULL_LOCK, audio(), heard)
            self.on_closed(True)
        return self.f is not None and self.f.done.is_set() and silence >= least

    def _try_after(self):
        return TRY_SEC if self.wanted is None else IDLE_TRY_SEC if self.idle else WAKE_TRY_SEC

    def resumed(self):
        """Kullanıcı konuşmaya devam etti: hazırlanan yazımlar yarım sözündü, atılır."""
        if self.f is not None:
            self.redone += 1
            self.on_closed(False)
        for job in (self.q, self.f):
            if job is not None:
                job.stale = True
        self.q = self.f = None

    def cancel(self):
        for job in (self.q, self.f):
            if job is not None:
                job.stale = True
        if self.f is not None:
            self.on_closed(False)
        self.q = self.f = None

    def result(self, audio):
        """(ön metin, asıl sonuç). Asıl yazım gerekmiyorsa sonuç None."""
        heard = None
        if self.quick is not None:
            if self.wanted is not None:  # uyandırma: ön yazımın hatası gizlenmez
                heard = (self.q or _Job(self.quick, _QUICK_LOCK, audio)).get()
                if self.f is None and not self.wanted(heard):
                    return heard, None
        if self.f is not None:
            self.hits += 1
            return heard, self.f.get()
        with _FULL_LOCK:
            return heard, self.full(audio, heard)


class Clock:
    """Son sözün bittiği andan yazının hazır olduğu ana kadar geçen süre (perf.py: 'Söz bitişinden yazıya')."""

    def __init__(self):
        self.t = None

    def spoke(self):
        self.t = time.monotonic()

    def ms(self):
        return None if self.t is None else (time.monotonic() - self.t) * 1000
