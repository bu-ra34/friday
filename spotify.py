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
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

CLIENT_ID = "741c1b885094490d8a9421da26b4e0b8"
REDIRECT = "http://127.0.0.1:8888/callback"
SCOPES = ("playlist-read-private playlist-read-collaborative user-read-playback-state "
          "user-modify-playback-state user-read-currently-playing user-library-read user-top-read "
          "playlist-modify-private playlist-modify-public")
TOKEN_FILE = Path(__file__).parent / "spotify_token.json"
API = "https://api.spotify.com/v1"
QUIET = threading.local()  # .on: arka plan işi; giriş gerekirse tarayıcı açılmaz, hata verir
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
        raise RuntimeError("spotify_token.json bozuk; yeniden giriş gerekli (`python spotify.py --giris`).") from e
    if not isinstance(obj, dict) or ("access_token" not in obj and "refresh_token" not in obj):
        raise RuntimeError("spotify_token.json bozuk; yeniden giriş gerekli (`python spotify.py --giris`).")
    _save_token(obj)
    return obj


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
    if getattr(QUIET, "on", False):
        raise RuntimeError("Spotify girişi gerekli (arka planda açılmaz).")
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
    try:
        print("Spotify izin sayfası tarayıcıda açılıyor...")
        webbrowser.open(url)
        # Tarayıcı önce /favicon.ico gibi başka istekler atabilir; kod gelene kadar 5 dk dinle
        server.timeout = 5
        deadline = time.time() + 300
        while time.time() < deadline and "code" not in result and "error" not in result:
            server.handle_request()
    finally:
        server.server_close()
    if result.get("state") != state or "code" not in result:
        raise RuntimeError(f"Spotify girişi başarısız: {result.get('error', 'yanıt yok')}")
    tok = _post_token({"grant_type": "authorization_code", "code": result["code"], "redirect_uri": REDIRECT,
                       "client_id": CLIENT_ID, "code_verifier": verifier})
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
                new = _post_token({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                   "client_id": CLIENT_ID})
                new.setdefault("refresh_token", tok["refresh_token"])
                _save_token(new)
                tok = new
            return tok["access_token"]
    if need_login:
        return login()["access_token"]


def _api(method, path, body=None, **params):
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None,
                                 {"Authorization": f"Bearer {_token()}", "Content-Type": "application/json"},
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = r.read()
            try:  # oynatma komutları (next/pause) bazen JSON olmayan kısa bir gövde döndürüyor
                return json.loads(data) if data.strip() else {}
            except ValueError:
                return {}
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


def _pick(devices):
    active = [d for d in devices if d["is_active"]]
    computer = [d for d in devices if d["type"] == "Computer"] or devices
    return (active or computer or [{}])[0].get("id")


def _device_id():
    """Aktif cihaz yoksa bu bilgisayardaki Spotify'ı seçer, kapalıysa açar ve hazır olmasını bekler."""
    device = _pick(_api("GET", "/me/player/devices").get("devices", []))
    if device:
        return device
    subprocess.Popen(["powershell", "-NoProfile", "-Command", "Start-Process spotify:"])
    # Uygulama açıldıktan sonra Spotify Connect'te görünmesi 5-15 sn sürüyor; sabit 6 sn beklemek yetmiyordu,
    # model "Spotify açık değil" deyip uygulamayı bir kez daha açıyordu
    for _ in range(25):
        time.sleep(1)
        device = _pick(_api("GET", "/me/player/devices").get("devices", []))
        if device:
            time.sleep(1)  # cihaz listede göründükten hemen sonra çal komutu bazen 404 veriyor
            return device
    raise RuntimeError("Spotify'ı açtım ama 25 sn'de hazır olmadı. Uygulamayı açmayı tekrar deneme; kullanıcıya "
                       "Spotify'ın açılmasını bekleyip tekrar istemesini söyle.")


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


