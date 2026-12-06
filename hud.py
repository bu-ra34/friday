"""HUD widget ekranı için sunucu tarafı veri uçları (ui.py yönlendirir). Sadece standart kütüphane.

Her uç (status, json) döndürür; dış kaynaklar (RSS, hava, kur, tailscale, GPU) arka plan iş parçacığında
yenilenir ve önbelleğe alınır: HTTP iş parçacığı ilk istekte en çok WAIT sn bekler, sonrasında bayat değeri hemen verir.
Hata -> {"error": "..."} (200) ya da son iyi değer. İsteğe bağlı ayar: hud.json (bkz. hud.example.json)."""
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

BASE = Path(__file__).parent
LAYOUT_FILE = BASE / "hud_layout.json"
CONFIG_FILE = BASE / "hud.json"
MAX_LAYOUT = 200 * 1024
WAIT = 6.0          # ilk (önbelleksiz) istekte en çok bekleme
HTTP_TIMEOUT = 5
MAX_FEED = 1 << 20  # bir RSS yanıtından en çok okunan bayt
UA = "Mozilla/5.0 (FRIDAY HUD)"
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_STARTED = time.time()

NEWS_SOURCES = {
    "bbc": ("BBC Türkçe", "gündem", "https://feeds.bbci.co.uk/turkce/rss.xml"),
    "aa": ("AA", "gündem", "https://www.aa.com.tr/tr/rss/default?cat=guncel"),
    "ntv": ("NTV", "gündem", "https://www.ntv.com.tr/gundem.rss"),
    "ntvtek": ("NTV Teknoloji", "teknoloji", "https://www.ntv.com.tr/teknoloji.rss"),
    "sdn": ("ShiftDelete", "teknoloji", "https://shiftdelete.net/feed"),
    "webtekno": ("Webtekno", "teknoloji", "https://www.webtekno.com/rss.xml"),
    "dh": ("DonanımHaber", "teknoloji", "https://www.donanimhaber.com/rss/tum/"),
}
DEFAULT_NEWS = ("bbc", "aa", "ntv", "sdn")
NEWS_LIMIT = 40

WMO = {0: "Açık", 1: "Çoğunlukla açık", 2: "Parçalı bulutlu", 3: "Kapalı", 45: "Sisli", 48: "Kırağılı sis",
       51: "Hafif çise", 53: "Çise", 55: "Yoğun çise", 56: "Dondurucu çise", 57: "Dondurucu çise",
       61: "Hafif yağmur", 63: "Yağmurlu", 65: "Şiddetli yağmur", 66: "Dondurucu yağmur", 67: "Dondurucu yağmur",
       71: "Hafif kar", 73: "Karlı", 75: "Yoğun kar", 77: "Kar taneleri", 80: "Sağanak", 81: "Sağanak",
       82: "Şiddetli sağanak", 85: "Kar sağanağı", 86: "Kar sağanağı", 95: "Gök gürültülü fırtına",
       96: "Dolulu fırtına", 99: "Dolulu fırtına"}

# Komut Merkezi sekmeleri (ui/index.html #hubTabs) -> HUD widget kimliği
COMMANDS = [
    {"id": "mail", "title": "Mailler", "icon": "mail", "widget": "mail"},
    {"id": "music", "title": "Müzik", "icon": "music", "widget": "spotify"},
    {"id": "cal", "title": "Takvim & Hatırlatma", "icon": "calendar", "widget": "today"},
    {"id": "phone", "title": "Telefon", "icon": "phone", "widget": "radar"},
    {"id": "pc", "title": "PC & Sistem", "icon": "cpu", "widget": "gpu"},
    {"id": "code", "title": "Kod & Proje", "icon": "code", "widget": "live"},
    {"id": "auto", "title": "Otomasyon & Eklenti", "icon": "bolt", "widget": None},
    {"id": "mem", "title": "Hafıza", "icon": "brain", "widget": "live"},
    {"id": "news", "title": "Haberler", "icon": "news", "widget": "news"},
    {"id": "weather", "title": "Hava Durumu", "icon": "cloud", "widget": "weather"},
    {"id": "fx", "title": "Döviz Kurları", "icon": "coin", "widget": "fx"},
    {"id": "invoices", "title": "Fatura Taslakları", "icon": "receipt", "widget": "invoices"},
]


