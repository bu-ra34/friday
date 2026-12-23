"""Modelsiz anında cevaplar: döviz, hava, namaz vakti. Kısa ve net sorular modele gitmeden, önbellekten (yoksa tek
bir ağ isteğiyle) cevaplanır. Emin olunmayan her durumda None döner ve soru her zamanki gibi modele gider.

Kaynaklar: döviz frankfurter.app (yedek TCMB), hava open-meteo (hud.py ile aynı), namaz vakti aladhan.com
(Diyanet hesap yöntemi, method=13). Değerler hud.cached ile saklanır: bayatsa eski değer hemen döner, arkada yenilenir.
FRIDAY_QUICK=0 kapatır."""
import os
import re
from datetime import datetime, timedelta
from urllib.parse import quote

import hud

# Test veritabanıyla (FRIDAY_DB) çalışırken kapalı: testler ağa çıkmasın, modele giden yolu denesin. FRIDAY_QUICK=1 açar.
ON = os.environ.get("FRIDAY_QUICK", "0" if os.environ.get("FRIDAY_DB") else "1") != "0"
WAIT = 2.5          # önbellek boşken ağ için en çok bekleme (sn); sonra modele bırakılır
MAX_WORDS = 8       # daha uzun cümleler (karşılaştırma, geçmiş, yorum) modele

FX = {"dolar": "USD", "dolar kuru": "USD", "usd": "USD", "euro": "EUR", "avro": "EUR", "eur": "EUR",
      "sterlin": "GBP", "pound": "GBP", "gbp": "GBP"}
FX_NAME = {"USD": "Dolar", "EUR": "Euro", "GBP": "Sterlin"}
_FX_Q = re.compile(r"\b(dolar|usd|euro|avro|eur|sterlin|pound|gbp)\w*\b.*\b(kaç|ne\s*kadar|kuru?|fiyatı|kaçta|"
                   r"ne\s*durumda)\b|\b(kaç|ne\s*kadar)\b.*\b(dolar|euro|avro|sterlin)\b", re.I)
_WEATHER_Q = re.compile(r"\bhava\b.*\b(nasıl|kaç\s*derece|durumu|sıcaklık|soğuk\s*mu|sıcak\s*mı)\b|"
                        r"\bdışarı(?:sı)?\b.*\b(kaç\s*derece|soğuk\s*mu|sıcak\s*mı)\b", re.I)
_SYS_Q = re.compile(r"\b(bilgisayar(?:ım)?|pc|sistem)\b.*\b(nasıl|durum\w*|yorul\w*|kasıyor|zorlan\w*)\b|"
                    r"\b(ram|bellek|işlemci|cpu|disk)\b.*\b(ne\s*durumda|kaç|nasıl|dolu\s*mu|kullanım\w*|ne\s*kadar)\b",
                    re.I)
_NAMAZ_Q = re.compile(r"\b(namaz\w*|ezan\w*|imsak|iftar|sahur)\b|\b(öğle|ikindi|akşam|yatsı)\s+(namaz\w*|ezan\w*|vakti)\b",
                      re.I)
_NAMAZ_ASK = re.compile(r"\b(kaçta|ne\s*zaman|vakti|vakitleri|saat\s*kaç|kaç\s*dakika|okunuyor|okunacak)\b", re.I)
# geçmiş, tahmin, yorum, dönüşüm, hesap: modele bırak
_NOT_NOW = re.compile(r"\b(dün|geçen|yarın|hafta|ay(?:lık)?|yıl|grafik|neden|niye|tahmin|yorum|olacak|düşer|"
                      r"yükselir|çevir|hesapla|\d+\s*(?:dolar|euro|tl|lira)|akşam\s+hava|gece|sabah\s+hava|"
                      r"hafta\s*sonu|önümüzdeki)\b", re.I)
PRAYERS = (("imsak", "Fajr", "İmsak"), ("güneş", "Sunrise", "Güneş"), ("öğle", "Dhuhr", "Öğle"),
           ("ikindi", "Asr", "İkindi"), ("akşam", "Maghrib", "Akşam"), ("yatsı", "Isha", "Yatsı"))
_CITY = re.compile(r"\b([A-ZÇĞİÖŞÜ][a-zçğıöşü]+(?:\s[A-ZÇĞİÖŞÜ][a-zçğıöşü]+)?)['’](?:da|de|ta|te|nda|nde)\b")


def answer(text):
    """Soru anında cevaplanabiliyorsa cevap metni, yoksa None."""
    if not ON:
        return None
    t = (text or "").strip()
    if not t or len(t.split()) > MAX_WORDS or _NOT_NOW.search(t):
        return None
    try:
        if _NAMAZ_Q.search(t) and (_NAMAZ_ASK.search(t) or re.search(r"\bezan(ı)?\b", t, re.I)):
            return _namaz(t)
        if _FX_Q.search(t):
            return _fx(t)
        if _WEATHER_Q.search(t):
            return _weather(t)
        if _SYS_Q.search(t):
            return _system()
    except Exception:  # hiçbir ağ/biçim hatası turu bozmasın: model cevaplar
        return None
    return None


def warm():
    """Açılışta arka planda: ilk soru da anında gelsin (hata sessiz)."""
    if not ON:
        return
    for key, fn in (("fx:USD,EUR", lambda: hud._fx(["USD", "EUR"])), (f"weather:{_home().lower()}",
                                                                      lambda: hud._weather(_home()))):
        try:
            hud.cached(key, 600, fn, wait=0)
        except Exception:
            pass
    try:
        _times(_home(), datetime.now(), wait=0)
    except Exception:
        pass


