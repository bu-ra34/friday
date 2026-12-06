"""Telefon <-> PC köprüsünün ortak protokolü (iki taraf da bu dosyayı kullanır; deploy telefona kopyalar).

Protokol (sadece standart kütüphane):
- Her istek HTTP POST + JSON gövde. Başlıklar: X-Bridge-Ts (unix sn), X-Bridge-Nonce (rastgele hex),
  X-Bridge-Sig = HMAC-SHA256(gizli, "METHOD\\nPATH\\nTS\\nNONCE\\nsha256(gövde)") hex.
- Sunucu: kaynak IP özel ağ (192.168/10/172.16-31, IPv6 ULA/link-local) ya da loopback değilse 403; zaman farkı
  WINDOW sn'den büyükse, imza tutmuyorsa ya da nonce daha önce görüldüyse (tekrar saldırısı) 401.
- Cevap da imzalanır ("RESP\\n<istek nonce'u>\\nsha256(gövde)"): istemci sahte sunucuyu reddeder.
- Uçlar: /ping, /do {"action","arg"} (sadece izinli adlandırılmış işler), /sync {"facts":[...],"episodes":[...]}.
- Keşif: her taraf BEACON_PORT'a UDP yayını atar: {"friday": "pc"|"phone", "port", "ts", "sig"} (imzalı, eski
  ya da imzasız yayın yok sayılır). Bulunamazsa ortamdaki sabit IP (FRIDAY_PC_HOST / FRIDAY_PHONE_HOST) kullanılır.
Gizli anahtar asla loglanmaz/yazdırılmaz."""
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import socket
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PC_PORT = 8780
PHONE_PORT = 8781
BEACON_PORT = 8782
WINDOW = 60          # sn: izin verilen saat farkı (nonce'lar bu kadar tutulur)
MAX_BODY = 256_000
BEACON_EVERY = 10
SECRET_FILE = "bridge_secret.txt"


# --- Gizli anahtar ------------------------------------------------------------------------------------------
def make_secret(path):
    """Bir kez: yoksa 32 baytlık rastgele anahtar yazar. Var olanı değiştirmez. Yolu döndürür (içeriği değil)."""
    p = Path(path)
    if not p.exists():
        p.write_text(secrets.token_hex(32), encoding="ascii")
    return p


def load_secret(path):
    p = Path(path)
    if not p.is_file():
        return None
    s = p.read_text(encoding="ascii").strip()
    return s.encode() if len(s) >= 32 else None


# --- İmza ---------------------------------------------------------------------------------------------------
def _digest(body):
    return hashlib.sha256(body).hexdigest()


def sign(secret, method, path, ts, nonce, body):
    msg = f"{method}\n{path}\n{ts}\n{nonce}\n{_digest(body)}".encode()
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def sign_response(secret, nonce, body):
    return hmac.new(secret, f"RESP\n{nonce}\n{_digest(body)}".encode(), hashlib.sha256).hexdigest()


class Nonces:
    """Görülen nonce'lar (WINDOW*2 sn tutulur): aynı istek ikinci kez kabul edilmez."""

    def __init__(self):
        self.seen, self.lock = {}, threading.Lock()

    def fresh(self, nonce, now):
        with self.lock:
            for n, t in list(self.seen.items()):
                if now - t > WINDOW * 2:
                    del self.seen[n]
            if nonce in self.seen:
                return False
            self.seen[nonce] = now
            return True


def private_ip(ip):
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if getattr(a, "ipv4_mapped", None):
        a = a.ipv4_mapped
    return a.is_loopback or (a.is_private and not a.is_unspecified) or a.is_link_local


def check(secret, nonces, method, path, headers, body, now=None):
    """None = geçerli; aksi halde ret sebebi (kısa metin)."""
    now = time.time() if now is None else now
    ts, nonce, sig = (headers.get(h, "") for h in ("X-Bridge-Ts", "X-Bridge-Nonce", "X-Bridge-Sig"))
    try:
        if abs(now - float(ts)) > WINDOW:
            return "zaman aşımı"
    except ValueError:
        return "zaman yok"
    if not re.fullmatch(r"[0-9a-f]{16,64}", nonce or ""):
        return "nonce yok"
    if not hmac.compare_digest(sign(secret, method, path, ts, nonce, body), sig or ""):
        return "imza geçersiz"
    if not nonces.fresh(nonce, now):
        return "tekrar"
    return None