def _artist_names(item):
    """Sanatçı listesi boş/eksik olduğunda IndexError fırlatmadan metin üretir."""
    return ", ".join(a.get("name", "") for a in (item.get("artists") or []) if a and a.get("name")) or "Bilinmeyen"


def _set_shuffle(device, shuffle):
    """Karıştırmayı çalmadan ÖNCE ayarlar ki ilk şarkı da rastgele gelsin."""
    if shuffle is None or str(shuffle).strip() == "":
        return ""
    on = str(shuffle).lower() in ("true", "1", "evet", "açık", "on")
    _api("PUT", "/me/player/shuffle", state=str(on).lower(), device_id=device)
    return " (karışık)" if on else " (sıralı)"


@_safe
def spotify_play(query: str, kind: str = "playlist", shuffle: str = "") -> str:
    """kind: playlist (kullanıcının listelerinden ad ile), track, artist, album."""
    print(f"  [spotify] çal: {kind} / {query}")
    device = _device_id()
    mode = _set_shuffle(device, shuffle if kind != "track" else "")
    q = query.lower()
    if kind == "playlist":
        mine = [p for p in _api("GET", "/me/playlists", limit=50).get("items", []) if p]
        match = next((p for p in mine if q in p["name"].lower()), None)
        if match:
            _api("PUT", "/me/player/play", {"context_uri": match["uri"]}, device_id=device)
            return f"Çalma listesi çalıyor: {match['name']}{mode}"
    kind = kind if kind in ("track", "artist", "album", "playlist") else "track"
    res = _api("GET", "/search", q=query, type=kind, limit=1)
    items = [i for i in res.get(kind + "s", {}).get("items", []) if i]
    if not items:
        return f"'{query}' için {kind} bulunamadı."
    item = items[0]
    if kind == "track":
        _api("PUT", "/me/player/play", {"uris": [item["uri"]]}, device_id=device)
        return f"Çalıyor: {item['name']} - {_artist_names(item)}"
    _api("PUT", "/me/player/play", {"context_uri": item["uri"]}, device_id=device)
    return f"Çalıyor ({kind}): {item['name']}{mode}"


@_safe
def spotify_now() -> str:
    data = _api("GET", "/me/player/currently-playing")
    if not data or not data.get("item"):
        return "Şu an bir şey çalmıyor."
    it = data["item"]
    state = "çalıyor" if data.get("is_playing") else "duraklatıldı"
    return f"{it['name']} - {_artist_names(it)} ({state})"


@_safe
def spotify_queue(query: str) -> str:
    print(f"  [spotify] sıraya ekle: {query}")
    res = _api("GET", "/search", q=query, type="track", limit=1)
    items = [i for i in res.get("tracks", {}).get("items", []) if i]
    if not items:
        return f"'{query}' bulunamadı."
    _api("POST", "/me/player/queue", uri=items[0]["uri"], device_id=_device_id())
    return f"Sıraya eklendi: {items[0]['name']} - {_artist_names(items[0])}"


@_safe
def spotify_taste() -> str:
    """Kullanıcının zevki: en çok dinlediği sanatçılar/şarkılar ve listeleri. Ruh haline göre seçim için."""
    print("  [spotify] zevk profili alınıyor")
    artists = _api("GET", "/me/top/artists", limit=20, time_range="medium_term").get("items", [])
    tracks = _api("GET", "/me/top/tracks", limit=30, time_range="short_term").get("items", [])
    lists = [p["name"] for p in _api("GET", "/me/playlists", limit=50).get("items", []) if p]
    return ("En çok dinlenen sanatçılar: " + ", ".join(a["name"] for a in artists) +
            "\nSon dönemde çok dinlenen şarkılar: " + "; ".join(f"{_artist_names(t)} - {t['name']}" for t in tracks) +
            "\nÇalma listeleri: " + ", ".join(lists))


