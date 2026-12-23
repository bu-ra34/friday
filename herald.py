"""Kendiliğinden haber verme: sorulmadan, kısa ve seyrek. "Efendim, 10 dakika sonra Tasarım toplantınız var",
"Bellek %94 dolu, en çok Chrome kullanıyor", "Pil %12, şarja takmak iyi olur".

Kurallar (abartmadan):
- Her olay bir kez söylenir; sistem uyarıları aynı tür için saatte en çok bir kez.
- Takvim dışındaki uyarılar arasında en az MIN_GAP_MIN dakika.
- Sessiz saatlerde (varsayılan 23:00-08:00) sesli söylenmez, yalnız ekrana not düşer.
- Odak ya da toplantı modunda yalnız takvim uyarısı gelir.
- Bir konuşma turu sürerken söylenmez, sonraki kontrolde söylenir.
FRIDAY_HABER=0 kapatır; FRIDAY_HABER_DK=10 toplantıdan kaç dakika önce; FRIDAY_SESSIZ=23:00-08:00."""
import os
import threading
import time
from datetime import datetime, timedelta

ON = os.environ.get("FRIDAY_HABER", "1") != "0"
def _int_env(name, default, lo=1, hi=120):
    try:
        return min(hi, max(lo, int(os.environ.get(name, "") or default)))
    except ValueError:  # "10dk" gibi yazımlar açılışı çökertmesin
        return default


LEAD_MIN = _int_env("FRIDAY_HABER_DK", 10)
MIN_GAP_MIN = 5
SYS_COOLDOWN_MIN = 60
INTERVAL = 60

# friday.py bağlar
EVENTS = None     # (başlangıç, bitiş) -> [{"id", "start": datetime, "title", "location"}]
SYSTEM = None     # () -> {"ram": %, "top": ad, "disk_free_gb": float, "battery": % | None, "plugged": bool | None}
DELIVER = None    # (metin, sesli: bool) -> None
BUSY = None       # () -> True ise (tur sürüyor) bu kontrol atlanır
MODE = None       # () -> etkin çalışma modu adı ya da None

_seen = {}        # anahtar -> son söylenme zamanı (time.monotonic)
_state = {"last": 0.0, "thread": None, "stop": threading.Event()}


def quiet(now=None):
    """Sessiz saatlerde mi (gece yarısını aşan aralık desteklenir)."""
    now = now or datetime.now()
    span = os.environ.get("FRIDAY_SESSIZ", "23:00-08:00")
    try:
        a, b = [datetime.strptime(x.strip(), "%H:%M").time() for x in span.split("-")]
    except ValueError:
        return False
    t = now.time()
    return (a <= t or t < b) if a > b else (a <= t < b)


def _calendar(now):
    if EVENTS is None:
        return []
    out = []
    try:
        events = EVENTS(now, now + timedelta(minutes=LEAD_MIN))
    except Exception:  # bağlantı yok / giriş yok: sessizce atla
        return []
    for e in events:
        start = e.get("start")
        if not isinstance(start, datetime):
            continue
        mins = int(round((start - now).total_seconds() / 60))
        if 0 <= mins <= LEAD_MIN:
            where = f" ({e['location']})" if e.get("location") else ""
            when = "şimdi başlıyor" if mins <= 1 else f"{mins} dakika sonra"
            out.append((f"cal:{e.get('id') or e.get('title')}:{start:%Y%m%d%H%M}", "takvim",
                        f"{when}: {e.get('title') or 'etkinlik'}{where}."))
    return out


def _system():
    if SYSTEM is None:
        return []
    try:
        s = SYSTEM() or {}
    except Exception:
        return []
    out = []
    ram = s.get("ram")
    if isinstance(ram, (int, float)) and ram >= 92 and not s.get("own_brain"):  # kendi beynimiz: o zaten uyutulur
        out.append(("sys:ram", "sistem", f"bellek %{ram:.0f} dolu" + (f", en çok {s['top']} kullanıyor" if s.get("top")
                                                                       else "") + ". Yavaşlama olabilir."))
    free = s.get("disk_free_gb")
    if isinstance(free, (int, float)) and free < 5:
        out.append(("sys:disk", "sistem", f"diskte yalnız {free:.1f} GB boş yer kaldı.".replace(".", ",", 1)))
    bat, plugged = s.get("battery"), s.get("plugged")
    if isinstance(bat, (int, float)) and bat <= 15 and plugged is False:
        out.append(("sys:battery", "sistem", f"pil %{bat:.0f}, şarja takmak iyi olur."))
    return out


def check(now=None, mono=None):
    """Bir kontrol: söylenmesi gerekenleri bulur, kurallara göre iletir. Dönüş: iletilen metinler."""
    if not ON or DELIVER is None:
        return []
    now = now or datetime.now()
    mono = time.monotonic() if mono is None else mono
    if BUSY is not None and BUSY():
        return []
    mode = MODE() if MODE is not None else None
    sent = []
    for key, kind, text in _calendar(now) + _system():
        if key in _seen and (kind == "takvim" or mono - _seen[key] < SYS_COOLDOWN_MIN * 60):
            continue
        if kind != "takvim":
            if mode in ("odak", "toplantı"):
                continue
            if mono - _state["last"] < MIN_GAP_MIN * 60 and _state["last"]:
                continue
        _seen[key] = mono
        if kind != "takvim":
            _state["last"] = mono
        try:
            DELIVER(text[0].upper() + text[1:], not quiet(now))
            sent.append(text)
        except Exception:
            pass
    if len(_seen) > 500:  # eski anahtarlar birikmesin
        for k in sorted(_seen, key=_seen.get)[:250]:
            _seen.pop(k, None)
    return sent


def _loop():
    while not _state["stop"].wait(INTERVAL):
        try:
            check()
        except Exception:
            pass


def start():
    if not ON or (_state["thread"] is not None and _state["thread"].is_alive()):
        return False
    _state["stop"].clear()
    _state["thread"] = threading.Thread(target=_loop, daemon=True, name="haberci")
    _state["thread"].start()
    return True


def stop():
    _state["stop"].set()
