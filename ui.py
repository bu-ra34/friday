"""FRIDAY görsel arayüzü: yerel HTTP sunucusu + olay yayını (Server-Sent Events). Sadece standart kütüphane.

Pencere http://127.0.0.1:<port>/?t=<jeton> adresiyle açılır (Edge uygulama modu); sayfa ui/index.html.
  GET  /                 sayfa. Jeton içermez: başka bir site sayfayı çekse de jetonu öğrenemez.
  GET  /api/events?t=    olaylar: önce "history" (+ o anki durum, kamera ve kartlar), sonra canlı olaylar, 15 sn'de bir "ping"
  GET  /api/media/<id>?t= panel görüntüsü (add_media ile eklenen son 20 JPEG/PNG; sadece bellekte)
  POST /api/send         {"text"}: sahibin klavyeden yazdığı gibi işlenir (klavye kuralı geçerli)
  POST /api/mic          bir sesli tur (konsolda Enter'a basmak gibi)
  POST /api/stop         konuşmayı keser
  POST /api/proposal     {"id","status":"approved"|"rejected"|"revert"}: idle.py önerisi (onay = testli diff commit, revert = geri al)
  POST /api/confirm      {"id","ok","remember"?}: onay kartının cevabı ("confirm" olayı: riskli ya da güvenilmez içerik sonrası komut)
  POST /api/overhear     {"on":true|false}: "Dinleyip düşünme" (overhear) yakalamasını açar/kapatır
  POST /api/overhear_fact {"id","ok"}: duyulan bilginin onayı ("overheard_facts" olayı): ok=true hafızaya yazar, false siler
  POST /api/action       {"action","args"}: arayüzden doğrudan hızlı kontroller (müzik, mail, takvim, telefon, PC, kod)
  GET  /api/memory?t=    "FRIDAY benim hakkımda ne biliyor?": {"facts","episodes","timeline"} (memview.py, salt okunur)
  POST /api/memory/update {"id","text"} / POST /api/memory/delete {"id"}: kayıtlı bir bilgiyi düzenler / siler
  GET  /api/hud/<system|net|today|news|weather|fx|invoices|status|commands>?t= ve GET/POST /api/hud/layout (hud.py)
  POST /api/feedback     {"user_text","reply","rating":1|-1,"comment"?}: 👍/👎 (feedback.py, `feedback` tablosu)
  GET  /api/update?t=    son sürüm bilgisi (updater.py); GET /api/update/apk?t= son sürümün APK'sı (PC GitHub'dan aktarır)
  POST /api/update/plan | /apply {"confirm":true,"version"} | /undo {"confirm":true}: bilgisayarın tek tuş
                         güncellemesi (selfupdate.py); yalnız 127.0.0.1'deki pencereden, uzak/telefon isteği 403
  POST /api/phone/hello  {"cid"}: telefon uygulaması (APK) çevrimiçi; POST /api/phone/result {"id","result"}: phone_cmd cevabı
  GET  /api/phone/poll?t=&cid= APK arka plan servisinin uzun yoklaması (≤25 sn bekler): {"cmds":[{id,action,arg}]}
  POST /api/phone/call {"event": start|heard|audio|end|error, ...}: telefon araması konuşma döngüsü (calls.py)
Güvenlik: sunucu sadece 127.0.0.1'de. Her /api isteği jeton ister (olaylarda ?t=, POST'ta X-Friday-Token).
Host sadece 127.0.0.1:<port> / localhost:<port> (DNS rebinding: kötü bir site kendi alan adını 127.0.0.1'e
çevirip istek atamasın); POST'ta Origin varsa aynı adres olmalı (CSRF). CORS başlığı hiç gönderilmez.
"""
import base64
import collections
import json
import os
import queue
import re
import secrets
import select
import shutil
import socket
import socketserver
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

PAGE = Path(__file__).parent / "ui" / "index.html"
PORTS = range(8770, 8780)  # 8770 doluysa sıradaki
MAX_BODY = 16 * 1024
MAX_UPLOAD_BODY = 24 * 1024 * 1024
HUD_LAYOUT_BODY = 200 * 1024 + 1024  # hud.MAX_LAYOUT + zarf payı
CALL_BODY = 1400 * 1024  # /api/phone/call: ≤30 sn 16 kHz PCM16, base64 (calls.MAX_AUDIO_BYTES)
PING_SEC = 15
HISTORY = 100      # pencere açılınca gösterilen son mesajlar (~50 soru-cevap)
QUEUE_MAX = 2000   # takılan pencerenin bekleyen olayları (seviye saniyede 20 gelir); dolarsa bağlantısı kesilir
MEDIA_MAX = 20     # bellekte tutulan son panel görüntüsü
MEDIA_TYPES = ("image/jpeg", "image/png")
MISSING = ("<!doctype html><meta charset=utf-8><title>FRIDAY</title>"
           "<body style='font-family:sans-serif;background:#111;color:#ddd;padding:2em'>"
           "<h1>FRIDAY</h1><p>Arayüz dosyası (ui/index.html) bulunamadı.</p>").encode("utf-8")

# friday.py doldurur. send(text) / mic(): None = kabul edildi, metin = reddedildi (403, metin kullanıcıya gösterilir)
handlers = {}