@_safe
def spotify_mix(songs: str) -> str:
    """'Sanatçı - Şarkı; Sanatçı - Şarkı; ...' listesini arayıp tek seferde çalar (ruh haline göre karışım)."""
    uris, found = [], []
    for s in [x.strip() for x in songs.replace("\n", ";").split(";") if x.strip()][:25]:
        items = [i for i in _api("GET", "/search", q=s, type="track", limit=1).get("tracks", {}).get("items", []) if i]
        if items:
            uris.append(items[0]["uri"])
            found.append(f"{_artist_names(items[0])} - {items[0]['name']}")
    if not uris:
        return "Hiçbir şarkı bulunamadı."
    print(f"  [spotify] karışım: {len(uris)} şarkı")
    _api("PUT", "/me/player/play", {"uris": uris}, device_id=_device_id())
    return f"{len(uris)} şarkılık karışım çalıyor: " + "; ".join(found)


def _find_tracks(songs, limit=50):
    """'Sanatçı - Şarkı; ...' → (uri listesi, bulunan adlar, bulunamayanlar)."""
    uris, found, missing = [], [], []
    for s in [x.strip() for x in songs.replace("\n", ";").split(";") if x.strip()][:limit]:
        items = [i for i in _api("GET", "/search", q=s, type="track", limit=1).get("tracks", {}).get("items", []) if i]
        if items:
            uris.append(items[0]["uri"])
            found.append(f"{_artist_names(items[0])} - {items[0]['name']}")
        else:
            missing.append(s)
    return uris, found, missing


def _my_playlist(name):
    """Kullanıcının kendi listesi, ada göre: tam eşleşme, içerme, sonra en yakın ad ("FRIDAD" → "FRIDAY")."""
    import difflib
    me = _api("GET", "/me")["id"]
    mine = [p for p in _api("GET", "/me/playlists", limit=50).get("items", [])
            if p and p.get("owner", {}).get("id") == me]  # başkasının listesine eklenemez
    q = name.strip().lower()
    by_name = {p["name"].lower(): p for p in mine}
    hit = by_name.get(q) or next((p for p in mine if q and q in p["name"].lower()), None)
    if hit is None:
        close = difflib.get_close_matches(q, by_name, 1, 0.7)
        hit = by_name[close[0]] if close else None
    return hit


def _post_items(playlist_id, uris):
    """Listeye 100'erli parçalar halinde ekler. Spotify 2026'da /tracks ucunu /items yaptı: önce yenisi denenir."""
    for i in range(0, len(uris), 100):
        chunk = {"uris": uris[i:i + 100]}
        try:
            _api("POST", f"/playlists/{playlist_id}/items", chunk)
        except RuntimeError as e:
            if "Spotify 404" not in str(e):
                raise
            _api("POST", f"/playlists/{playlist_id}/tracks", chunk)


def _scope_hint(e):
    return ("Spotify listeyi değiştirme izni vermedi. Kullanıcı bir kez yeniden giriş yapmalı: "
            "terminalde `python spotify.py` (yeni izin: liste düzenleme)." if "Spotify 403" in str(e) else f"Hata: {e}")


@_safe
def spotify_add_to_playlist(playlist: str, songs: str) -> str:
    """Kullanıcının kendi listesine şarkı ekler (liste adı yaklaşık olabilir)."""
    target = _my_playlist(playlist)
    if target is None:
        return f"'{playlist}' adında size ait bir liste bulunamadı. Listeleri görmek için spotify_playlists."
    uris, found, missing = _find_tracks(songs)
    if not uris:
        return "Hiçbir şarkı bulunamadı."
    print(f"  [spotify] '{target['name']}' listesine {len(uris)} şarkı")
    try:
        _post_items(target["id"], uris)
    except RuntimeError as e:
        return _scope_hint(e)
    note = f" Bulunamayanlar: {'; '.join(missing)}." if missing else ""
    return f"'{target['name']}' listesine {len(uris)} şarkı eklendi: " + "; ".join(found) + note