# --- önbellek: bayat-iken-yenile -------------------------------------------------------------------------------
_lock = threading.Lock()
_cache = {}  # key -> {"val", "ts", "ev"(çalışan yenileme)}
_CACHE_MAX = 64


def _refresh(key, fn):
    err = None
    try:
        val = fn()
    except Exception as e:  # noqa: BLE001
        val, err = None, f"{type(e).__name__}: {e}"[:160]
    with _lock:
        e = _cache[key]
        if err is None:
            e["val"], e["ts"], e["err"] = val, time.monotonic(), None
        else:
            e["err"] = err
            e["ts"] = time.monotonic() - e["ttl"] + min(e["ttl"], 30)  # 30 sn sonra yeniden dene
            if e["val"] is None:
                e["val"] = {"error": err}
        ev, e["ev"] = e["ev"], None
    ev.set()


def cached(key, ttl, fn, wait=None):
    """Taze değeri verir; bayatsa arka planda yeniler ve (varsa) bayat değeri hemen döndürür. Hiç değer yoksa
    en çok `wait` sn bekler, sonra {"error": ...}."""
    wait = WAIT if wait is None else wait
    now = time.monotonic()
    with _lock:
        e = _cache.get(key)
        if e is None:
            if len(_cache) >= _CACHE_MAX:
                _cache.pop(min(_cache, key=lambda k: _cache[k]["ts"]), None)
            e = _cache[key] = {"val": None, "ts": 0.0, "ev": None, "ttl": ttl, "err": None}
        if e["val"] is not None and now - e["ts"] < ttl:
            return e["val"]
        e["ttl"] = ttl
        if e["ev"] is None:
            e["ev"] = threading.Event()
            threading.Thread(target=_refresh, args=(key, fn), name="hud-fetch", daemon=True).start()
        ev = e["ev"]
        if e["val"] is not None:
            return e["val"]
    ev.wait(wait)
    with _lock:
        return e["val"] if e["val"] is not None else {"error": "Veri henüz hazır değil."}


def clear_cache():
    with _lock:
        _cache.clear()


def _config():
    try:
        d = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _fetch(url, limit=MAX_FEED):
    """URL -> bayt (tek yer: testlerde yamalanır). Zaman aşımı HTTP_TIMEOUT."""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        return r.read(limit)


def _fetch_json(url):
    return json.loads(_fetch(url, 1 << 18).decode("utf-8"))


# --- sistem ----------------------------------------------------------------------------------------------------
def _telemetry():
    f = sys.modules.get("friday")
    fn = getattr(f, "ui_telemetry", None) if f else None
    if fn is None:
        import uibridge
        fn = uibridge.ui_telemetry
    return fn()


_cpu_primed = False


def _cores():
    global _cpu_primed
    try:
        import psutil
        iv = None if _cpu_primed else 0.1  # ilk çağrı anlık ölçüm ister (aksi halde hep 0)
        _cpu_primed = True
        return [round(float(x), 1) for x in psutil.cpu_percent(percpu=True, interval=iv)]
    except Exception:  # noqa: BLE001
        return []


def _uptime():
    try:
        import psutil
        return int(time.time() - psutil.boot_time())
    except Exception:  # noqa: BLE001
        return int(time.time() - _STARTED)


def _system():
    t = _telemetry() or {}
    return {
        "gpu": {"temp": t.get("gpu_temp"), "vram_used": t.get("vram_used"), "vram_total": t.get("vram_total"),
                "util": t.get("gpu_util")},
        "ram": {"used": t.get("ram_used"), "total": t.get("ram_total")},
        "cpu": {"cores": _cores()},
        "tokens_per_s": t.get("tps"),
        "ctx": t.get("ctx"),
        "uptime_s": _uptime(),
    }