def _home():
    return (hud._config().get("city") or "İstanbul").strip()[:60]


def _city(text):
    m = _CITY.search(text)
    return m.group(1) if m else _home()


def _tr_num(x, digits=2):
    return f"{x:,.{digits}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _loc(word):
    """Bulunma eki: İstanbul'da, İzmir'de, Antep'te."""
    vowels = [c for c in word.lower() if c in "aeıioöuü"]
    back = (vowels[-1] if vowels else "a") in "aıou"
    hard = word[-1].lower() in "çfhkpsşt"
    return f"{word}'{'t' if hard else 'd'}{'a' if back else 'e'}"


def _fx(text):
    low = text.lower()
    codes = []
    for word, code in FX.items():
        if re.search(r"\b" + re.escape(word), low) and code not in codes:
            codes.append(code)
    if not codes:
        return None
    key = "fx:" + ",".join(sorted(codes))
    data = hud.cached(key, 600, lambda: hud._fx(codes), wait=WAIT)
    rates = {r["code"]: r for r in (data or {}).get("rates") or []}
    parts = []
    for c in codes:
        r = rates.get(c)
        if not r or not r.get("try"):
            return None
        chg = r.get("change_pct") or 0
        trend = f" (önceki güne göre %{_tr_num(abs(chg))} {'yukarı' if chg > 0 else 'aşağı'})" if abs(chg) >= 0.05 else ""
        parts.append(f"{FX_NAME[c]} {_tr_num(r['try'])} TL{trend}")
    return "Efendim, " + ", ".join(parts) + "."


def _weather(text):
    city = _city(text)
    data = hud.cached("weather:" + city.lower(), 900, lambda: hud._weather(city), wait=WAIT)
    if not data or data.get("error") or data.get("temp_c") is None:
        return None
    desc = str(data.get("desc") or "").lower()
    return f"Efendim, {_loc(data.get('city') or city)} şu an {_tr_num(data['temp_c'], 0 if data['temp_c'] % 1 == 0 else 1)} " \
           f"derece{', ' + desc if desc and desc != 'bilinmiyor' else ''}."


def _system():
    """İşlemci, bellek ve sistem diski (psutil, ağ yok). En çok yük bindiren süreci de söyler."""
    import psutil
    cpu = psutil.cpu_percent(interval=0.3)
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\" if os.name == "nt" else "/")
    out = (f"Efendim, işlemci %{cpu:.0f}, bellek %{mem.percent:.0f} dolu ({_tr_num(mem.available / 2**30, 1)} GB boş), "
           f"disk %{disk.percent:.0f} dolu ({_tr_num(disk.free / 2**30, 0)} GB boş)")
    top = None
    try:
        procs = [(p.info["memory_info"].rss, p.info["name"]) for p in psutil.process_iter(["name", "memory_info"])
                 if p.info.get("memory_info")]
        top = max(procs)[1] if procs else None
    except Exception:
        pass
    if top and mem.percent >= 80:
        out += f". Belleği en çok {top} kullanıyor"
    return out + "."


def _times(city, day, wait=WAIT):
    ds = day.strftime("%d-%m-%Y")
    url = (f"https://api.aladhan.com/v1/timingsByCity/{ds}?city={quote(city)}&country=Turkey&method=13")
    data = hud.cached(f"namaz:{city.lower()}:{ds}", 6 * 3600, lambda: hud._fetch_json(url)["data"]["timings"],
                      wait=wait)
    if not isinstance(data, dict) or data.get("error"):
        return None
    return data


def _hm(s):
    return str(s or "").split(" ")[0][:5]


def _namaz(text, now=None):
    now = now or datetime.now()
    city = _city(text)
    times = _times(city, now)
    if not times:
        return None
    low = text.lower()
    if "iftar" in low:
        low += " akşam"
    if "sahur" in low:
        low += " imsak"
    want = next(((tr, key, label) for tr, key, label in PRAYERS if tr in low), None)
    where = _loc(city)
    if want:
        hm = _hm(times.get(want[1]))
        if not re.fullmatch(r"\d\d:\d\d", hm):
            return None
        noun = "vakti" if want[0] in ("imsak", "güneş") else "ezanı"
        return f"Efendim, {where} bugün {want[0]} {noun} saat {hm}."  # .lower() "İ"yi bozar
    for tr, key, _label in PRAYERS:  # sıradaki vakit
        hm = _hm(times.get(key))
        if not re.fullmatch(r"\d\d:\d\d", hm):
            return None
        at = now.replace(hour=int(hm[:2]), minute=int(hm[3:]), second=0, microsecond=0)
        if at > now:
            mins = int((at - now).total_seconds() // 60)
            left = f"{mins // 60} saat {mins % 60} dakika" if mins >= 60 else f"{mins} dakika"
            return f"Efendim, {where} sıradaki vakit {tr}, saat {hm} ({left} sonra)."
    tomorrow = _times(city, now + timedelta(days=1))
    hm = _hm((tomorrow or {}).get("Fajr"))
    if re.fullmatch(r"\d\d:\d\d", hm):
        return f"Efendim, {where} bugünkü vakitler bitti; yarın imsak saat {hm}."
    return None