# --- Sunucu -------------------------------------------------------------------------------------------------
class BridgeServer(ThreadingHTTPServer):
    """actions: ad -> fn(arg) -> str (izin listesi). on_sync: fn(gelen dict) -> dict (karşı tarafa gidecek)."""
    daemon_threads = True

    def __init__(self, addr, secret, actions, on_sync=None, name="?"):
        super().__init__(addr, _Handler)
        self.secret, self.actions, self.on_sync, self.name = secret, actions, on_sync, name
        self.nonces = Nonces()
        self.on_peer = None  # fn(ip): doğrulanmış bir istek geldi (keşifsiz de karşı tarafı öğrenir)


class _Handler(BaseHTTPRequestHandler):
    server_version = "FridayBridge/1"

    def log_message(self, *a):  # başlıklar (imza) loglanmaz
        pass

    def _send(self, code, obj, nonce=""):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if nonce:
            self.send_header("X-Bridge-Sig", sign_response(self.server.secret, nonce, body))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send(405, {"error": "POST"})

    def do_POST(self):
        srv = self.server
        if not private_ip(self.client_address[0]):
            return self._send(403, {"error": "özel ağ değil"})
        if (self.headers.get("Transfer-Encoding") or "").strip():
            self.close_connection = True
            return self._send(411, {"error": "Content-Length gerekli"})
        try:
            n = int(self.headers.get("Content-Length", 0))
        except ValueError:
            n = -1
        if n < 0:
            return self._send(411, {"error": "Content-Length gerekli"})
        if n > MAX_BODY:
            return self._send(413, {"error": "boyut"})
        body = self.rfile.read(n)
        why = check(srv.secret, srv.nonces, "POST", self.path, self.headers, body)
        if why:
            return self._send(401, {"error": why})
        nonce = self.headers["X-Bridge-Nonce"]
        if srv.on_peer:
            srv.on_peer(self.client_address[0])
        try:
            req = json.loads(body or b"{}")
        except ValueError:
            return self._send(400, {"error": "json"}, nonce)
        if not isinstance(req, dict):
            return self._send(400, {"error": "json"}, nonce)
        if self.path == "/ping":
            return self._send(200, {"ok": True, "name": srv.name}, nonce)
        if self.path == "/do":
            fn = srv.actions.get(str(req.get("action", "")))
            if not fn:
                return self._send(400, {"error": "izinsiz işlem", "allowed": sorted(srv.actions)}, nonce)
            try:
                return self._send(200, {"ok": True, "result": str(fn(str(req.get("arg", ""))))[:8000]}, nonce)
            except Exception as e:
                return self._send(200, {"ok": False, "result": f"Hata: {e}"}, nonce)
        if self.path == "/sync" and srv.on_sync:
            return self._send(200, srv.on_sync(req), nonce)
        return self._send(404, {"error": "yok"}, nonce)


def serve(secret, actions, port, host="0.0.0.0", on_sync=None, name="?"):
    """Arka planda çalışan sunucuyu başlatır ve döndürür (srv.shutdown() durdurur)."""
    srv = BridgeServer((host, port), secret, actions, on_sync, name)
    threading.Thread(target=srv.serve_forever, name=f"bridge-{name}", daemon=True).start()
    return srv


# --- İstemci ------------------------------------------------------------------------------------------------
def call(host, port, secret, path, obj=None, timeout=20):
    """İmzalı POST; cevabın imzası da doğrulanır. Dönüş: dict. Hata: RuntimeError (kısa Türkçe)."""
    body = json.dumps(obj or {}, ensure_ascii=False).encode()
    ts, nonce = str(int(time.time())), secrets.token_hex(16)
    host_ = f"[{host}]" if ":" in host else host
    req = urllib.request.Request(f"http://{host_}:{port}{path}", data=body, method="POST", headers={
        "Content-Type": "application/json", "X-Bridge-Ts": ts, "X-Bridge-Nonce": nonce,
        "X-Bridge-Sig": sign(secret, "POST", path, ts, nonce, body)})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data, sig = r.read(), r.headers.get("X-Bridge-Sig", "")
    except urllib.error.HTTPError as e:  # imzalı 4xx (ör. izinsiz işlem) normal cevaptır; imzasız = kimlik reddi
        data, sig = e.read(), e.headers.get("X-Bridge-Sig", "")
        if not sig:
            raise RuntimeError(f"köprü reddetti ({e.code})") from None
    except OSError as e:
        raise RuntimeError(f"karşı tarafa ulaşılamadı ({e})") from None
    if not hmac.compare_digest(sign_response(secret, nonce, data), sig):
        raise RuntimeError("cevap imzası geçersiz")
    return json.loads(data)