# --- ağ (tailscale) ----------------------------------------------------------------------------------------------
def _tailscale_exe():
    exe = shutil.which("tailscale")
    if exe:
        return exe
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        root = os.environ.get(env)
        if root and (p := Path(root, "Tailscale", "tailscale.exe")).is_file():
            return str(p)
    return None


def _run_tailscale():
    exe = _tailscale_exe()
    if not exe:
        return None
    r = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=5,
                       stdin=subprocess.DEVNULL, creationflags=_NOWIN, encoding="utf-8", errors="replace")
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError("tailscale durumu okunamadı")
    return json.loads(r.stdout)


def _net():
    d = _run_tailscale()
    if d is None:
        return {"tailscale": {"up": False, "devices": []}, "error": "Tailscale kurulu değil."}
    devices = []
    me = d.get("Self") or {}
    if me:
        devices.append({"name": me.get("HostName") or "", "online": bool(me.get("Online", True)),
                        "os": me.get("OS") or "", "self": True})
    for p in (d.get("Peer") or {}).values():
        devices.append({"name": p.get("HostName") or "", "online": bool(p.get("Online")), "os": p.get("OS") or ""})
    devices.sort(key=lambda x: (not x.get("self"), not x["online"], x["name"].lower()))
    for x in devices:
        x.pop("self", None)
    return {"tailscale": {"up": d.get("BackendState") == "Running", "devices": devices}}


# --- bugün ---------------------------------------------------------------------------------------------------------
def _today():
    import reminders
    now = datetime.now()
    d0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    d2 = d0 + timedelta(days=2)
    lo, hi = d0.isoformat(timespec="minutes"), d2.isoformat(timespec="minutes")
    items = []
    with contextlib.closing(reminders._cal()) as db:
        rems = db.execute("SELECT due, text, done FROM reminders WHERE due >= ? AND due < ? ORDER BY due",
                          (lo, hi)).fetchall()
        evs = db.execute("SELECT start, title FROM events WHERE start >= ? AND start < ? ORDER BY start",
                         (lo, hi)).fetchall()

    def add(when, title, done):
        try:
            dt = datetime.fromisoformat(str(when))
        except (TypeError, ValueError):
            return
        items.append((dt, {"time": f"{dt:%H:%M}", "title": str(title or ""), "done": bool(done),
                           "day": "bugün" if dt.date() == d0.date() else "yarın"}))
    for due, text, done in rems:
        add(due, text, done)
    for start, title in evs:
        add(start, title, datetime.fromisoformat(str(start)) < now if start else False)
    items.sort(key=lambda x: x[0])
    return {"items": [i for _, i in items]}


# --- haberler ------------------------------------------------------------------------------------------------------
def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _ts(text):
    text = (text or "").strip()
    if not text:
        return 0
    try:
        return int(parsedate_to_datetime(text).timestamp())
    except (TypeError, ValueError):
        pass
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp())
    except ValueError:
        return 0


def parse_feed(raw, source, category):
    """RSS 2.0 ya da Atom -> [{source,category,title,url,ts}]. Bozuk XML ValueError."""
    try:
        root = ET.fromstring(raw.lstrip(b"\xef\xbb\xbf"))
    except ET.ParseError as e:
        raise ValueError(f"RSS ayrıştırılamadı: {e}") from None
    out = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        title = url = date = ""
        for c in el:
            n = _local(c.tag)
            if n == "title" and not title:
                title = (c.text or "").strip()
            elif n == "link" and not url:
                url = (c.get("href") or c.text or "").strip()
            elif n in ("pubDate", "published", "updated", "date") and not date:
                date = c.text or ""
        title = re.sub(r"\s+", " ", title)
        if title and url.startswith(("http://", "https://")):
            out.append({"source": source, "category": category, "title": title, "url": url, "ts": _ts(date)})
    return out


