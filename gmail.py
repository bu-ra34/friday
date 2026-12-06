"""FRIDAY Google bağlantısı: Gmail okuma + Google Takvim (OAuth, masaüstü istemci, PKCE).

credentials.json: Google Cloud'daki FRIDAY projesinin "Desktop app" istemcisi.
İlk kullanımda tarayıcıda Google giriş/izin ekranı açılır; token google_token.json'a kaydedilir ve yenilenir.
İzinler: Gmail sadece okuma (mail GÖNDEREMEZ), takvimde etkinlik okuma/ekleme.
İlk giriş elle: python gmail.py --giris
"""
import base64
import hashlib
import html
import http.server
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timedelta
from pathlib import Path

import reminders

HERE = Path(__file__).parent
CREDS_FILE = HERE / "credentials.json"
TOKEN_FILE = HERE / "google_token.json"
SCOPES = "https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/calendar.events"
TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
CAL = "https://www.googleapis.com/calendar/v3/calendars/primary"
QUIET = threading.local()  # .on: arka plan işi (arayüz kartları); giriş gerekirse tarayıcı açılmaz, hata verir
_TOKEN_LOCK = threading.RLock()


def _save_token(tok):
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = TOKEN_FILE.with_name(f".{TOKEN_FILE.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(tok), encoding="utf-8")
        os.replace(tmp, TOKEN_FILE)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _load_token():
    raw = TOKEN_FILE.read_text(encoding="utf-8")
    try:
        tok = json.loads(raw)
        if isinstance(tok, dict):
            return tok
    except json.JSONDecodeError:
        pass
    try:
        obj, _ = json.JSONDecoder().raw_decode(raw.lstrip())
    except json.JSONDecodeError as e:
        raise RuntimeError("google_token.json bozuk; yeniden giriş gerekli (`python gmail.py --giris`).") from e
    if not isinstance(obj, dict) or ("access_token" not in obj and "refresh_token" not in obj):
        raise RuntimeError("google_token.json bozuk; yeniden giriş gerekli (`python gmail.py --giris`).")
    _save_token(obj)
    return obj


def _client():
    if not CREDS_FILE.exists():
        raise RuntimeError("credentials.json yok; Google Cloud'dan indirilip FRIDAY klasörüne konmalı.")
    c = json.loads(CREDS_FILE.read_text(encoding="utf-8"))["installed"]
    return c["client_id"], c["client_secret"]


# --- Giriş (OAuth, loopback + PKCE) -------------------------------------------------
def _post_token(data):
    req = urllib.request.Request(TOKEN_URL, urllib.parse.urlencode(data).encode(),
                                 {"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            tok = json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Google token hatası {e.code}: {e.read().decode(errors='replace')[:200]}")
    tok["expires_at"] = time.time() + tok["expires_in"] - 60
    return tok


def login():
    """Tarayıcıda Google izin ekranını açar, dönen kodu yerel sunucuyla yakalar."""
    if getattr(QUIET, "on", False):
        raise RuntimeError("Google girişi gerekli (arka planda açılmaz).")
    client_id, secret = _client()
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    result = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            result.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write("<h2>FRIDAY Google hesabına bağlandı. Bu sekmeyi kapatabilirsiniz.</h2>".encode())

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)  # boş port; masaüstü istemcide her port geçerli
    try:
        redirect = f"http://127.0.0.1:{server.server_port}"
        url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
            "client_id": client_id, "response_type": "code", "redirect_uri": redirect, "scope": SCOPES,
            "code_challenge_method": "S256", "code_challenge": challenge, "state": state,
            "access_type": "offline", "prompt": "consent"})
        print("Google izin sayfası tarayıcıda açılıyor...")
        webbrowser.open(url)
        server.timeout = 5
        deadline = time.time() + 300
        while time.time() < deadline and "code" not in result and "error" not in result:
            server.handle_request()
    finally:
        server.server_close()
    if result.get("state") != state or "code" not in result:
        raise RuntimeError(f"Google girişi başarısız: {result.get('error', 'yanıt yok')}")
    tok = _post_token({"grant_type": "authorization_code", "code": result["code"], "redirect_uri": redirect,
                       "client_id": client_id, "client_secret": secret, "code_verifier": verifier})
    _save_token(tok)
    return tok


