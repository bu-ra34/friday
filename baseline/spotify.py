"""FRIDAY Spotify bağlantısı (Web API, PKCE ile giriş — client secret gerekmez).

İlk kullanımda tarayıcı açılır, kullanıcı izin verir; token spotify_token.json'a kaydedilir ve yenilenir.
Çalma kontrolü Spotify Premium ister.
"""
import base64
import hashlib
import http.server
import json
import os
import secrets
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

CLIENT_ID = "741c1b885094490d8a9421da26b4e0b8"
REDIRECT = "http://127.0.0.1:8888/callback"
SCOPES = ("playlist-read-private playlist-read-collaborative user-read-playback-state "
          "user-modify-playback-state user-read-currently-playing user-library-read user-top-read")
TOKEN_FILE = Path(__file__).parent / "spotify_token.json"
API = "https://api.spotify.com/v1"


# --- Giriş (OAuth PKCE) ---------------------------------------------------------
def _post_token(data):
    req = urllib.request.Request("https://accounts.spotify.com/api/token",
                                 urllib.parse.urlencode(data).encode(),
                                 {"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=20) as r:
        tok = json.load(r)
    tok["expires_at"] = time.time() + tok["expires_in"] - 60
    return tok


def login():
    """Tarayıcıda izin ekranını açar, dönen kodu yerel sunucuyla yakalar."""
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    url = "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode({
        "client_id": CLIENT_ID, "response_type": "code", "redirect_uri": REDIRECT, "scope": SCOPES,
        "code_challenge_method": "S256", "code_challenge": challenge, "state": state})
    result = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            result.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write("<h2>FRIDAY Spotify'a bağlandı. Bu sekmeyi kapatabilirsiniz.</h2>".encode())

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 8888), Handler)
    print("Spotify izin sayfası tarayıcıda açılıyor...")
    webbrowser.open(url)
    # Tarayıcı önce /favicon.ico gibi başka istekler atabilir; kod gelene kadar 5 dk dinle
    server.timeout = 5
    deadline = time.time() + 300
    while time.time() < deadline and "code" not in result and "error" not in result:
        server.handle_request()
    server.server_close()
    if result.get("state") != state or "code" not in result:
        raise RuntimeError(f"Spotify girişi başarısız: {result.get('error', 'yanıt yok')}")
    tok = _post_token({"grant_type": "authorization_code", "code": result["code"], "redirect_uri": REDIRECT,
                       "client_id": CLIENT_ID, "code_verifier": verifier})
    TOKEN_FILE.write_text(json.dumps(tok), encoding="utf-8")
    return tok


def _token():
    if not TOKEN_FILE.exists():
        return login()["access_token"]
    tok = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
    if time.time() > tok["expires_at"]:
        new = _post_token({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                           "client_id": CLIENT_ID})
        new.setdefault("refresh_token", tok["refresh_token"])
        TOKEN_FILE.write_text(json.dumps(new), encoding="utf-8")
        tok = new
    return tok["access_token"]


def _api(method, path, body=None, **params):
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None,
                                 {"Authorization": f"Bearer {_token()}", "Content-Type": "application/json"},
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = r.read()
            return json.loads(data) if data else {}
    except urllib.error.HTTPError as e:
        msg = e.read().decode(errors="replace")
        raise RuntimeError(f"Spotify {e.code}: {msg[:300]}")


def _safe(fn):
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            return f"Hata: {e}"
    wrapper.__name__ = fn.__name__
    return wrapper


def _device_id():
    """Aktif cihaz yoksa bu bilgisayardaki Spotify'ı seçer, kapalıysa açar."""
    for attempt in range(2):
        devices = _api("GET", "/me/player/devices").get("devices", [])
        active = [d for d in devices if d["is_active"]]
        if active:
            return active[0]["id"]
        computer = [d for d in devices if d["type"] == "Computer"] or devices
        if computer:
            return computer[0]["id"]
        if attempt == 0:
            subprocess.Popen(["powershell", "-NoProfile", "-Command", "Start-Process spotify:"])
            time.sleep(6)
    raise RuntimeError("Spotify cihazı bulunamadı. Spotify uygulaması açık mı?")


