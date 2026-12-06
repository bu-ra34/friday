"""FRIDAY telefon PWA sunucusu (`http://127.0.0.1:8784`).
Salt Python 3 standart kütüphanesiyle çalışır; statik PWA dosyalarını sunar ve
`/api/status`, `/api/chat`, `/api/pc`, `/api/phone`, `/api/listen` uçlarını sağlar."""
import importlib
import inspect
import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

PWA_PORT = 8784
PWA_DIR = Path(__file__).resolve().parent / "pwa"
MAX_BODY = 32768

_HERE = Path(__file__).resolve().parent
_STATE = {"server": None, "thread": None}
_LOCK = threading.Lock()

_STATIC_ROUTES = {
    "/": ("index.html", "text/html; charset=utf-8", {"Cache-Control": "no-store"}),
    "/index.html": ("index.html", "text/html; charset=utf-8", {"Cache-Control": "no-store"}),
    "/manifest.json": ("manifest.json", "application/manifest+json; charset=utf-8", {"Cache-Control": "no-cache"}),
    "/sw.js": ("sw.js", "application/javascript; charset=utf-8",
               {"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"}),
    "/icon-192.png": ("icon-192.png", "image/png", {"Cache-Control": "public, max-age=86400"}),
    "/icon-512.png": ("icon-512.png", "image/png", {"Cache-Control": "public, max-age=86400"}),
}
_PHONE_FALLBACK_ACTIONS = frozenset({"volume", "brightness", "wifi", "open_app", "vibrate"})
_PC_OFFLINE_MSG = "Bilgisayar köprüsü şu an bağlı değil (PC'de FRIDAY açık ve aynı Wi-Fi'da mı?)."


def _load_mod(name):
    """`bridge` veya `phone` modülünü tembel ve güvenli biçimde yükler."""
    pkg_name = f"{__package__}.{name}" if __package__ else ""
    for key in (name, pkg_name):
        if key and key in sys.modules:
            return sys.modules[key]
    for candidate in (name, pkg_name):
        if not candidate:
            continue
        try:
            return importlib.import_module(candidate)
        except Exception:
            pass
    here_str = str(_HERE)
    if here_str not in sys.path:
        sys.path.append(here_str)
    try:
        return importlib.import_module(name)
    except Exception:
        return None


def _bridge():
    return _load_mod("bridge")


def _phone():
    return _load_mod("phone")


def _tr_lower(text):
    return str(text).replace("İ", "i").replace("I", "ı").lower()


def _pc_peer_info(br):
    """`(pc_connected, pc_addr_str_or_none)` döndürür; hata fırlatmaz."""
    if br is None:
        return False, None
    try:
        state = getattr(br, "STATE", None) or {}
        peer = state.get("peer")
        if peer is None:
            return False, None
        addr_attr = getattr(peer, "addr", None)
        addr = addr_attr() if callable(addr_attr) else addr_attr
        if isinstance(addr, (tuple, list)) and len(addr) >= 2 and addr[0]:
            return True, f"{addr[0]}:{addr[1]}"
        if isinstance(addr, str) and addr.strip():
            return True, addr.strip()
    except Exception:
        pass
    return False, None


def _safe_str(fn, fallback):
    if not callable(fn):
        return fallback
    try:
        res = fn()
        return str(res) if res is not None else fallback
    except Exception:
        return fallback


def _get_wifi(ph):
    if ph is None:
        return "Wi-Fi bilgisi alınamadı."
    wifi_fn = getattr(ph, "wifi", None)
    if callable(wifi_fn):
        return _safe_str(wifi_fn, "Wi-Fi bilgisi alınamadı.")
    run_fn = getattr(ph, "_run", None)
    if callable(run_fn):
        try:
            ok, out = run_fn(["termux-wifi-connectioninfo"], timeout=5)
            if ok and out:
                info = json.loads(out)
                ssid = str(info.get("ssid") or "").strip('"')
                ip = str(info.get("ip") or "").strip()
                state = str(info.get("supplicant_state") or "").upper()
                if ssid and ssid != "<unknown ssid>":
                    return f"Wi-Fi: {ssid}" + (f" ({ip})" if ip else "")
                if state:
                    return f"Wi-Fi: {state.lower()}"
        except Exception:
            pass
    return "Wi-Fi bilgisi alınamadı."


def _brightness_fallback(ph, arg):
    run_fn = getattr(ph, "_run", None)
    if not callable(run_fn):
        return None
    raw = _tr_lower(arg).strip()
    if raw in ("", "auto", "oto", "otomatik"):
        val = "auto"
    else:
        try:
            pct = float(re.sub(r"[^\d.,]", "", raw).replace(",", ".") or "0")
        except ValueError:
            return "Parlaklık değeri 0-100 arası sayı veya 'oto' olmalı."
        pct = max(0.0, min(100.0, pct))
        val = str(int(round(pct * 255 / 100)))
    ok, out = run_fn(["termux-brightness", val])
    if ok:
        return "Ekran parlaklığı otomatik yapıldı." if val == "auto" else f"Ekran parlaklığı %{int(round(pct))} yapıldı."
    return f"Parlaklık ayarlanamadı: {out[:200]}"