def _news(ids):
    cfg = _config().get("news_sources") or {}
    items, errors = [], []
    results = {}

    def work(i):
        name, cat, url = cfg.get(i) and (cfg[i].get("name", i), cfg[i].get("category", "gündem"), cfg[i]["url"]) \
            or NEWS_SOURCES[i]
        try:
            results[i] = parse_feed(_fetch(url), name, cat)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {type(e).__name__}")
    ts = [threading.Thread(target=work, args=(i,), daemon=True) for i in ids]
    for t in ts:
        t.start()
    end = time.monotonic() + HTTP_TIMEOUT + 2
    for t in ts:
        t.join(max(0.0, end - time.monotonic()))
    for i in ids:
        items.extend(results.get(i, [])[:15])
    if not items:
        raise RuntimeError("Haber kaynaklarına ulaşılamadı: " + ", ".join(errors or ["zaman aşımı"]))
    items.sort(key=lambda x: x["ts"], reverse=True)
    out = {"items": items[:NEWS_LIMIT]}
    if errors:
        out["partial"] = errors
    return out


def _news_ids(sources):
    cfg = _config().get("news_sources") or {}
    known = set(NEWS_SOURCES) | set(cfg)
    want = [s for s in re.split(r"[,\s]+", sources or "") if s in known]
    return tuple(dict.fromkeys(want)) or tuple(i for i in (_config().get("default_news") or DEFAULT_NEWS) if i in known) \
        or DEFAULT_NEWS


# --- hava ------------------------------------------------------------------------------------------------------------
_geo = {}


def _weather(city):
    g = _geo.get(city.lower())
    if g is None:
        d = _fetch_json("https://geocoding-api.open-meteo.com/v1/search?name=" + quote(city) + "&count=1&language=tr")
        res = (d.get("results") or [None])[0]
        if not res:
            raise RuntimeError(f"Şehir bulunamadı: {city}")
        g = _geo[city.lower()] = (res["latitude"], res["longitude"], res.get("name") or city)
    lat, lon, name = g
    d = _fetch_json(f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
                    "&current=temperature_2m,weather_code&timezone=auto")
    cur = d["current"]
    code = int(cur.get("weather_code", -1))
    return {"city": name, "temp_c": round(float(cur["temperature_2m"]), 1), "desc": WMO.get(code, "Bilinmiyor")}


# --- döviz -----------------------------------------------------------------------------------------------------------
def _fx_frankfurter(code):
    start = (datetime.now() - timedelta(days=10)).strftime("%Y-%m-%d")
    d = _fetch_json(f"https://api.frankfurter.app/{start}..?from={code}&to=TRY")
    days = sorted(d["rates"].items())
    last = float(days[-1][1]["TRY"])
    prev = float(days[-2][1]["TRY"]) if len(days) > 1 else last
    return {"code": code, "try": round(last, 4), "change_pct": round((last - prev) / prev * 100, 2) if prev else 0.0}


def _fx_tcmb(codes):
    root = ET.fromstring(_fetch("https://www.tcmb.gov.tr/kurlar/today.xml", 1 << 18))
    out = []
    for cur in root.iter("Currency"):
        code = cur.get("CurrencyCode")
        if code in codes:
            unit = float(cur.findtext("Unit") or 1)
            out.append({"code": code, "try": round(float(cur.findtext("ForexSelling") or 0) / unit, 4),
                        "change_pct": 0.0})
    return out


def _fx(codes):
    rates, err = [], None
    for c in codes:
        try:
            rates.append(_fx_frankfurter(c))
        except Exception as e:  # noqa: BLE001
            err = e
    if not rates:
        try:
            rates = _fx_tcmb(set(codes))
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"Kur kaynaklarına ulaşılamadı ({type(err or e).__name__})") from None
    if not rates:
        raise RuntimeError("Kur bulunamadı.")
    return {"rates": rates}


# --- faturalar ---------------------------------------------------------------------------------------------------
def _invoices():
    import workflows
    with contextlib.closing(workflows._db()) as db:
        n = db.execute("SELECT COUNT(*) FROM invoice_drafts WHERE status='draft'").fetchone()[0]
    return {"pending": int(n)}