_server = None
_token = None
_port = None
_lock = threading.Lock()  # istemciler, geçmiş ve durum birden çok iş parçacığından değişir
_clients = set()          # her pencerenin olay kuyruğu
_history = collections.deque(maxlen=HISTORY)
_now = {"base": "idle", "speaking": False, "state": "idle", "presence": None, "cards": None, "proposals": None,
        "confirm": None,  # confirm: cevap bekleyen onay kartı (sonradan açılan / yeniden bağlanan pencere de görsün)
        "overhear": None,
        "telemetry": None,
        "overheard_facts": None,  # onay bekleyen overhear bilgileri (sonradan açılan pencere de görsün)
        "chat": None,
        "effort": None,
        "update": None}  # update: son "update_available" olayı (updater.py), sonradan açılan pencere de görsün
_inner = collections.deque(maxlen=30)  # idle.py inner-voice events: shown to windows opened later
_media = collections.OrderedDict()  # id -> (mime, bayt); en eskisi atılır


def _encode(event):
    return ("data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode("utf-8")


PING = _encode({"type": "ping"})


def url():
    """Pencerenin açılacağı adres (jetonlu); sunucu kapalıysa None."""
    return f"http://127.0.0.1:{_port}/?t={_token}" if _server is not None else None


def clients():
    with _lock:
        return len(_clients)


def add_media(data, mime="image/jpeg"):
    """Panel görüntüsünü bellekte saklar (son MEDIA_MAX), sayfanın jetonla çekeceği adresi döndürür."""
    if mime not in MEDIA_TYPES:
        raise ValueError(f"desteklenmeyen tür: {mime}")
    key = secrets.token_hex(8)
    with _lock:
        _media[key] = (mime, bytes(data))
        while len(_media) > MEDIA_MAX:
            _media.popitem(last=False)
    return f"/api/media/{key}"


def _compose(state):
    """Görünen durum: FRIDAY konuşurken "speaking", yoksa ana döngünün durumu (idle/listening/thinking).
    voice.Speaker "speaking" ve kuyruğu boşalınca "spoken" yollar; ikisi aynı anda sürebilir (cevap akarken okunur).
    Değişmediyse None."""
    if state == "speaking":
        _now["speaking"] = True
    elif state == "spoken":
        _now["speaking"] = False
    else:
        _now["base"] = state
    shown = "speaking" if _now["speaking"] else _now["base"]
    if shown == _now["state"]:
        return None
    _now["state"] = shown
    return {"type": "state", "state": shown}


def _drop(q):
    """Takılan pencere: kuyruğunu boşaltıp kapatma işareti koyar (bağlantısı kendi iş parçacığında kapanır)."""
    _clients.discard(q)
    while True:
        try:
            q.get_nowait()
        except queue.Empty:
            break
    q.put_nowait(None)


def _broadcast(event):
    """Kilit altında çağrılır: olayı kodlayıp tüm bağlı pencerelerin kuyruğuna ekler."""
    if not _clients:
        return
    data = _encode(event)
    for q in list(_clients):
        try:
            q.put_nowait(data)
        except queue.Full:
            _drop(q)


# --- Telefon uygulaması (APK) komut kanalı ---------------------------------------------------------------------
# İki yol, her komut TEK birine gider (iki kez çalışmaz):
#  1) Arka plan servisi (APK 1.3+ LinkService): GET /api/phone/poll?t=&cid= uzun yoklama; istek komut gelene ya da
#     POLL_WAIT sn dolana kadar bekler, {"cmds":[{id,action,arg}]} döner. Uygulama kapalı / ekran kilitliyken de çalışır.
#  2) WebView sayfası (window.FridayAndroid): ~10 sn'de bir /api/phone/hello; komut "phone_cmd" olayıyla, sadece o
#     cid'li sayfaya. Yalnız servis çevrimdışıyken kullanılır.
# Cevap her iki yolda da POST /api/phone/result {"id","result"}.
PHONE_TTL = 30.0      # son hello / poll'dan bu kadar sn sonra telefon "çevrimdışı" sayılır
PHONE_TIMEOUT = 10.0  # komut cevabı için bekleme (whatsapp gönderimi daha uzun sürer: PHONE_SLOW)
PHONE_SLOW = {"whatsapp": 25.0, "instagram": 30.0, "screen": 15.0, "tap": 15.0, "type": 15.0, "back": 15.0,
              "scroll": 15.0, "wait": 15.0, "contact": 15.0}
POLL_WAIT = 25.0      # uzun yoklamanın en uzun beklemesi (Tailscale serve vekili için 30 sn'nin altında)
_phone = {"cid": None, "seen": 0.0, "wake": 0}  # wake: "aramaları cevapla" anahtarı değişti (yoklama dönsün)
_phone_wait = {}      # komut id -> [threading.Event, sonuç]
_pollers = {}         # servis cid -> {"seen": monotonic, "q": deque[komut]}
_phone_cv = threading.Condition(_lock)


def phone_hello(cid):
    with _lock:
        _phone.update(cid=str(cid)[:64], seen=time.monotonic())


def phone_wake():
    """Bekleyen uzun yoklamaları hemen döndürür (ör. "Aramaları FRIDAY cevaplasın" anahtarı PC'de değişti)."""
    with _phone_cv:
        _phone["wake"] += 1
        _phone_cv.notify_all()


def _live_poller():
    """Kilit altında: en son yoklayan çevrimiçi servisin cid'i ya da None."""
    now = time.monotonic()
    live = [(p["seen"], c) for c, p in _pollers.items() if now - p["seen"] < PHONE_TTL]
    return max(live)[1] if live else None


def phone_online():
    with _lock:
        if _server is None:
            return False
        web = _phone["cid"] is not None and time.monotonic() - _phone["seen"] < PHONE_TTL
        return web or _live_poller() is not None


def phone_poll(cid, wait=None):
    """Servisin uzun yoklaması: bekleyen komutları döndürür; yoksa komut gelene ya da süre dolana kadar bekler.
    Aynı cid'le iki yoklama aynı anda beklerse komutu yalnız biri alır."""
    cid = str(cid)[:64]
    wait = POLL_WAIT if wait is None else wait
    with _phone_cv:
        p = _pollers.setdefault(cid, {"seen": 0.0, "q": collections.deque()})
        p["seen"] = time.monotonic()
        deadline = p["seen"] + wait
        woke = _phone["wake"]
        while not p["q"] and _server is not None and _phone["wake"] == woke:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            _phone_cv.wait(left)
        cmds = list(p["q"])
        p["q"].clear()
        return cmds


def phone_result(cid, result):
    with _lock:
        slot = _phone_wait.get(cid)
        if slot is None:
            return False
        slot[1] = str(result)[:4000]  # ekran dökümü (screen) ~3000 karakter
    slot[0].set()
    return True


def _phone_profile():
    """Telefona sahip adı ve meşgulken atılacak SMS metni (PC kapalıyken de doğru metni kullansın)."""
    try:
        import calls
        return {"owner": calls.owner_name(), "sms_text": calls.sms_text(), "missed_text": calls.missed_text()}
    except Exception:
        return {}


def _phone_answer_in(q):
    """Yoklamayla gelen "Aramaları FRIDAY cevaplasın" durumu (APK 1.6.1+): Rahatsız Etme ve telefonda yapılan değişiklik."""
    try:
        import wacall
        return wacall.phone_sync({k: v[0] for k, v in q.items() if k in ("ans", "dnda", "hold", "dnd", "dirty", "seq")})
    except Exception:
        return None


def _phone_answer_out(ack):
    try:
        import wacall
        return {"answer": wacall.answer_payload(ack)}
    except Exception:
        return {}


def phone_call(action, arg="", timeout=None):
    """Komutu telefondaki uygulamaya yollar, cevabı (metin) döndürür; çevrimdışı / zaman aşımında None.
    Servis (uzun yoklama) çevrimiçiyse yalnız ona, değilse yalnız WebView sayfasına gider."""
    if not phone_online():
        return None
    cid = secrets.token_hex(8)
    slot = [threading.Event(), None]
    cmd = {"id": cid, "action": str(action), "arg": str(arg)}
    with _phone_cv:
        _phone_wait[cid] = slot
        poller = _live_poller()
        if poller is not None:
            _pollers[poller]["q"].append(cmd)
            _phone_cv.notify_all()
        else:
            _broadcast({"type": "phone_cmd", "target": _phone["cid"], **cmd})
    if timeout is None:
        timeout = max(PHONE_TIMEOUT, PHONE_SLOW.get(str(action), 0.0))
    try:
        slot[0].wait(timeout)
        return slot[1]
    finally:
        with _lock:
            _phone_wait.pop(cid, None)
            if poller is not None:  # alınmadıysa sonradan (PC "cevap vermedi" dedikten sonra) çalışmasın
                q = _pollers.get(poller, {}).get("q")
                if q is not None and cmd in q:
                    q.remove(cmd)


def set_history(messages):
    """Sohbet geçmişini günceller ve sunucu açıksa bağlı pencerelere 'history' olayı yollar."""
    clean = []
    for m in list(messages or [])[-HISTORY:]:
        if not isinstance(m, dict):
            continue
        text = m.get("text")
        if text is None:
            text = m.get("content", "")
        clean.append({
            "role": str(m.get("role") or "user"),
            "text": str(text),
            "who": m.get("who"),
            "source": m.get("source"),
        })
    with _lock:
        _history.clear()
        _history.extend(clean)
        if _server is not None and _clients:
            _broadcast({"type": "history", "messages": list(_history)})


def emit(event):
    """Olayı bağlı pencerelere iletir; konuşmayı pencere sonradan açılınca göstermek için saklar.
    Sunucu kapalıyken hiçbir şey yapmaz: FRIDAY arayüzsüz ve testlerde aynı çalışır."""
    if _server is None:
        return
    kind = event.get("type")
    with _lock:
        if kind == "state":
            event = _compose(event.get("state"))
            if event is None:
                return
        elif kind == "presence":
            p = {"camera": bool(event.get("camera")), "people": list(event.get("people") or [])}
            if p == _now["presence"]:  # friday.py ~2 sn'de bir sorar, sadece değişince yollanır
                return
            _now["presence"] = p
            event = {"type": "presence", **p}
        elif kind == "cards":
            items = list(event.get("items") or [])
            if items == _now["cards"]:  # değişmeyen kartlar tekrar yollanmaz
                return
            _now["cards"] = items
            event = {"type": "cards", "items": items}
        elif kind == "telemetry":
            t = {k: v for k, v in event.items() if k != "type"}
            if t == _now["telemetry"]:
                return
            _now["telemetry"] = t
            event = {"type": "telemetry", **t}
        elif kind == "effort":
            ef = {k: v for k, v in event.items() if k != "type"}
            if ef == _now["effort"]:
                return
            _now["effort"] = ef
            event = {"type": "effort", **ef}
        elif kind == "chat":
            _now["chat"] = {"id": event.get("id"), "title": event.get("title") or ""}
            event = {"type": "chat", **_now["chat"]}
        elif kind == "inner":
            _inner.append(event)
        elif kind == "update_available":
            _now["update"] = dict(event)
        elif kind == "proposals":
            _now["proposals"] = list(event.get("items") or [])
        elif kind == "overheard_facts":
            _now["overheard_facts"] = list(event.get("items") or [])
        elif kind == "confirm":
            _now["confirm"] = dict(event)
        elif kind == "confirm_done":
            if (_now["confirm"] or {}).get("id") == event.get("id"):
                _now["confirm"] = None
        elif kind == "overhear":
            _now["overhear"] = bool(event.get("on"))
            event = {"type": "overhear", "on": _now["overhear"]}
        elif kind == "user":
            _history.append({"role": "user", "text": event.get("text", ""), "who": event.get("who"),
                             "source": event.get("source")})
        elif kind == "assistant_end":
            _history.append({"role": "assistant", "text": event.get("text", ""), "who": event.get("who"),
                             "source": None})
        _broadcast(event)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False  # kapanışta açık olay akışlarının (sonsuz) bitmesi beklenmesin
    # Windows'ta SO_REUSEADDR kullanımdaki bir portu da bağlatıyor: "port dolu" anlaşılamaz, iki sunucu aynı portu
    # paylaşırdı. Tersine SO_EXCLUSIVEADDRUSE başka bir sürecin bizim portumuzu ele geçirmesini engeller.
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # HTTPServer.server_bind ad çözümlemesi (getfqdn) yapıyor, bazı Windows'larda saniyeler sürüyor
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "FRIDAY"
    sys_version = ""
    timeout = 30                    # yarım kalan istek iş parçacığını sonsuza dek tutmasın
    disable_nagle_algorithm = True  # küçük olaylar (seviye, 20/sn) birikmeden hemen gitsin

    def log_message(self, *args):  # istek satırında jeton var: kayda (friday_arka.log) yazılmasın
        pass

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            self.close_connection = True

    # --- yanıtlar ---------------------------------------------------------------------------------------------
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")  # sayfadaki dış bağlantılar adresteki jetonu öğrenmesin
        if ctype.startswith("text/html"):
            self.send_header("X-Frame-Options", "DENY")  # başka bir site sayfayı çerçeveye alıp tıklatamasın
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.end_headers()
        mv = memoryview(body)
        for off in range(0, len(mv), 16384):
            self.wfile.write(mv[off:off + 16384])

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _deny(self):
        self._json(403, {"ok": False, "error": "Yetkisiz istek."})

    # --- denetimler -------------------------------------------------------------------------------------------
    def _host_ok(self):
        host = (self.headers.get("Host") or "").lower()
        return host in (f"127.0.0.1:{_port}", f"localhost:{_port}") or host in remote_hosts()

    def _origin_ok(self):
        origin = self.headers.get("Origin")
        if origin is None or origin.lower() in (f"http://127.0.0.1:{_port}", f"http://localhost:{_port}"):
            return True
        o = urlsplit(origin.lower())
        return o.scheme == "https" and o.netloc in remote_hosts()

    def _token_ok(self, given):
        return bool(given) and _token is not None and secrets.compare_digest(
            given.encode("utf-8", "replace"), _token.encode("utf-8"))

    # --- uçlar ------------------------------------------------------------------------------------------------
    def do_HEAD(self):
        """Erişilebilirlik yoklaması (telefon_bagla.bat --kontrol): gövde yok, anahtar gerekmez, sır sızdırmaz."""
        code = 404
        if not self._host_ok():
            code = 403
        elif urlsplit(self.path).path in ("/", "/index.html"):
            code = 200
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()
        self.close_connection = True

    def do_GET(self):
        if not self._host_ok():
            return self._deny()
        parts = urlsplit(self.path)
        if parts.path in ("/", "/index.html"):
            try:
                body = PAGE.read_bytes()
            except OSError:
                body = MISSING
            return self._send(200, body, "text/html; charset=utf-8")
        if parts.path == "/api/events":
            if not self._token_ok(parse_qs(parts.query).get("t", [""])[0]):
                return self._deny()
            return self._events()
        if parts.path == "/api/phone/poll":  # APK arka plan servisi: uzun yoklama (her bağlantı kendi iş parçacığında)
            q = parse_qs(parts.query)
            if not self._token_ok(q.get("t", [""])[0]):
                return self._deny()
            cid = q.get("cid", [""])[0]
            if not 0 < len(cid) <= 64:
                return self._json(400, {"ok": False, "error": "Geçersiz istek."})
            ack = _phone_answer_in(q)
            return self._json(200, {"ok": True, "cmds": phone_poll(cid), **_phone_profile(), **_phone_answer_out(ack)})
        if parts.path.startswith("/api/media/"):
            if not self._token_ok(parse_qs(parts.query).get("t", [""])[0]):
                return self._deny()
            with _lock:
                item = _media.get(parts.path[len("/api/media/"):])
            if item is None:
                return self._json(404, {"ok": False, "error": "Bulunamadı."})
            return self._send(200, item[1], item[0])
        if parts.path == "/api/memory":
            if not self._token_ok(parse_qs(parts.query).get("t", [""])[0]):
                return self._deny()
            try:
                import memview
                return self._json(200, dict(memview.snapshot(), ok=True))
            except Exception:  # noqa: BLE001
                return self._json(500, {"ok": False, "error": "Hafıza okunamadı."})
        if parts.path in ("/api/update", "/api/update/apk"):  # updater.py: son sürüm bilgisi / APK (PC'nin anahtarıyla)
            if not self._token_ok(parse_qs(parts.query).get("t", [""])[0]):
                return self._deny()
            import updater
            if parts.path == "/api/update":
                return self._json(200, updater.info())
            return self._send_apk(updater.open_apk())
        if parts.path.startswith("/api/hud/"):  # HUD widget verileri (hud.py): her uç jeton ister
            if not self._token_ok(parse_qs(parts.query).get("t", [""])[0]):
                return self._deny()
            try:
                import hud
                code, obj = hud.handle_get(parts.path, parse_qs(parts.query))
                return self._json(code, obj)
            except Exception:  # noqa: BLE001
                return self._json(200, {"error": "HUD verisi okunamadı."})
        self._json(404, {"ok": False, "error": "Bulunamadı."})

    def _send_apk(self, got):
        """GitHub'daki .apk'yı parça parça telefona aktarır (anahtar PC'de kalır)."""
        if got is None:
            return self._json(404, {"ok": False, "error": "Güncelleme dosyası bulunamadı."})
        resp, name, size = got
        with resp:
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.android.package-archive")
            if size:
                self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", f'attachment; filename="{re.sub(r"[^A-Za-z0-9._-]", "_", name)}"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            try:
                while chunk := resp.read(65536):
                    self.wfile.write(chunk)
            except OSError:
                pass

    def _owner_pc(self):
        """İstek sahibin bilgisayarındaki pencereden mi: yerel adres, yerel Host, uzak (telefon/Tailscale) değil."""
        host = (self.headers.get("Host") or "").lower()
        return (not getattr(_req, "remote", False) and self.client_address[0] in ("127.0.0.1", "::1")
                and host in (f"127.0.0.1:{_port}", f"localhost:{_port}"))

    def _self_update(self, path, body):
        """Tek tuş güncelleme (selfupdate.py). Yalnız bilgisayardaki pencereden; telefon ve model başlatamaz."""
        if not self._owner_pc():
            return self._json(403, {"ok": False, "error": "Güncelleme yalnız bilgisayardaki FRIDAY penceresinden yapılır."})
        try:
            req = json.loads(body.decode("utf-8")) if body else {}
        except (ValueError, UnicodeDecodeError):
            req = None
        if not isinstance(req, dict):
            return self._json(400, {"ok": False, "error": "Geçersiz istek."})
        import selfupdate
        if path.endswith("/plan"):
            res = selfupdate.safe(selfupdate.plan)
        elif req.get("confirm") is not True:  # arayüzdeki onay penceresinden geçmeden kurulmaz / geri alınmaz
            return self._json(400, {"ok": False, "error": "Onay gerekli."})
        elif path.endswith("/apply"):
            ver = req.get("version")
            if not isinstance(ver, str) or not 0 < len(ver) <= 20:
                return self._json(400, {"ok": False, "error": "Sürüm belirtilmedi."})
            res = selfupdate.safe(selfupdate.apply, expected=ver)
        else:
            res = selfupdate.safe(selfupdate.undo)
        return self._json(200 if res.get("ok") else 409, res)

    def do_POST(self):
        host = (self.headers.get("Host") or "").lower()
        _req.remote = bool(remote_hosts()) and host in remote_hosts() and self._token_ok(
            self.headers.get("X-Friday-Token", ""))
        try:
            return self._do_post()
        finally:
            _req.remote = False

    def _do_post(self):
        path = urlsplit(self.path).path
        limit = MAX_UPLOAD_BODY if path == "/api/upload" else (HUD_LAYOUT_BODY if path == "/api/hud/layout" else (
            CALL_BODY if path == "/api/phone/call" else MAX_BODY))
        try:
            n = -1 if self.headers.get("Transfer-Encoding") else int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not (self._host_ok() and self._origin_ok() and self._token_ok(self.headers.get("X-Friday-Token", ""))):
            self.close_connection = True
            self._deny()
            return self._drain(n, wait=0.05 if 0 < n <= MAX_BODY else 0.01, cap=MAX_BODY)
        if n < 0:
            self.close_connection = True
            return self._json(411, {"ok": False, "error": "Geçerli bir Content-Length gerekli."})
        if n > limit:
            self.close_connection = True
            self._json(413, {"ok": False, "error": "İstek çok büyük."})
            return self._drain(n, wait=0.2, cap=1 << 20)
        body = self.rfile.read(n) if 0 < n <= limit else b""
        if path in ("/api/update/plan", "/api/update/apply", "/api/update/undo"):
            return self._self_update(path, body)
        if path == "/api/upload":
            try:
                req = json.loads(body.decode("utf-8"))
                name = req.get("name")
                mime = req.get("mime") or ""
                raw_b64 = req.get("data_b64")
            except (ValueError, UnicodeDecodeError, AttributeError):
                return self._json(400, {"ok": False, "error": "Geçersiz yükleme isteği."})
            if not isinstance(name, str) or not name.strip() or not isinstance(raw_b64, str) or not raw_b64:
                return self._json(400, {"ok": False, "error": "Dosya adı ve içeriği gerekli."})
            try:
                raw = base64.b64decode(raw_b64.encode("ascii"), validate=True)
            except Exception:
                return self._json(400, {"ok": False, "error": "Geçersiz base64 dosya verisi."})
            if not raw or len(raw) > 16 * 1024 * 1024:
                return self._json(413, {"ok": False, "error": "Dosya boş veya 16 MB sınırını aşıyor."})
            handler = handlers.get("upload")
            if handler is None:
                return self._json(503, {"ok": False, "error": "FRIDAY henüz hazır değil."})
            res = handler(name.strip(), str(mime)[:80], raw)
            if isinstance(res, str):
                return self._json(403, {"ok": False, "error": res})
            if isinstance(res, dict):
                ok = bool(res.get("ok"))
                try:
                    status = int(res.get("status", 200 if ok else 400))
                except (TypeError, ValueError):
                    status = 200 if ok else 400
                payload = {k: v for k, v in res.items() if k != "status"}
                payload["ok"] = ok
                return self._json(status if 200 <= status <= 599 else 400, payload)
            return self._json(500, {"ok": False, "error": "Beklenmeyen yükleme yanıtı."})
        if path == "/api/proposal":  # idle.set_proposal: approve applies a tested diff as a commit; revert undoes it
            try:
                req = json.loads(body.decode("utf-8"))
                pid, status = int(req["id"]), req["status"]
            except (ValueError, KeyError, TypeError, AttributeError):
                return self._json(400, {"ok": False, "error": "Invalid request."})
            handler = handlers.get("proposal")
            if handler is None:
                return self._json(503, {"ok": False, "error": "Idle loop off."})
            error = handler(pid, status)
            return self._json(403, {"ok": False, "error": error}) if error else self._json(200, {"ok": True})
        if path == "/api/confirm":  # onay kartının cevabı: friday.confirm arayüz turunda bunu bekliyor
            try:
                req = json.loads(body.decode("utf-8"))
                cid, ok = req["id"], req["ok"]
                remember = req.get("remember", False)
            except (ValueError, KeyError, TypeError, AttributeError):
                cid, ok, remember = None, None, False
            if not isinstance(cid, str) or not isinstance(ok, bool) or not isinstance(remember, bool):
                return self._json(400, {"ok": False, "error": "Geçersiz istek."})
            handler = handlers.get("confirm")
            if handler is None:
                return self._json(503, {"ok": False, "error": "FRIDAY henüz hazır değil."})
            try:
                error = handler(cid, ok, remember) if remember else handler(cid, ok)
            except TypeError:  # eski 2 argümanlı işleyici: "bir daha sorma" yok sayılır
                error = handler(cid, ok)
            return self._json(403, {"ok": False, "error": error}) if error else self._json(200, {"ok": True})
        if path == "/api/overhear":  # "Dinleyip düşünme" düğmesi: overhear yakalamasını aç/kapat
            try:
                on = json.loads(body.decode("utf-8"))["on"]
            except (ValueError, KeyError, TypeError, AttributeError):
                on = None
            if not isinstance(on, bool):  # "false" gibi bir metin doğru sayılmasın
                return self._json(400, {"ok": False, "error": "Geçersiz istek."})
            handler = handlers.get("overhear")
            if handler is None:
                return self._json(503, {"ok": False, "error": "Dinleyip düşünme kapalı."})
            error = handler(on)
            return self._json(403, {"ok": False, "error": error}) if error else self._json(200, {"ok": True})
        if path == "/api/overhear_fact":  # duyulan bilginin onayı: ok=true facts'e yazar, false siler
            try:
                req = json.loads(body.decode("utf-8"))
                fid, ok = req["id"], req["ok"]
            except (ValueError, KeyError, TypeError, AttributeError):
                fid, ok = None, None
            if (not isinstance(fid, int) or isinstance(fid, bool) or not 0 < fid < 2 ** 63
                    or not isinstance(ok, bool)):  # sqlite aralığı dışı id OverflowError verirdi
                return self._json(400, {"ok": False, "error": "Geçersiz istek."})
            handler = handlers.get("overhear_fact")
            if handler is None:
                return self._json(503, {"ok": False, "error": "Dinleyip düşünme kapalı."})
            error = handler(fid, ok)
            return self._json(403, {"ok": False, "error": error}) if error else self._json(200, {"ok": True})
        if path == "/api/action":  # etkileşimli HUD kontrolleri: izinli işlemler doğrudan çalışır
            try:
                req = json.loads(body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                req = None
            if not isinstance(req, dict):
                return self._json(400, {"ok": False, "error": "Geçersiz istek."})
            action = req.get("action")
            args = req.get("args") if "args" in req else {}
            if not isinstance(action, str) or not (0 < len(action.strip()) <= 64) or (args is not None and not isinstance(args, dict)):
                return self._json(400, {"ok": False, "error": "Geçersiz istek."})
            handler = handlers.get("action")
            if handler is None:
                return self._json(503, {"ok": False, "error": "FRIDAY henüz hazır değil."})
            res = handler(action.strip(), args or {})
            if isinstance(res, str):
                return self._json(403, {"ok": False, "error": res})
            if isinstance(res, dict):
                ok = bool(res.get("ok"))
                try:
                    status = int(res.get("status", 200 if ok else 400))
                except (TypeError, ValueError):
                    status = 200 if ok else 400
                if not (200 <= status <= 599):
                    status = 200 if ok else 400
                payload = {k: v for k, v in res.items() if k != "status"}
                payload["ok"] = ok
                return self._json(status, payload)
            return self._json(500, {"ok": False, "error": "Beklenmeyen yanıt."})
        if path in ("/api/phone/hello", "/api/phone/result"):  # telefon uygulaması (APK) komut kanalı
            try:
                req = json.loads(body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                req = None
            key = "cid" if path.endswith("hello") else "id"
            if not isinstance(req, dict) or not isinstance(req.get(key), str) or not 0 < len(req[key]) <= 64:
                return self._json(400, {"ok": False, "error": "Geçersiz istek."})
            if path.endswith("hello"):
                phone_hello(req["cid"])
                return self._json(200, {"ok": True})
            if not phone_result(req["id"], req.get("result", "")):
                return self._json(404, {"ok": False, "error": "Komut bulunamadı (süresi geçmiş olabilir)."})
            return self._json(200, {"ok": True})
        if path == "/api/phone/call":  # telefon araması konuşma döngüsü (calls.py): start | heard | audio | end | error
            try:
                req = json.loads(body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                req = None
            if not isinstance(req, dict):
                return self._json(400, {"ok": False, "error": "Geçersiz istek."})
            import calls
            try:
                return self._json(200, calls.handle(req))
            except Exception as e:
                return self._json(500, {"ok": False, "error": f"Arama işlenemedi: {type(e).__name__}", "end": True,
                                        "say": ""})
        if path == "/api/hud/layout":
            import hud
            code, obj = hud.save_layout(body)
            return self._json(code, obj)
        if path in ("/api/memory/update", "/api/memory/delete", "/api/feedback"):
            return self._data_post(path, body)
        if path not in ("/api/send", "/api/mic", "/api/stop"):
            return self._json(404, {"ok": False, "error": "Bulunamadı."})
        if path == "/api/stop":
            stop = handlers.get("stop")
            if stop:
                stop()
            return self._json(200, {"ok": True})
        if path == "/api/send":
            try:
                text = json.loads(body.decode("utf-8")).get("text")
            except (ValueError, AttributeError):
                text = None
            if not isinstance(text, str) or not text.strip():
                return self._json(400, {"ok": False, "error": "Boş mesaj."})
            args = (text.strip(),)
        else:
            args = ()
        handler = handlers.get(path.rsplit("/", 1)[1])
        if handler is None:  # FRIDAY daha açılıyor (beyin yükleniyor)
            return self._json(503, {"ok": False, "error": "FRIDAY henüz hazır değil."})
        error = handler(*args)
        if error:
            return self._json(403, {"ok": False, "error": error})
        self._json(200, {"ok": True})

    def _data_post(self, path, body):
        """Hafıza düzenleme/silme ve geri bildirim: doğrudan veritabanı modülleri (friday.py kancası gerekmez)."""
        try:
            req = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            req = None
        if not isinstance(req, dict):
            return self._json(400, {"ok": False, "error": "Geçersiz istek."})
        try:
            if path == "/api/feedback":
                import feedback
                fid = feedback.add(req.get("user_text"), req.get("reply"), req.get("rating"), req.get("comment"))
                return self._json(200, {"ok": True, "id": fid})
            import memview
            fid = req.get("id")
            if not isinstance(fid, int) or isinstance(fid, bool) or not 0 < fid < 2 ** 63:
                return self._json(400, {"ok": False, "error": "Geçersiz istek."})
            error = (memview.delete_fact(fid) if path.endswith("/delete") else memview.update_fact(fid, req.get("text")))
        except ValueError as e:
            return self._json(400, {"ok": False, "error": str(e)})
        except Exception:  # noqa: BLE001
            return self._json(500, {"ok": False, "error": "Veritabanı hatası."})
        self._json(404 if error == "Bu bilgi bulunamadı." else 400, {"ok": False, "error": error}) if error             else self._json(200, {"ok": True})

    def _drain(self, n, wait=0.05, cap=1 << 20):
        """Okunmamış gövdenin gelen kısmını (en çok cap bayt) atar ki yanıt istemciye ulaşsın."""
        if n <= 0:
            return
        try:
            left = min(n, cap)
            while left > 0:
                if not select.select([self.connection], [], [], wait)[0]:
                    break
                chunk = self.rfile.read1(min(left, 65536))
                if not chunk:
                    break
                left -= len(chunk)
                wait = 0.01
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def _events(self):
        q = queue.Queue(QUEUE_MAX)
        with _lock:  # geçmiş ve kayıt aynı anda: arada yayılan olay ne kaybolur ne iki kez gelir
            first = [_encode({"type": "history", "messages": list(_history)}),
                     _encode({"type": "state", "state": _now["state"]})]
            if _now["presence"] is not None:
                first.append(_encode({"type": "presence", **_now["presence"]}))
            if _now["cards"] is not None:
                first.append(_encode({"type": "cards", "items": _now["cards"]}))
            if _now["telemetry"] is not None:
                first.append(_encode({"type": "telemetry", **_now["telemetry"]}))
            first += [_encode(e) for e in _inner]
            if _now["proposals"] is not None:
                first.append(_encode({"type": "proposals", "items": _now["proposals"]}))
            if _now["overheard_facts"] is not None:
                first.append(_encode({"type": "overheard_facts", "items": _now["overheard_facts"]}))
            if _now["confirm"] is not None:
                first.append(_encode(_now["confirm"]))
            if _now["overhear"] is not None:
                first.append(_encode({"type": "overhear", "on": _now["overhear"]}))
            if _now["chat"] is not None:
                first.append(_encode({"type": "chat", **_now["chat"]}))
            if _now["effort"] is not None:
                first.append(_encode({"type": "effort", **_now["effort"]}))
            if _now["update"] is not None:
                first.append(_encode(_now["update"]))
            _clients.add(q)
        try:
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            for data in first:
                self.wfile.write(data)
            while True:
                try:
                    data = q.get(timeout=PING_SEC)
                except queue.Empty:
                    data = PING  # kapanan pencere ancak yazınca anlaşılır; ping onu da temizler
                if data is None:  # sunucu kapanıyor ya da pencere takıldı
                    break
                self.wfile.write(data)
        except OSError:  # pencere kapandı
            pass
        finally:
            with _lock:
                _clients.discard(q)


TOKEN_FILE = Path(__file__).parent / "ui_remote_token.txt"  # gitignore: telefondan uzaktan erişim anahtarı


def remote_hosts():
    """Telefondan uzaktan erişime izin verilen adresler (FRIDAY_REMOTE_HOSTS, virgüllü), ör. Tailscale adı
    `bilgisayar.tailnet.ts.net`. Boşsa arayüz yalnız bu bilgisayardan açılır. Erişim yine de anahtar (token) ister."""
    raw = os.environ.get("FRIDAY_REMOTE_HOSTS", "") or os.environ.get("FRIDAY_PWA_HOSTS", "")
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def _session_token():
    """Uzak erişim açıksa anahtar kalıcıdır (telefondaki uygulama yeniden başlatmadan sonra da bağlanır);
    değilse her açılışta yenisi üretilir."""
    if not remote_hosts():
        return secrets.token_urlsafe(32)
    try:
        tok = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if len(tok) >= 32:
            return tok
    except OSError:
        pass
    tok = secrets.token_urlsafe(32)
    TOKEN_FILE.write_text(tok, encoding="utf-8")
    return tok


_req = threading.local()


def is_remote_request():
    """Şu an işlenen istek Tailscale adresinden (anahtarla doğrulanmış) mı geldi? friday.keyboard_allowed okur:
    sahip dışarıdayken telefondan yazdığı komut, kamera onu görmese de sahibin komutudur."""
    return bool(getattr(_req, "remote", False))


def remote_url():
    """Telefondan açılacak adres (uzak erişim açıksa), yoksa None."""
    hosts = sorted(remote_hosts())
    import sys
    rh = sys.modules.get("remote_health")  # bilgisayarın adı değiştiyse QR yeni (çalışan) adı göstersin
    live = rh.current_host() if rh else ""
    if live in hosts:
        hosts.insert(0, live)
    return f"https://{hosts[0]}/?t={_token}" if hosts and _token else None


def start(ports=None):
    """Sunucuyu ilk boş portta (8770-8779) açar, pencere adresini döndürür. Zaten açıksa aynı adres.
    Hiçbiri boş değilse OSError."""
    global _server, _token, _port
    if _server is not None:
        return url()
    srv, err = None, None
    for p in PORTS if ports is None else ports:
        try:
            srv = _Server(("127.0.0.1", p), _Handler)
            break
        except OSError as e:
            err = e
    if srv is None:
        raise OSError(f"arayüz için boş port yok: {err}")
    with _lock:
        _history.clear()
        _now.update(base="idle", speaking=False, state="idle", presence=None, cards=None, proposals=None,
                    confirm=None, overhear=None, telemetry=None, overheard_facts=None,
                    chat=None, effort=None, update=None)
        _media.clear()
        _phone.update(cid=None, seen=0.0)
        _pollers.clear()
    _token = _session_token()
    _port = srv.server_address[1]
    _server = srv
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.2}, name="friday-ui", daemon=True).start()
    return url()


def stop():
    """Sunucuyu kapatır, açık pencerelerin bağlantılarını keser."""
    global _server
    srv, _server = _server, None
    if srv is None:
        return
    srv.shutdown()
    with _lock:
        for q in list(_clients):
            _drop(q)
        _phone_cv.notify_all()  # bekleyen uzun yoklamalar hemen dönsün
    srv.server_close()


def edge():
    """msedge.exe: standart kurulum yerleri, yoksa PATH. Bulunamazsa None."""
    for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        root = os.environ.get(env)
        if root and (p := Path(root, "Microsoft", "Edge", "Application", "msedge.exe")).is_file():
            return str(p)
    return shutil.which("msedge")


def open_window():
    """Arayüzü Edge uygulama penceresinde (adres çubuğu, sekme yok) açar; Edge yoksa varsayılan tarayıcıda.
    Sunucu kapalıysa False."""
    link = url()
    if link is None:
        return False
    exe = edge()
    if exe:
        subprocess.Popen([exe, f"--app={link}"])
    else:
        webbrowser.open(link)
    return True
