"""FRIDAY'i arka planda (konsol penceresi olmadan) uyandırma moduyla çalıştırır, saatin yanına simge koyar.

Başlatma: pythonw tray.py   (Windows açılışında Başlangıç klasöründeki kısayol bunu çalıştırır)
Simgeye sol tık: arayüz penceresi. Sağ tık: Arayüzü aç, Duraklat/Devam (mikrofonu bırakır), Konuşma kaydını aç, Kapat.
Konuşmalar ve hatalar friday_arka.log dosyasına yazılır.
"""
import os
import socket
import subprocess
import sys
import threading
import traceback
from pathlib import Path

BASE = Path(__file__).parent
LOG = BASE / "friday_arka.log"

# Aynı anda iki FRIDAY mikrofonu paylaşmasın: yerel bir portu kilit ve pencere açma kapısı olarak tut
LOCK_ADDR = ("127.0.0.1", 8766)
SERVICE_ADDR = ("127.0.0.1", 8767)  # friday_service.py: sahip oturum açınca kapanır; kapanmasını bekle


def _wait_service(timeout=40):
    import time as _t
    end = _t.time() + timeout
    while _t.time() < end:
        try:
            socket.create_connection(SERVICE_ADDR, timeout=0.5).close()
        except OSError:
            return
        _t.sleep(1)


_wait_service()
OPEN_CMD = b"OPEN_FRIDAY_UI\n"
BG_ONLY = "--arka" in sys.argv[1:]
_lock = socket.socket()
if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
    _lock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
try:
    _lock.bind(LOCK_ADDR)
    _lock.listen(5)
except OSError:
    if not BG_ONLY:
        try:
            with socket.create_connection(LOCK_ADDR, timeout=2) as s:
                s.sendall(OPEN_CMD)
        except OSError:
            pass
    sys.exit(0)  # zaten çalışıyor

# pythonw'da konsol yok: print'ler kayıt dosyasına
sys.stdout = sys.stderr = open(LOG, "a", encoding="utf-8", buffering=1)
os.chdir(BASE)
sys.path.insert(0, str(BASE))


def _voice_ready() -> bool:
    import importlib.util
    has_sd = importlib.util.find_spec("sounddevice") is not None
    has_fw = importlib.util.find_spec("faster_whisper") is not None
    has_onnx = any((BASE / "voices").glob("*.onnx")) if (BASE / "voices").is_dir() else False
    return bool(has_sd and has_fw and has_onnx)


def _friday_argv() -> list[str]:
    argv = ["tray"]
    if _voice_ready():
        argv.append("--uyan")
    else:
        print("UYARI: Ses bağımlılıkları (sounddevice / faster_whisper / voices/*.onnx) eksik; yazı/arayüz modunda başlatılıyor.", flush=True)
    if not BG_ONLY:
        argv.append("--pencere")
    return argv


try:
    import pystray  # noqa: E402
    from PIL import Image, ImageDraw  # noqa: E402
except ImportError as exc:
    msg = f"UYARI: pystray/Pillow bulunamadı ({exc}); sistem tepsisi olmadan pencere modunda başlatılıyor."
    print(msg, flush=True)
    if sys.__stderr__ is not None:
        try:
            print(msg, file=sys.__stderr__, flush=True)
        except Exception:
            pass
    import friday  # noqa: E402
    argv = _friday_argv()
    if "--pencere" not in argv:
        argv.append("--pencere")
    raise SystemExit(friday.main(argv))


def icon_image(paused=False):
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((4, 4, 60, 60), fill=(110, 110, 110) if paused else (43, 92, 255))
    d.text((22, 12), "F", fill="white", font_size=34)
    return img


def run_friday():
    try:
        import friday
        friday.main(_friday_argv())
    except SystemExit as e:
        if e.code not in (None, 0):
            print(f"FRIDAY çıkış: {e.code}", flush=True)
    except Exception:
        traceback.print_exc()
    finally:
        os._exit(1)  # FRIDAY çökerse simge de kapansın (hata kayıtta)


def toggle_pause(icon, item):
    try:
        import voice
    except ImportError:
        icon.notify("Ses modülü kurulu değil.", "FRIDAY")
        return
    if voice.PAUSED.is_set():
        voice.PAUSED.clear()
    else:
        voice.PAUSED.set()
    icon.icon = icon_image(voice.PAUSED.is_set())
    icon.title = "FRIDAY (duraklatıldı)" if voice.PAUSED.is_set() else "FRIDAY dinliyor"


def is_paused(item):
    try:
        import voice
    except ImportError:
        return False
    return voice.PAUSED.is_set()


def open_ui(icon, item):
    # FRIDAY bu süreçte çalışıyor: sunucu adresi (jetonlu) ui modülünde
    import ui
    if not ui.open_window():
        icon.notify("Arayüz henüz açık değil (FRIDAY başlıyor ya da --arayuzsuz).", "FRIDAY")


def open_log(icon, item):
    subprocess.Popen(["notepad", str(LOG)])


def sleep_brain(icon, item):
    def work():
        try:
            import friday
            if friday.TURN_LOCK.locked():
                icon.notify("FRIDAY şu an yanıt üretiyor, bitince tekrar deneyin.", "FRIDAY")
                return
            with friday._BRAIN_LOCK:
                friday.stop_brain()
            icon.notify("Beyin uyutuldu — RAM ve VRAM serbest bırakıldı. Mesaj yazınca otomatik uyanır.", "FRIDAY")
        except Exception:
            traceback.print_exc()
    threading.Thread(target=work, daemon=True).start()


def quit_all(icon, item):
    try:
        import friday
        if getattr(friday, "BACKEND", "") == "llamacpp" and os.environ.get("FRIDAY_KEEP_BRAIN") != "1":
            friday.stop_brain()
    except Exception:
        pass
    icon.stop()
    os._exit(0)


def _listen_ipc(icon):
    """İkinci bir kısayol tıklandığında mevcut örneğin arayüz penceresini açmasını sağlar."""
    while True:
        try:
            conn, _ = _lock.accept()
        except OSError:
            break
        with conn:
            conn.settimeout(1)
            try:
                if conn.recv(64) == OPEN_CMD:
                    open_ui(icon, None)
            except OSError:
                pass


print("\n===== FRIDAY arka planda başlıyor =====", flush=True)
icon = pystray.Icon("FRIDAY", icon_image(), "FRIDAY dinliyor", menu=pystray.Menu(
    pystray.MenuItem("Arayüzü aç", open_ui, default=True),  # simgeye sol tık da açar
    pystray.MenuItem("Duraklat (mikrofonu bırak)", toggle_pause, checked=is_paused),
    pystray.MenuItem("RAM Boşalt (Beyni Uyut)", sleep_brain),
    pystray.MenuItem("Konuşma kaydını aç", open_log),
    pystray.MenuItem("Kapat", quit_all)))
threading.Thread(target=run_friday, daemon=True).start()
threading.Thread(target=_listen_ipc, args=(icon,), daemon=True).start()
icon.run()
