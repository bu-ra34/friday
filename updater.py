"""Güncelleme denetimi: GitHub'daki son sürüm (bu-ra34/friday, releases/latest) yerel sürümden (version.py) yeni mi?

Depo özel olduğu için anahtarsız istek 404 döner. Anahtar sırası: GITHUB_TOKEN ortam değişkeni, sonra `gh auth token`.
Anahtar asla kayda yazılmaz ve telefona gitmez: telefon APK'yı /api/update/apk üzerinden PC'den çeker (ui.py).
Anahtar yoksa / reddedilirse anahtarsız denenir (depo herkese açılırsa çalışır). Çevrimdışıyken sessizce geçer.

uibridge.start_ui() start(ui.emit) çağırır: açılışta ve CHECK_HOURS saatte bir bakar; sürüm bilinince "update_available"
olayı yayar ({version, notes, url, apk, pc}: pc = bu PC eski mi; telefon kendi sürümünü kendisi karşılaştırır)."""
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request

from version import VERSION

REPO = os.environ.get("FRIDAY_UPDATE_REPO", "bu-ra34/friday")
API = f"https://api.github.com/repos/{REPO}/releases/latest"
CHECK_HOURS = 6
TIMEOUT = 10
NO_WINDOW = 0x08000000

_lock = threading.Lock()
_cache = {"latest": None, "notes": "", "url": "", "apk_url": None, "apk_name": None, "apk_size": 0, "checked": 0.0}
_stop = threading.Event()


def parse_version(s):
    """'v1.2', '1.2.0', 'FRIDAY 1.10' -> (1, 2) / (1, 2, 0) / (1, 10); sayı yoksa ()."""
    m = re.search(r"\d+(?:\.\d+)*", str(s or ""))
    return tuple(int(x) for x in m.group().split(".")) if m else ()


def newer(latest, current=VERSION):
    """latest > current mı? Sondaki sıfırlar önemsiz (1.2 == 1.2.0)."""
    a, b = list(parse_version(latest)), list(parse_version(current))
    if not a:
        return False
    n = max(len(a), len(b))
    return a + [0] * (n - len(a)) > b + [0] * (n - len(b))


def token():
    """GITHUB_TOKEN, yoksa `gh auth token`; ikisi de yoksa None. Değer hiçbir yere yazdırılmaz."""
    tok = os.environ.get("GITHUB_TOKEN", "").strip()
    if tok:
        return tok
    try:
        r = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=10,
                           creationflags=NO_WINDOW if os.name == "nt" else 0)
    except (OSError, subprocess.SubprocessError):
        return None
    tok = (r.stdout or "").strip() if r.returncode == 0 else ""
    return tok or None


def _open(url, accept, tok):
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "FRIDAY-updater",
                                               "X-GitHub-Api-Version": "2022-11-28"})
    if tok:  # yönlendirmede (asset -> imzalı depolama adresi) taşınmasın
        req.add_unredirected_header("Authorization", f"Bearer {tok}")
    return urllib.request.urlopen(req, timeout=TIMEOUT)


def _open_with_fallback(url, accept):
    """Önce anahtarla; anahtar yoksa ya da 401/403/404 ile reddedilirse anahtarsız."""
    tok = token()
    if tok:
        try:
            return _open(url, accept, tok)
        except urllib.error.HTTPError as e:
            if e.code not in (401, 403, 404):
                raise
    return _open(url, accept, None)


def fetch():
    """Son sürüm bilgisi (dict) ya da None (çevrimdışı / sürüm yok / hata)."""
    try:
        with _open_with_fallback(API, "application/vnd.github+json") as r:
            data = json.loads(r.read().decode("utf-8"))
    except (OSError, ValueError):  # URLError, HTTPError, zaman aşımı, bozuk JSON
        return None
    if not isinstance(data, dict) or not data.get("tag_name"):
        return None
    apk = next((a for a in data.get("assets") or [] if str(a.get("name", "")).lower().endswith(".apk")), None)
    return {"latest": str(data["tag_name"]).lstrip("vV"), "notes": str(data.get("body") or "")[:2000],
            "url": str(data.get("html_url") or f"https://github.com/{REPO}/releases/latest"),
            "apk_url": apk.get("url") if apk else None, "apk_name": apk.get("name") if apk else None,
            "apk_size": int(apk.get("size") or 0) if apk else 0}


def info():
    """/api/update cevabı (anahtar ve asset API adresi yok)."""
    with _lock:
        c = dict(_cache)
    disk, installed, can_undo = VERSION, None, False
    try:  # tek tuş güncelleme (selfupdate.py): diskte kurulmuş ama FRIDAY henüz yeniden açılmamış olabilir
        import selfupdate
        st = selfupdate.status()
        disk, installed, can_undo = st["disk"], st["installed"], st["can_undo"]
    except Exception:  # noqa: BLE001  bilgi uçu hiçbir zaman bozulmasın
        pass
    return {"ok": True, "current": VERSION, "latest": c["latest"], "notes": c["notes"], "url": c["url"],
            "apk": bool(c["apk_url"]), "pc": bool(c["latest"]) and newer(c["latest"], disk), "checked": c["checked"],
            "installed": installed, "can_undo": can_undo}


def event():
    """Sürüm biliniyorsa arayüz olayı, yoksa None."""
    i = info()
    if not i["latest"]:
        return None
    return {"type": "update_available", "version": i["latest"], "notes": i["notes"], "url": i["url"],
            "apk": i["apk"], "pc": i["pc"], "installed": i["installed"], "can_undo": i["can_undo"]}


def check(emit=None):
    """Bir kez denetler, önbelleği günceller; sürüm bilinince emit(update_available). Dönüş: olay ya da None."""
    got = fetch()
    if got is None:
        return None
    with _lock:
        _cache.update(got, checked=time.time())
    ev = event()
    if ev and emit:
        try:
            emit(ev)
        except Exception:  # noqa: BLE001  arayüz kapalı vb.
            pass
    return ev


def open_apk():
    """(yanıt akışı, ad, boyut): son sürümün .apk dosyası, PC'nin anahtarıyla. Yoksa / ulaşılamazsa None."""
    with _lock:
        url, name, size = _cache["apk_url"], _cache["apk_name"], _cache["apk_size"]
    if not url:
        check()
        with _lock:
            url, name, size = _cache["apk_url"], _cache["apk_name"], _cache["apk_size"]
        if not url:
            return None
    try:
        r = _open_with_fallback(url, "application/octet-stream")
    except OSError:
        return None
    return r, name or "FRIDAY.apk", int(r.headers.get("Content-Length") or size or 0)


def start(emit=None):
    """Arka planda: hemen, sonra CHECK_HOURS saatte bir. FRIDAY_UPDATE_CHECK=0 kapatır."""
    if os.environ.get("FRIDAY_UPDATE_CHECK") == "0":
        return None
    _stop.clear()

    def loop():
        while True:
            check(emit)
            if _stop.wait(CHECK_HOURS * 3600):
                return
    t = threading.Thread(target=loop, name="friday-updater", daemon=True)
    t.start()
    return t


def stop():
    _stop.set()