def _token():
    with _TOKEN_LOCK:
        if not TOKEN_FILE.exists():
            need_login = True
        else:
            need_login = False
            tok = _load_token()
            if time.time() > tok["expires_at"]:
                client_id, secret = _client()
                try:
                    new = _post_token({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                       "client_id": client_id, "client_secret": secret})
                except RuntimeError as e:
                    if "invalid_grant" not in str(e):  # Test modunda yenileme tokenı 7 günde düşer: yeniden giriş
                        raise
                    need_login = True
                else:
                    new.setdefault("refresh_token", tok["refresh_token"])
                    _save_token(new)
                    tok = new
            if not need_login:
                return tok["access_token"]
    return login()["access_token"]


def _api(method, url, body=None, **params):
    url += "?" + urllib.parse.urlencode(params, doseq=True) if params else ""
    req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None,
                                 {"Authorization": f"Bearer {_token()}", "Content-Type": "application/json"},
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = r.read()
            return json.loads(data) if data else {}
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Google {e.code}: {e.read().decode(errors='replace')[:300]}")


def _safe(fn):
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            return f"Hata: {e}"
    wrapper.__name__ = fn.__name__
    return wrapper


# --- Gmail ---------------------------------------------------------------------------
def _header(msg, name):
    return next((h["value"] for h in msg["payload"].get("headers", []) if h["name"].lower() == name), "")


def _body(part):
    """Önce düz metin, yoksa HTML'den ayıklanmış metin."""
    plain, rich = [], []

    def walk(p):
        data = p.get("body", {}).get("data")
        if data:
            text = base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")
            (plain if p.get("mimeType") == "text/plain" else rich if p.get("mimeType") == "text/html" else []).append(text)
        for sub in p.get("parts", []):
            walk(sub)
    walk(part)
    if plain:
        return "\n".join(plain)
    text = re.sub(r"(?is)<(script|style).*?</\1>|<[^>]+>", " ", "\n".join(rich))
    return re.sub(r"[ \t\r\f\v]+", " ", html.unescape(text))


INVISIBLE = re.compile("[͏­​-‏⁠﻿]+")  # pazarlama maillerindeki görünmez dolgu


@_safe
def read_mail(query: str = "", count: str = "5") -> str:
    """Son mailleri listeler. query Gmail arama söz dizimidir (ör. 'is:unread', 'from:ali', 'newer_than:2d')."""
    n = max(1, min(int(float(count or 5)), 20))
    ids = _api("GET", f"{GMAIL}/messages", q=query or "in:inbox", maxResults=n).get("messages", [])
    if not ids:
        return f"'{query or 'gelen kutusu'}' için mail yok."
    lines = []
    for m in ids:
        msg = _api("GET", f"{GMAIL}/messages/{m['id']}", format="metadata",
                   metadataHeaders=["From", "Subject", "Date"])
        unread = " [OKUNMAMIŞ]" if "UNREAD" in msg.get("labelIds", []) else ""
        lines.append(f"[{m['id']}]{unread} {_header(msg, 'date')[:22]} | {_header(msg, 'from')} | "
                     f"{_header(msg, 'subject') or '(konusuz)'}\n    {' '.join(INVISIBLE.sub('', html.unescape(msg.get('snippet', ''))).split())}")
    return "\n".join(lines)


@_safe
def open_mail(mail_id: str) -> str:
    """Bir mailin tam metni (read_mail'deki köşeli parantezli kimlikle)."""
    msg = _api("GET", f"{GMAIL}/messages/{mail_id.strip('[] ')}", format="full")
    body = re.sub(r"\n\s*\n+", "\n\n", INVISIBLE.sub("", _body(msg["payload"]))).strip()
    return (f"Kimden: {_header(msg, 'from')}\nKime: {_header(msg, 'to')}\nTarih: {_header(msg, 'date')}\n"
            f"Konu: {_header(msg, 'subject')}\n\n{body[:6000]}")


