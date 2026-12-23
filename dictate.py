"""Bas-konuş dikte: Ctrl+Alt+Boşluk basılı tutulurken konuşulanı yazıya çevirir ve bırakınca o an açık olan
uygulamaya yapıştırır (Word, tarayıcı, WhatsApp, kod editörü...). Model kullanılmaz; yalnız yerel Whisper. Ses diske
yazılmaz, pano eski içeriğine geri döner.

Fikir: yerel asistanlardaki "hold a hotkey, speak, release to paste" (ör. isair/jarvis, MIT lisanslı
akshayaggarwal99/jarvis-ai-assistant); kod alınmadı. Windows'ta ek paket gerektirmez (tuş durumu ctypes ile okunur).
FRIDAY_DIKTE=0 kapatır; FRIDAY_DIKTE_TUS=ctrl+alt+space|ctrl+shift+space|f9 tuşu değiştirir."""
import os
import threading
import time

ON = os.environ.get("FRIDAY_DIKTE", "1") != "0"
VK = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10, "space": 0x20, "win": 0x5B,
      **{f"f{i}": 0x6F + i for i in range(1, 13)}}
POLL = 0.03
MIN_SEC = 0.4     # bundan kısa basış yanlışlıkla sayılır
MAX_SEC = 120
RATE = 16000

# Test edilebilsin diye dışarıdan verilebilir (friday/voice bağlar)
KEY_DOWN = None    # (vk) -> bool
TRANSCRIBE = None  # (int16 ses) -> metin
PASTE = None       # (metin) -> None
EMIT = None        # arayüz olayı
_state = {"thread": None, "stop": threading.Event()}


def hotkey():
    names = [k.strip().lower() for k in os.environ.get("FRIDAY_DIKTE_TUS", "ctrl+alt+space").split("+") if k.strip()]
    codes = [VK[n] for n in names if n in VK]
    return codes if codes and len(codes) == len(names) else [VK["ctrl"], VK["alt"], VK["space"]]


def _win_key_down(vk):
    import ctypes
    return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)


def _held(keys):
    return all(KEY_DOWN(k) for k in keys)


def clean(text):
    """Whisper çıktısını yapıştırmaya hazırlar: boşluklar, sık görülen hayalet cümleler."""
    t = " ".join(str(text or "").split())
    for ghost in ("Altyazı M.K.", "İzlediğiniz için teşekkürler.", "Abone olmayı unutmayın."):
        t = t.replace(ghost, "")
    return " ".join(t.split())


def _emit(ev):
    if EMIT is not None:
        try:
            EMIT(ev)
        except Exception:
            pass


def capture(keys, read_block):
    """Tuşlar basılıyken ses bloklarını toplar. read_block() -> int16 numpy dizisi. Dönüş: (bloklar, süre)."""
    blocks, start = [], time.monotonic()
    while _held(keys) and time.monotonic() - start < MAX_SEC:
        blocks.append(read_block())
    return blocks, time.monotonic() - start


def once(keys, read_block):
    """Bir basış: kaydet, yazıya çevir, yapıştır. Dönüş: yapıştırılan metin ya da None."""
    import numpy as np
    _emit({"type": "dictate", "state": "listening"})
    blocks, took = capture(keys, read_block)
    if took < MIN_SEC or not blocks:
        _emit({"type": "dictate", "state": "idle"})
        return None
    _emit({"type": "dictate", "state": "transcribing"})
    try:
        text = clean(TRANSCRIBE(np.concatenate(blocks)))
    except Exception as e:  # noqa: BLE001
        _emit({"type": "notice", "text": f"Dikte yazıya çevrilemedi: {type(e).__name__}"})
        text = ""
    if text:
        t = time.monotonic()  # tuşlar tamamen bırakılmadan yapıştırma: Ctrl+Alt+V olur
        while any(KEY_DOWN(k) for k in keys) and time.monotonic() - t < 2:
            time.sleep(POLL)
        try:
            res = PASTE(text)
        except Exception as e:  # noqa: BLE001
            res = f"Hata: {type(e).__name__}"
        if isinstance(res, str) and (res.startswith("Hata") or "durduruldu" in res.lower()):
            _emit({"type": "notice", "text": f"Dikte yapıştırılamadı ({res[:80]}). Metin: {text[:200]}"})
            text = ""
    _emit({"type": "dictate", "state": "idle", "chars": len(text)})
    return text or None


def _loop():
    import sounddevice as sd
    keys = hotkey()
    block = int(RATE * 0.05)
    while not _state["stop"].is_set():
        if _held(keys):
            try:
                with sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=block) as stream:
                    once(keys, lambda: stream.read(block)[0][:, 0].copy())
            except Exception as e:  # noqa: BLE001  mikrofon meşgul: bir sonraki basışta yeniden dener
                _emit({"type": "notice", "text": f"Dikte: mikrofon açılamadı ({type(e).__name__})"})
            while _held(keys):  # bırakılana kadar yeni kayıt başlatma
                time.sleep(POLL)
        time.sleep(POLL)


def start():
    """Arka planda tuşu dinlemeye başlar (Windows ve Whisper varsa). Zaten çalışıyorsa bir şey yapmaz."""
    global KEY_DOWN
    if not ON or os.name != "nt" or TRANSCRIBE is None or PASTE is None:
        return False
    if _state["thread"] is not None and _state["thread"].is_alive():
        return True
    KEY_DOWN = KEY_DOWN or _win_key_down
    _state["stop"].clear()
    _state["thread"] = threading.Thread(target=_loop, daemon=True, name="dikte")
    _state["thread"].start()
    return True


def stop():
    _state["stop"].set()
