"""FRIDAY arka plan servisi: bilgisayar açıkken sahip oturum açmamış olsa da (başka kullanıcı ekranda ya da giriş
ekranında) FRIDAY'i sessiz çalıştırır: telefon (Tailscale), Telegram, hatırlatıcılar, faturalar.

Görev Zamanlayıcı bunu açılışta ve 5 dakikada bir sahibin hesabıyla (oturum açmadan, S4U) başlatır
(install_background_service.ps1). Sahip oturum açınca bu servis kapanır ve tepsideki normal FRIDAY devralır.
Servis oturum 0'da çalışır: ekran, kamera, mikrofon yoktur; winsession bunu "arka plan modu" sayar.
"""
import os
import socket
import sys
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
LOG = BASE / "friday_servis.log"
LOCK_ADDR = ("127.0.0.1", 8767)  # tray.py bu kilidi görürse servis kapanana kadar bekler
CHECK_SEC = 3


def load_env():
    """Görev Zamanlayıcı kullanıcı ortam değişkenlerini (FRIDAY_REMOTE_HOSTS...) her zaman yüklemez: kayıt defterinden
    ve kurulumun yazdığı servis_env.json'dan tamamla."""
    import json
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            i = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(k, i)
                except OSError:
                    break
                if name.upper().startswith("FRIDAY_") and name not in os.environ:
                    os.environ[name] = str(val)
                i += 1
    except OSError:
        pass
    try:
        for name, val in json.loads((BASE / "servis_env.json").read_text(encoding="utf-8-sig")).items():
            os.environ.setdefault(name, str(val))
    except (OSError, ValueError):
        pass


def main():
    os.chdir(BASE)
    load_env()
    sys.path.insert(0, str(BASE))
    import winsession
    if winsession.owner_logged_in():
        return 0  # sahip oturumda: tepsideki FRIDAY çalışıyor ya da birazdan başlayacak
    lock = socket.socket()
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        lock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        lock.bind(LOCK_ADDR)
        lock.listen(1)
    except OSError:
        return 0  # servis zaten çalışıyor
    sys.stdout = sys.stderr = open(LOG, "a", encoding="utf-8", buffering=1)
    print(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] FRIDAY servis modu başladı (sahip oturumda değil).", flush=True)

    def hand_over():  # sahip oturum açınca kapan: tepsideki FRIDAY veritabanını ve portu alsın
        while True:
            time.sleep(CHECK_SEC)
            if winsession.owner_logged_in():
                print(f"[{time.strftime('%H:%M:%S')}] Sahip oturum açtı, servis kapanıyor.", flush=True)
                os._exit(0)  # beyin (llama-server) açık kalır; tepsideki FRIDAY onu yeniden kullanır
    threading.Thread(target=hand_over, daemon=True).start()

    import friday
    friday.BACKGROUND.set()
    return friday.main(["tray", "--yuzsuz"])  # tray: pencere açılmaz; --yuzsuz: kamera yok; ses modu yok


if __name__ == "__main__":
    raise SystemExit(main())