# --- Google Takvim ---------------------------------------------------------------------
def _when(event, key):
    t = event.get(key, {})
    if "dateTime" in t:
        return datetime.fromisoformat(t["dateTime"].replace("Z", "+00:00")).astimezone()
    return datetime.fromisoformat(t["date"])  # tüm gün


@_safe
def google_events(days: str = "7") -> str:
    """Google Takvim'deki bugünden itibaren `days` gün içindeki etkinlikler."""
    start = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=int(float(days or 7)))
    items = _api("GET", f"{CAL}/events", timeMin=start.isoformat(), timeMax=end.isoformat(),
                 singleEvents="true", orderBy="startTime", maxResults=50).get("items", [])
    if not items:
        return f"Google Takvim'de {start:%d.%m} - {end:%d.%m} arasında etkinlik yok."
    out = []
    for e in items:
        d = _when(e, "start")
        saat = f"{d:%H:%M}" if "dateTime" in e.get("start", {}) else "tüm gün"
        out.append(f"{d:%d.%m} {reminders.GUN[d.weekday()]} {saat} {e.get('summary', '(başlıksız)')}"
                   + (f" — {e['location']}" if e.get("location") else ""))
    return "\n".join(out)


def google_busy(start, end):
    """Telefon araması öncesi doluluk: [(başlangıç, bitiş)] yerel saat, tz'siz. Hata yükseltir (çağıran 'bilinmiyor' sayar)."""
    def local(d):
        return d.astimezone().replace(tzinfo=None) if d.tzinfo else d
    items = _api("GET", f"{CAL}/events", timeMin=start.astimezone().isoformat(), timeMax=end.astimezone().isoformat(),
                 singleEvents="true", orderBy="startTime", maxResults=100).get("items", [])
    return [(local(_when(e, "start")), local(_when(e, "end"))) for e in items if e.get("transparency") != "transparent"]