# --- durum çipleri -------------------------------------------------------------------------------------------------
def _now_playing():
    try:
        import spotify
        if not spotify.TOKEN_FILE.exists():
            return None
        data = spotify._api("GET", "/me/player/currently-playing")
        it = (data or {}).get("item")
        if not it:
            return {"title": "", "artist": "", "playing": False}
        return {"title": it.get("name", ""), "artist": spotify._artist_names(it),
                "playing": bool(data.get("is_playing"))}
    except Exception:  # noqa: BLE001
        return None


def _volume():
    try:
        import comtypes
        comtypes.CoInitialize()
        try:
            from pycaw.pycaw import AudioUtilities
            return round(AudioUtilities.GetSpeakers().EndpointVolume.GetMasterVolumeLevelScalar() * 100)
        finally:
            comtypes.CoUninitialize()
    except Exception:  # noqa: BLE001
        return None


def _unread_mail():
    try:
        import gmail
        if not gmail.TOKEN_FILE.exists():
            return None
        gmail.QUIET.on = True
        return int(gmail._api("GET", f"{gmail.GMAIL}/messages", q="is:unread", maxResults=1)["resultSizeEstimate"])
    except Exception:  # noqa: BLE001
        return None


def _status():
    f = sys.modules.get("friday")
    return {"now_playing": _now_playing() or {"title": "", "artist": "", "playing": False},
            "volume": _volume(), "mode": getattr(f, "PERF_MODE", None) if f else None,
            "unread_mail": _unread_mail()}


# --- yerleşim ----------------------------------------------------------------------------------------------------
def get_layout():
    try:
        return {"layout": json.loads(LAYOUT_FILE.read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        return {"layout": None}


def save_layout(body):
    """POST gövdesi {"layout": ...}. (status, json)."""
    if len(body) > MAX_LAYOUT:
        return 413, {"ok": False, "error": "Yerleşim 200 KB sınırını aşıyor."}
    try:
        req = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return 400, {"ok": False, "error": "Geçersiz JSON."}
    if not isinstance(req, dict) or "layout" not in req:
        return 400, {"ok": False, "error": "{\"layout\": ...} gerekli."}
    data = json.dumps(req["layout"], ensure_ascii=False).encode("utf-8")
    tmp = LAYOUT_FILE.with_suffix(".tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, LAYOUT_FILE)
    except OSError:
        return 500, {"ok": False, "error": "Yerleşim kaydedilemedi."}
    return 200, {"ok": True}


# --- yönlendirme ---------------------------------------------------------------------------------------------------
def handle_get(path, q):
    """path: /api/hud/<ad>, q: {param: [değer]} (parse_qs). (status, obj)."""
    name = path[len("/api/hud/"):].strip("/")
    one = lambda k, d="": (q.get(k) or [d])[0]  # noqa: E731
    if name == "system":
        return 200, cached("system", 1, _system)
    if name == "net":
        return 200, cached("net", 15, _net)
    if name == "today":
        try:
            return 200, _today()
        except Exception as e:  # noqa: BLE001
            return 200, {"items": [], "error": f"{type(e).__name__}"}
    if name == "news":
        ids = _news_ids(one("sources"))
        return 200, cached("news:" + ",".join(ids), 600, lambda: _news(ids))
    if name == "weather":
        city = (one("city") or _config().get("city") or "İstanbul").strip()[:60]
        return 200, cached("weather:" + city.lower(), 900, lambda: _weather(city))
    if name == "fx":
        codes = tuple(dict.fromkeys(c for c in re.split(r"[,\s]+", one("codes", "USD,EUR").upper())
                                    if re.fullmatch(r"[A-Z]{3}", c) and c != "TRY"))[:8] or ("USD", "EUR")
        return 200, cached("fx:" + ",".join(codes), 1800, lambda: _fx(codes))
    if name == "invoices":
        try:
            return 200, _invoices()
        except Exception as e:  # noqa: BLE001
            return 200, {"pending": 0, "error": f"{type(e).__name__}"}
    if name == "status":
        return 200, cached("status", 10, _status)
    if name == "layout":
        return 200, get_layout()
    if name == "commands":
        return 200, {"commands": COMMANDS}
    return 404, {"ok": False, "error": "Bulunamadı."}
