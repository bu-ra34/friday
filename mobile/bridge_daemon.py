"""FRIDAY telefon köprüsü arka plan servisi (Termux / Termux:Boot, LLM yüklemez, ~15 MB RAM).

Başlatma: python bridge_daemon.py
"""
import os
import signal
import socket
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
os.chdir(HERE)

import bridge  # noqa: E402
import pwa_server  # noqa: E402

LOCK_PORT = 8783


def main():
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        sys.exit(0)  # zaten çalışıyor

    srv = bridge.start()
    if srv is None:
        print("bridge_secret.txt bulunamadı; köprü başlatılmadı.", file=sys.stderr, flush=True)
        sys.exit(1)
    pwa_srv = pwa_server.start()

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, lambda *_: stop.set())
        except (OSError, ValueError):
            pass

    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] FRIDAY telefon köprüsü hazır (port {bridge.proto.PHONE_PORT}).",
          flush=True)
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] FRIDAY mobil uygulama hazır (http://127.0.0.1:{pwa_server.PWA_PORT}).",
          flush=True)
    try:
        while not stop.is_set():
            stop.wait(60)
    finally:
        pwa_srv.shutdown()
        pwa_srv.server_close()
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    main()