# --- Keşif (UDP yayını) -------------------------------------------------------------------------------------
def beacon_bytes(secret, role, port, now=None):
    ts = str(int(time.time() if now is None else now))
    sig = hmac.new(secret, f"BEACON\n{role}\n{port}\n{ts}".encode(), hashlib.sha256).hexdigest()
    return json.dumps({"friday": role, "port": port, "ts": ts, "sig": sig}).encode()


def parse_beacon(secret, data, now=None):
    """Geçerli yayın -> (rol, port); aksi halde None."""
    try:
        b = json.loads(data)
        role, port, ts = str(b["friday"]), int(b["port"]), str(b["ts"])
        good = hmac.new(secret, f"BEACON\n{role}\n{port}\n{ts}".encode(), hashlib.sha256).hexdigest()
        if hmac.compare_digest(good, str(b["sig"])) and abs((time.time() if now is None else now) - int(ts)) <= WINDOW:
            return role, port
    except (ValueError, KeyError, TypeError):
        pass
    return None


class Peer:
    """Karşı tarafın adresi: yayından, doğrulanmış istekten ya da sabit IP'den. on_new(ip) yeni/değişen adreste."""

    def __init__(self, want_role, default_port, fixed_host="", on_new=None):
        self.want, self.port, self.host, self.seen = want_role, default_port, fixed_host or "", 0.0
        self.on_new, self.lock = on_new, threading.Lock()

    def update(self, host, port=None):
        if not private_ip(host):
            return
        with self.lock:
            changed = host != self.host
            self.host, self.seen = host, time.time()
            if port:
                self.port = port
        if changed and self.on_new:
            threading.Thread(target=self.on_new, args=(host,), daemon=True).start()

    def addr(self):
        return (self.host, self.port) if self.host else None


def start_beacon(secret, role, port, peer, stop=None, every=BEACON_EVERY):
    """Kendini yayınlar ve karşı tarafın yayınını dinler (iki daemon iş parçacığı)."""
    stop = stop or threading.Event()

    def send():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        while not stop.is_set():
            try:
                s.sendto(beacon_bytes(secret, role, port), ("255.255.255.255", BEACON_PORT))
            except OSError:
                pass
            stop.wait(every)

    def listen():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("", BEACON_PORT))
        except OSError:
            return
        s.settimeout(2)
        while not stop.is_set():
            try:
                data, (ip, _) = s.recvfrom(2048)
            except OSError:
                continue
            got = parse_beacon(secret, data)
            if got and got[0] == peer.want:
                peer.update(ip, got[1])

    for fn in (send, listen):
        threading.Thread(target=fn, name=f"beacon-{role}", daemon=True).start()
    return stop


# --- Ortak hafıza birleştirme -------------------------------------------------------------------------------
_FOLD = str.maketrans("çğıöşüâîû", "cgiosuaiu")


def _norm(text):
    t = str(text).lower().replace("̇", "").translate(_FOLD)
    return " ".join(re.sub(r"[^\w\s]", " ", t).split())


def same(a, b):
    """Aynı bilgi mi: büyük/küçük harf, Türkçe harf ve noktalama farkı dışında metin birebir aynıysa.
    Benzerlik oranına bakılmaz: "Spotify çalışıyor" / "Spotify çalışmıyor" (0.97) ya da "salı 14:00" / "salı 15:00"
    (0.95) gibi farklı bilgiler aynı sayılıp biri diğerinin üzerine yazılıyor ya da sessizce atılıyordu."""
    return _norm(a) == _norm(b)


def merge(local, incoming):
    """local: [{"id", "text", "ts"}], incoming: [{"text", "ts"}].
    Aynısı (same) yoksa ekle; varsa son yazan kazanır (gelen ts daha yeni ve yazımı farklıysa güncelle).
    Farklı bilgiler, birbirine ne kadar benzerse benzesin, ayrı kayıt olarak kalır: eşitleme bilgi kaybettirmez.
    Dönüş: (eklenecekler [(text, ts)], güncellenecekler [(id, text, ts)])."""
    rows = [dict(r) for r in local]
    inserts, updates = [], []
    for item in incoming:
        text, ts = " ".join(str(item.get("text", "")).split()), str(item.get("ts") or "")
        if not text:
            continue
        hit = next((r for r in rows if same(r["text"], text)), None)
        if hit is None:
            inserts.append((text, ts))
            rows.append({"id": None, "text": text, "ts": ts})
        elif ts > str(hit["ts"] or "") and text != hit["text"]:
            if hit["id"] is not None:
                updates.append((hit["id"], text, ts))
            hit.update(text=text, ts=ts)
    return inserts, updates