@_safe
def spotify_create_playlist(name: str, songs: str = "", public: str = "") -> str:
    """Yeni liste oluşturur (varsayılan gizli), şarkı verilirse ekler."""
    pub = str(public).lower() in ("true", "1", "evet", "açık")
    body = {"name": name, "public": pub, "description": "FRIDAY oluşturdu"}
    try:
        try:
            pl = _api("POST", "/me/playlists", body)
        except RuntimeError as e:
            if "Spotify 404" not in str(e):
                raise
            pl = _api("POST", f"/users/{_api('GET', '/me')['id']}/playlists", body)
        uris, found, missing = _find_tracks(songs) if songs.strip() else ([], [], [])
        if uris:
            _post_items(pl["id"], uris)
    except RuntimeError as e:
        return _scope_hint(e)
    print(f"  [spotify] yeni liste: {name} ({len(uris)} şarkı)")
    return f"'{name}' listesi oluşturuldu" + (f", {len(uris)} şarkı eklendi: " + "; ".join(found) if uris else ".")

def _list_items(pid):
    out, path = [], f"/playlists/{pid}/items"  # Spotify 2026: /tracks yerine /items (eskisi 403 veriyor)
    for off in range(0, 1000, 100):
        try:
            page = _api("GET", path, limit=100, offset=off)
        except RuntimeError as e:
            if path.endswith("/tracks") or not ("Spotify 404" in str(e) or "Spotify 403" in str(e)):
                raise
            path = f"/playlists/{pid}/tracks"
            page = _api("GET", path, limit=100, offset=off)
        for it in page.get("items", []):
            t = (it or {}).get("track") or (it or {}).get("item")
            if t and t.get("uri"):
                out.append(t)
        if not page.get("next"):
            break
    return out


@_safe
def spotify_playlist_tracks(playlist: str) -> str:
    """Kullanıcının listesindeki şarkıları gerçekten okur."""
    target = _my_playlist(playlist)
    if target is None:
        return f"'{playlist}' adında size ait bir liste bulunamadı."
    tr = _list_items(target["id"])
    return f"'{target['name']}' ({len(tr)} şarkı):\n" + "\n".join(
        f"- {_artist_names(t)} - {t['name']}" for t in tr)


@_safe
def spotify_remove_from_playlist(playlist: str, songs: str) -> str:
    """Listeden şarkı siler ('Sanatçı - Şarkı; ...' ya da 'hepsi')."""
    target = _my_playlist(playlist)
    if target is None:
        return f"'{playlist}' adında size ait bir liste bulunamadı."
    tr = _list_items(target["id"])
    wanted = [w.strip().lower() for w in songs.replace("\n", ";").split(";") if w.strip()]
    pick = tr if wanted == ["hepsi"] else [t for t in tr if any(
        w in f"{_artist_names(t)} - {t['name']}".lower() or w in t["name"].lower() for w in wanted)]
    if not pick:
        return "Listede eşleşen şarkı yok."
    try:
        for i in range(0, len(pick), 100):
            body = {"tracks": [{"uri": t["uri"]} for t in pick[i:i + 100]]}
            try:
                _api("DELETE", f"/playlists/{target['id']}/items", body)
            except RuntimeError as e:
                if "Spotify 404" not in str(e):
                    raise
                _api("DELETE", f"/playlists/{target['id']}/tracks", body)
    except RuntimeError as e:
        return _scope_hint(e)
    return f"'{target['name']}' listesinden {len(pick)} şarkı silindi: " + "; ".join(
        f"{_artist_names(t)} - {t['name']}" for t in pick)


TOOLS = {f.__name__: f for f in (spotify_playlists, spotify_play, spotify_now, spotify_queue, spotify_taste, spotify_mix,
                                 spotify_add_to_playlist, spotify_create_playlist,
                                 spotify_playlist_tracks, spotify_remove_from_playlist)}