# --- FRIDAY araçları -----------------------------------------------------------
@_safe
def spotify_playlists() -> str:
    print("  [spotify] çalma listeleri alınıyor")
    items, url_params = [], {"limit": 50}
    data = _api("GET", "/me/playlists", **url_params)
    items += data.get("items", [])
    lines = [f"- {p['name']} ({(p.get('tracks') or p.get('items') or {}).get('total', '?')} şarkı, "
             f"sahibi: {p['owner'].get('display_name')})" for p in items if p]
    return "Çalma listeleri:\n" + "\n".join(lines) if lines else "Hiç çalma listesi yok."


@_safe
def spotify_play(query: str, kind: str = "playlist") -> str:
    """kind: playlist (kullanıcının listelerinden ad ile), track, artist, album."""
    print(f"  [spotify] çal: {kind} / {query}")
    device = _device_id()
    q = query.lower()
    if kind == "playlist":
        mine = [p for p in _api("GET", "/me/playlists", limit=50).get("items", []) if p]
        match = next((p for p in mine if q in p["name"].lower()), None)
        if match:
            _api("PUT", "/me/player/play", {"context_uri": match["uri"]}, device_id=device)
            return f"Çalma listesi çalıyor: {match['name']}"
    kind = kind if kind in ("track", "artist", "album", "playlist") else "track"
    res = _api("GET", "/search", q=query, type=kind, limit=1)
    items = [i for i in res.get(kind + "s", {}).get("items", []) if i]
    if not items:
        return f"'{query}' için {kind} bulunamadı."
    item = items[0]
    if kind == "track":
        _api("PUT", "/me/player/play", {"uris": [item["uri"]]}, device_id=device)
        return f"Çalıyor: {item['name']} - {item['artists'][0]['name']}"
    _api("PUT", "/me/player/play", {"context_uri": item["uri"]}, device_id=device)
    return f"Çalıyor ({kind}): {item['name']}"


@_safe
def spotify_now() -> str:
    data = _api("GET", "/me/player/currently-playing")
    if not data or not data.get("item"):
        return "Şu an bir şey çalmıyor."
    it = data["item"]
    state = "çalıyor" if data.get("is_playing") else "duraklatıldı"
    return f"{it['name']} - {', '.join(a['name'] for a in it['artists'])} ({state})"


@_safe
def spotify_queue(query: str) -> str:
    print(f"  [spotify] sıraya ekle: {query}")
    res = _api("GET", "/search", q=query, type="track", limit=1)
    items = [i for i in res.get("tracks", {}).get("items", []) if i]
    if not items:
        return f"'{query}' bulunamadı."
    _api("POST", "/me/player/queue", uri=items[0]["uri"], device_id=_device_id())
    return f"Sıraya eklendi: {items[0]['name']} - {items[0]['artists'][0]['name']}"


TOOLS = {f.__name__: f for f in (spotify_playlists, spotify_play, spotify_now, spotify_queue)}
TOOL_SPECS = [
    {"type": "function", "function": {"name": "spotify_playlists",
     "description": "Kullanıcının kendi Spotify çalma listelerini listele", "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "spotify_play",
     "description": "Spotify'da çal. kind=playlist ise önce kullanıcının listelerinde adla arar.",
     "parameters": {"type": "object", "properties": {
         "query": {"type": "string", "description": "Liste/şarkı/sanatçı/albüm adı"},
         "kind": {"type": "string", "description": "playlist | track | artist | album"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "spotify_now", "description": "Spotify'da şu an çalan şarkı",
     "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "spotify_queue", "description": "Bir şarkıyı Spotify sırasına ekle",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
]

if __name__ == "__main__":
    login()
    print(spotify_now())
    print(spotify_playlists())