@_safe
def google_add_event(start: str, title: str, duration_minutes: str = "60") -> str:
    """start: '2026-11-02 15:00' ya da '15:00' (bugün/yarın)."""
    try:
        when = reminders._parse(start).astimezone()
    except ValueError:
        return "Tarih anlaşılamadı. 'YYYY-AA-GG SS:DD' ya da 'SS:DD' ver."
    end = when + timedelta(minutes=int(float(duration_minutes or 60)))
    # Telefonda tam saatinde bildirim (takvimin varsayılanı 30 dk önce uyarıyordu; alarm/uyandırma için yanlış)
    ev = _api("POST", f"{CAL}/events", {"summary": title, "start": {"dateTime": when.isoformat()},
                                        "end": {"dateTime": end.isoformat()},
                                        "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 0}]}})
    return f"Google Takvim'e eklendi: {when:%d.%m.%Y} {reminders.GUN[when.weekday()]} {when:%H:%M} — {ev.get('summary', title)}"


ALARM_MARK = "⏰"  # Yedek takvim işareti (köprü bağlı olmadığında Google Takvim'e eklenir)


@_safe
def set_phone_alarm(times: str, label: str = "Alarm") -> str:
    """times: '06:30' ya da '06:30, 06:35, 06:40' (geçtiyse yarın) ya da '2026-11-02 07:00'.
    Önce PC telefon köprüsü üzerinden Android Saat uygulamasına gerçek alarm kurmayı dener; köprü kapalı/ulaşılamazsa
    yedek olarak Google Takvim'e ⏰ etkinliği ekler."""
    parsed = []
    for t in [x.strip() for x in times.split(",") if x.strip()]:
        try:
            parsed.append(reminders._parse(t).astimezone())
        except ValueError:
            return f"'{t}' anlaşılamadı. 'SS:DD' ya da 'YYYY-AA-GG SS:DD' ver."
    if not parsed:
        return "Saat belirtilmedi."

    bridge_err = None
    try:
        import bridge as _bridge
    except ImportError:
        _bridge = None
    if _bridge is not None and hasattr(_bridge, "phone_do") and _bridge.STATE.get("secret"):
        hhmm = ", ".join(f"{w:%H:%M}" for w in parsed)
        clean_label = (label or "").strip()
        arg = f"{hhmm}|{clean_label}" if clean_label and clean_label != "Alarm" else hhmm
        res = _bridge.phone_do("alarm", arg)
        if res.startswith("Alarm kuruldu"):
            return f"Android telefona gerçek alarm kuruldu: {res}"
        bridge_err = res

    out = []
    for when in parsed:
        _api("POST", f"{CAL}/events", {"summary": f"{ALARM_MARK} {label}", "start": {"dateTime": when.isoformat()},
                                       "end": {"dateTime": (when + timedelta(minutes=1)).isoformat()},
                                       "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 0}]}})
        out.append(f"{when:%d.%m} {reminders.GUN[when.weekday()]} {when:%H:%M}")
    if bridge_err:
        return (f"Android telefon köprüsüne ulaşılamadı ({bridge_err}); Saat uygulamasına doğrudan alarm kurulamadı. "
                f"Yedek olarak Google Takvim'e eklendi: {', '.join(out)} ({label}). Kullanıcıya köprünün bağlı "
                "olmadığını ve yalnızca takvim yedeği eklendiğini açıkça söyle.")
    return (f"Telefon köprüsü kapalı olduğu için Android Saat uygulamasına doğrudan alarm kurulamadı; yedek olarak "
            f"Google Takvim'e eklendi: {', '.join(out)} ({label}). Kullanıcıya bunu açıkça söyle.")


TOOLS = {f.__name__: f for f in (read_mail, open_mail, google_events, google_add_event, set_phone_alarm)}
TOOL_SPECS = [
    {"type": "function", "function": {"name": "read_mail",
     "description": "Kullanıcının Gmail'indeki son mailleri listeler (gönderen, konu, özet, kimlik). Sadece okur, mail "
                    "GÖNDEREMEZ. 'maillerimi oku', 'okunmamış mail var mı', 'X'ten mail geldi mi' için",
     "parameters": {"type": "object", "properties": {
         "query": {"type": "string", "description": "Gmail araması: 'is:unread', 'from:ad', 'newer_than:1d', "
                                                    "'subject:fatura'. Boş = gelen kutusu"},
         "count": {"type": "string", "description": "Kaç mail (en çok 20, varsayılan 5)"}}}}},
    {"type": "function", "function": {"name": "open_mail",
     "description": "Bir mailin tam içeriğini okur (read_mail'deki köşeli parantezli kimlikle)",
     "parameters": {"type": "object", "properties": {"mail_id": {"type": "string"}}, "required": ["mail_id"]}}},
    {"type": "function", "function": {"name": "google_events",
     "description": "Kullanıcının GOOGLE TAKVİM'indeki yaklaşan etkinlikler (telefonla senkron takvim)",
     "parameters": {"type": "object", "properties": {
         "days": {"type": "string", "description": "Kaç gün ileriye bakılsın (varsayılan 7)"}}}}},
    {"type": "function", "function": {"name": "google_add_event",
     "description": "Kullanıcının GOOGLE TAKVİM'ine etkinlik ekler (telefonda da görünür)",
     "parameters": {"type": "object", "properties": {
         "start": {"type": "string", "description": "'YYYY-AA-GG SS:DD' ya da 'SS:DD'"},
         "title": {"type": "string"},
         "duration_minutes": {"type": "string", "description": "Süre dakika (varsayılan 60)"}},
         "required": ["start", "title"]}}},
    {"type": "function", "function": {"name": "set_phone_alarm",
     "description": "Kullanıcının Android telefonuna (köprü bağlıysa Saat uygulamasına gerçek alarm, bağlı değilse Google Takvim'e yedek) "
                    "alarm kurar. 'alarm kur', 'beni uyandır' için bunu kullan, set_reminder değil. Birden fazla saat virgülle verilir (ör. 5 dk arayla)",
     "parameters": {"type": "object", "properties": {
         "times": {"type": "string", "description": "'06:30' ya da '06:30, 06:35, 06:40' ya da 'YYYY-AA-GG SS:DD'"},
         "label": {"type": "string", "description": "Alarm adı (ör. 'Uyan')"}},
         "required": ["times"]}}},
]

if __name__ == "__main__" and "--giris" in sys.argv:
    sys.stdout.reconfigure(encoding="utf-8")
    login()
    print("Bağlandı. Son 3 mail:\n" + read_mail(count="3"))