TOOL_SPECS = [
    {"type": "function", "function": {"name": "spotify_playlist_tracks",
     "description": "Kullanıcının bir listesindeki şarkıları gerçekten oku (tahmin etme, önce bunu çağır)",
     "parameters": {"type": "object", "properties": {"playlist": {"type": "string"}}, "required": ["playlist"]}}},
    {"type": "function", "function": {"name": "spotify_remove_from_playlist",
     "description": "Kullanıcının listesinden şarkı sil. songs: 'Sanatçı - Şarkı; ...' ya da 'hepsi'",
     "parameters": {"type": "object", "properties": {"playlist": {"type": "string"}, "songs": {"type": "string"}},
                    "required": ["playlist", "songs"]}}},
    {"type": "function", "function": {"name": "spotify_playlists",
     "description": "Kullanıcının kendi Spotify çalma listelerini listele", "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "spotify_play",
     "description": "Spotify'da çal. kind=playlist ise önce kullanıcının listelerinde adla arar.",
     "parameters": {"type": "object", "properties": {
         "query": {"type": "string", "description": "Liste/şarkı/sanatçı/albüm adı"},
         "kind": {"type": "string", "description": "playlist | track | artist | album"},
         "shuffle": {"type": "string", "description": "true = karışık/rastgele, false = sıralı; kullanıcı belirtmediyse boş bırak"}},
         "required": ["query"]}}},
    {"type": "function", "function": {"name": "spotify_now", "description": "Spotify'da şu an çalan şarkı",
     "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "spotify_queue", "description": "Bir şarkıyı Spotify sırasına ekle",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "spotify_taste",
     "description": "Kullanıcının müzik zevki (en çok dinlediği sanatçı/şarkılar, listeleri). 'Sakin bir şey çal', "
                    "'çalışırken dinlenecek bir şey aç' gibi ruh hali isteklerinde ÖNCE bunu çağır",
     "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "spotify_mix",
     "description": "Ruh haline uygun 10-20 şarkılık karışım çal. Kullanıcının zevkine (spotify_taste) yakın, isteğe "
                    "uyan şarkıları seç",
     "parameters": {"type": "object", "properties": {
         "songs": {"type": "string", "description": "'Sanatçı - Şarkı; Sanatçı - Şarkı; ...'"}}, "required": ["songs"]}}},
    {"type": "function", "function": {"name": "spotify_add_to_playlist",
     "description": "Kullanıcının KENDİ Spotify listesine şarkı ekle ('X listeme ekle', 'şunları FRIDAY listesine at'). "
                    "Şu an çalan karışımı eklemek için o şarkıları songs'a yaz",
     "parameters": {"type": "object", "properties": {
         "playlist": {"type": "string", "description": "Liste adı, kullanıcının dediği gibi"},
         "songs": {"type": "string", "description": "'Sanatçı - Şarkı; Sanatçı - Şarkı; ...' (en çok 50)"}},
         "required": ["playlist", "songs"]}}},
    {"type": "function", "function": {"name": "spotify_create_playlist",
     "description": "Yeni Spotify çalma listesi oluştur, istenirse şarkılarla doldur",
     "parameters": {"type": "object", "properties": {
         "name": {"type": "string"},
         "songs": {"type": "string", "description": "İsteğe bağlı: 'Sanatçı - Şarkı; ...'"},
         "public": {"type": "string", "description": "true = herkese açık; boş = gizli"}},
         "required": ["name"]}}},
]

if __name__ == "__main__":
    import sys
    if sys.argv[1:2] == ["--sunucu"] and len(sys.argv) == 3:
        # Sunucu için AYRI giriş: Spotify her yenilemede yeni anahtar verir, aynı dosya iki yerde kullanılırsa biri düşer.
        TOKEN_FILE = Path(sys.argv[2]).expanduser().resolve()
        login()
        print("Sunucu için Spotify girişi hazır. Dosyayı sunucuya koyun, sonra bu bilgisayardan silin.")
        sys.exit()
    login()
    print(spotify_now())
    print(spotify_playlists())