def _vibrate_fallback(ph, arg):
    run_fn = getattr(ph, "_run", None)
    if not callable(run_fn):
        return None
    ms = 400
    raw = str(arg or "").strip()
    if raw.isdigit():
        ms = max(50, min(5000, int(raw)))
    ok, out = run_fn(["termux-vibrate", "-d", str(ms), "-f"])
    return f"Telefon titretildi ({ms} ms)." if ok else f"Titreşim çalıştırılamadı: {out[:200]}"


def _call_phone_fn(fn, arg):
    try:
        sig = inspect.signature(fn)
        positional = [
            p for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
        if positional or has_varargs:
            return fn(arg)
        return fn()
    except (TypeError, ValueError):
        return fn(arg) if arg else fn()


def _local_offline_reply(text, ph):
    low = _tr_lower(text).strip()
    if re.search(r"\b(pil|pilim|pili|batarya|bataryam|şarj|sarj)\b", low):
        if ph is not None and callable(getattr(ph, "battery", None)):
            return _safe_str(ph.battery, "Pil bilgisi alınamadı.")
        return "Pil bilgisi şu an alınamıyor."
    if re.search(r"\b(fener|feneri|el\s+feneri|flaş|flas)\b", low):
        if re.search(r"\b(kapat|kapa|söndür|sondur|dur|off)\b", low):
            if ph is not None and callable(getattr(ph, "flashlight", None)):
                return _safe_str(lambda: ph.flashlight(False), "Fener kapatılamadı.")
            return "Fener komutu şu an kullanılamıyor."
        if re.search(r"\b(aç|ac|yak|on)\b", low):
            if ph is not None and callable(getattr(ph, "flashlight", None)):
                return _safe_str(lambda: ph.flashlight(True), "Fener açılamadı.")
            return "Fener komutu şu an kullanılamıyor."
    return None


def _status_payload():
    br = _bridge()
    ph = _phone()
    pc_connected, pc_addr = _pc_peer_info(br)
    battery = _safe_str(getattr(ph, "battery", None), "Pil bilgisi alınamadı.") if ph is not None else "Pil bilgisi alınamadı."
    volume = _safe_str(getattr(ph, "volume", None), "Ses bilgisi alınamadı.") if ph is not None else "Ses bilgisi alınamadı."
    wifi = _get_wifi(ph)
    return {
        "ok": True,
        "pc_connected": pc_connected,
        "pc_addr": pc_addr,
        "battery": battery,
        "volume": volume,
        "wifi": wifi,
    }


def _handle_chat(data):
    text = str(data.get("text") or "").strip()
    if not text:
        return 400, {"ok": False, "error": "Mesaj boş olamaz."}
    speak = bool(data.get("speak", False))
    br = _bridge()
    ph = _phone()
    pc_connected, _ = _pc_peer_info(br)

    if pc_connected and br is not None and callable(getattr(br, "pc_do", None)):
        try:
            reply = br.pc_do("ask", text)
        except Exception as e:
            reply = f"Bilgisayara ulaşılamadı: {e}"
    else:
        local = _local_offline_reply(text, ph)
        reply = local if local is not None else _PC_OFFLINE_MSG

    reply = "" if reply is None else str(reply).strip()
    if speak and reply and ph is not None and callable(getattr(ph, "speak", None)):
        try:
            ph.speak(reply)
        except Exception:
            pass
    return 200, {"ok": True, "reply": reply}


def _handle_pc(data):
    action = str(data.get("action") or "").strip()
    if not action:
        return 400, {"ok": False, "error": "Eylem belirtilmedi."}
    arg = "" if data.get("arg") is None else str(data.get("arg"))
    br = _bridge()
    if br is None or not callable(getattr(br, "pc_do", None)):
        return 503, {"ok": False, "error": "Bilgisayar köprüsü kullanılamıyor."}
    try:
        res = br.pc_do(action, arg)
    except Exception as e:
        return 500, {"ok": False, "error": f"PC komutu başarısız: {e}"}
    return 200, {"ok": True, "result": "" if res is None else str(res)}


def _handle_phone(data):
    action = str(data.get("action") or "").strip()
    arg = "" if data.get("arg") is None else str(data.get("arg"))
    if not action:
        return 400, {"ok": False, "error": "Bilinmeyen telefon komutu."}

    br = _bridge()
    ph = _phone()
    actions = getattr(br, "ACTIONS", None) if br is not None else None
    fn = actions.get(action) if isinstance(actions, dict) else None
    if callable(fn):
        try:
            res = fn(arg)
        except Exception as e:
            return 500, {"ok": False, "error": f"Telefon komutu hatası: {e}"}
        return 200, {"ok": True, "result": "" if res is None else str(res)}

    if action in _PHONE_FALLBACK_ACTIONS and ph is not None:
        fallback_fn = getattr(ph, action, None)
        try:
            if callable(fallback_fn):
                res = _call_phone_fn(fallback_fn, arg)
                return 200, {"ok": True, "result": "" if res is None else str(res)}
            if action == "brightness":
                res = _brightness_fallback(ph, arg)
                if res is not None:
                    return 200, {"ok": True, "result": res}
            elif action == "wifi":
                return 200, {"ok": True, "result": _get_wifi(ph)}
            elif action == "vibrate":
                res = _vibrate_fallback(ph, arg)
                if res is not None:
                    return 200, {"ok": True, "result": res}
        except Exception as e:
            return 500, {"ok": False, "error": f"Telefon komutu hatası: {e}"}

    return 400, {"ok": False, "error": "Bilinmeyen telefon komutu."}


def _handle_listen():
    ph = _phone()
    if ph is None or not callable(getattr(ph, "listen", None)):
        return 200, {"ok": False, "text": ""}
    try:
        text = str(ph.listen() or "").strip()
    except Exception:
        text = ""
    return 200, {"ok": bool(text), "text": text}


def _extra_hosts():
    """Yerel adres dışında kabul edilen adresler: FRIDAY_PWA_HOSTS (virgüllü), ör. Tailscale adı
    `bilgisayar.tailnet.ts.net`. Tailscale yalnız senin cihazlarına açık özel ağdır; genel internete açılmaz."""
    import os
    return {h.strip().lower() for h in os.environ.get("FRIDAY_PWA_HOSTS", "").split(",") if h.strip()}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def _port(self):
        return self.server.server_address[1]

    def _check_host(self):
        port = self._port()
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}") and host not in _extra_hosts():
            self._send_json(403, {"ok": False, "error": "Geçersiz Host başlığı."})
            return False
        return True

    def _check_origin(self):
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        port = self._port()
        o = origin.strip().lower()
        if o not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}") and                 urlsplit(o).netloc not in _extra_hosts():
            self._send_json(403, {"ok": False, "error": "Geçersiz Origin başlığı."})
            return False
        return True

    def _send_bytes(self, status, body, content_type, extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8", {"Cache-Control": "no-store"})

    def _read_json(self):
        te = (self.headers.get("Transfer-Encoding") or "").strip().lower()
        if te and te != "identity":
            return None, 400, "Desteklenmeyen Transfer-Encoding."
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            length = 0
        else:
            try:
                length = int(raw_len)
            except ValueError:
                return None, 400, "Geçersiz Content-Length."
            if length < 0:
                return None, 400, "Geçersiz Content-Length."
            if length > MAX_BODY:
                return None, 413, "İstek gövdesi çok büyük."
        raw = self.rfile.read(length) if length else b""
        if len(raw) > MAX_BODY:
            return None, 413, "İstek gövdesi çok büyük."
        if not raw.strip():
            return {}, None, None
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None, 400, "Geçersiz JSON."
        if not isinstance(obj, dict):
            return None, 400, "JSON nesne olmalı."
        return obj, None, None

    def do_GET(self):
        if not self._check_host():
            return
        path = urlsplit(self.path).path
        if path in _STATIC_ROUTES:
            fname, ctype, headers = _STATIC_ROUTES[path]
            fpath = PWA_DIR / fname
            try:
                data = fpath.read_bytes()
            except OSError:
                self._send_json(404, {"ok": False, "error": "Dosya bulunamadı."})
                return
            self._send_bytes(200, data, ctype, headers)
            return
        if path == "/api/status":
            self._send_json(200, _status_payload())
            return
        self._send_json(404, {"ok": False, "error": "Bulunamadı."})

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        if not self._check_host() or not self._check_origin():
            return
        path = urlsplit(self.path).path
        data, err_code, err_msg = self._read_json()
        if err_code is not None:
            self._send_json(err_code, {"ok": False, "error": err_msg})
            return

        if path == "/api/chat":
            status, payload = _handle_chat(data)
        elif path == "/api/pc":
            status, payload = _handle_pc(data)
        elif path == "/api/phone":
            status, payload = _handle_phone(data)
        elif path == "/api/listen":
            status, payload = _handle_listen()
        else:
            status, payload = 404, {"ok": False, "error": "Bulunamadı."}
        self._send_json(status, payload)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _is_alive(srv):
    if srv is None:
        return False
    try:
        return srv.fileno() != -1
    except Exception:
        return False


def start(port=PWA_PORT):
    """PWA HTTP sunucusunu `127.0.0.1` üzerinde arka plan iş parçacığında başlatır (idempotent)."""
    with _LOCK:
        existing = _STATE["server"]
        if _is_alive(existing):
            return existing
        srv = _Server(("127.0.0.1", port), _Handler)
        t = threading.Thread(target=srv.serve_forever, name="friday-pwa", daemon=True)
        t.start()
        _STATE["server"] = srv
        _STATE["thread"] = t
        return srv


if __name__ == "__main__":
    server = start()
    actual_port = server.server_address[1]
    print(f"FRIDAY PWA sunucusu çalışıyor: http://127.0.0.1:{actual_port}")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        server.shutdown()
        server.server_close()
