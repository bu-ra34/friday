"""Aramaların konuşma mantığı (sürüm 1.6): kimlik, güvenlik, hızlı mod, randevu, özet, "kim aradı".

Sesli görüşmeler WhatsApp Desktop üzerinden yürür (wacall.py: TTS -> VB-Cable -> WhatsApp mikrofonu; WhatsApp sesi ->
WASAPI loopback -> STT). Hücresel aramada Android, uygulamanın sesini hatta vermez (root'suz telefonda yapay zekâ
konuşamaz): meşgulken telefon aramayı reddeder ve arayana SMS atar; SMS cevapları burada kısa bir yazışmayla
yürür (en çok SMS_MAX_MSGS mesaj, SMS_WINDOW_SEC süre, aynı güvenlik kuralları).
Ses ASLA kaydedilmez; yalnız metin dökümü ve özet saklanır (memory.db / FRIDAY_DB, `calls` tablosu).

Olaylar (handle): start | heard | audio | end | error (sesli görüşme), rejected (telefon hücresel aramayı reddetti,
SMS durumu) | sms (arayandan gelen SMS; cevap "say" SMS olarak gider). Cevap: {"ok", "say", "end", "max_sec"}.
Güvenlik: kimlik cümlesi sabit ve her aramanın ilk cümlesi; doğrulama kodu / şifre / para isteği -> kibar ret ve
kapat; çıktı süzgeci gizli bilgi gibi görünen rakamları ve IBAN'ı keser; azami süre (varsayılan 10 dk).
"""
import base64
import contextlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
SECTION = "phone"
HINTS = (r"kim arad\w*|beni arayan\w*|arayanlar\w*|cevapsız arama\w*|son arama\w*|kim yazd\w*|gelen sms\w*")

MAX_CALL_SEC = int(os.environ.get("FRIDAY_CALL_MAX_SEC", "600"))
MAX_TURNS = 40
MAX_AUDIO_BYTES = 16000 * 2 * 30  # 30 sn 16 kHz mono PCM16

# Hooks (friday.main() bağlar; testler sahte verir)
LLM = None         # fn(messages) -> str
NOTIFY = None      # fn(başlık, metin)
TRANSCRIBE = None  # fn(pcm16_bytes, sample_rate) -> str
FACTS = None       # fn(kişi_adı) -> list[str] (yalnız o kişiyle ilgili kısa bilgiler)
BUSY = None        # fn(başlangıç, bitiş) -> [(başlangıç, bitiş)] sahibin dolu aralıkları (Google Takvim); hata = bilinmiyor
CALENDAR_ADD = None  # fn("YYYY-AA-GG SS:DD", başlık, dakika) -> str (Google Takvim'e etkinlik)
APPT_MINUTES = 60

CALLS = {}
_LOCK = threading.Lock()

BUSY_PURPOSE = ("Mesaj al: arayanın kim olduğunu ve neden aradığını öğren, not al. Hiçbir söz verme, randevu/ödeme "
                "kabul etme; sahibin dönüş yapacağını söyle.")


def db_path():
    return os.environ.get("FRIDAY_DB", str(BASE / "memory.db"))


def _prefs():
    try:
        data = json.loads((BASE / "perf_mode.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def owner_name():
    """Arayanlara söylenecek sahip adı/hitabı (ör. "Ayşe Hanım"); kurulum sihirbazı sorar. Boşsa genel ifade."""
    return (os.environ.get("FRIDAY_OWNER_NAME") or str(_prefs().get("owner_name") or "")).strip()


_BACK_VOWELS = "aıou"
_VOWELS = "aeıioöuü"


def _genitive(word):
    """Türkçe ilgi eki: 'Bey' -> "Bey'in", 'Hoca' -> "Hoca'nın"."""
    low = word.lower()
    last_v = next((c for c in reversed(low) if c in _VOWELS), "e")
    v = {"a": "ı", "ı": "ı", "o": "u", "u": "u", "e": "i", "i": "i", "ö": "ü", "ü": "ü"}[last_v]
    return f"{word}'{'n' if low[-1] in _VOWELS else ''}{v}n"


def owner_title():
    return owner_name() or "telefon sahibi"


def identification():
    """Kanunen ilk cümle: kim olduğunu söyle."""
    name = owner_name()
    if not name:
        return "Merhaba, ben FRIDAY, telefon sahibinin asistanıyım."
    return f"Merhaba, ben {_genitive(name)} asistanı FRIDAY."


def busy_active(manual, follow_dnd, interruption_filter, filter_all=1):
    """CallAgent.busyActive aynası: elle açık ya da (ayar açık ve Rahatsız Etme modu açık) ise meşgul."""
    return bool(manual) or (bool(follow_dnd) and interruption_filter not in (filter_all, 0, None))


# --- Hücresel arama meşgulken: reddet + SMS (SmsAgent.java aynası; telefon PC'siz de aynı kuralla çalışır) ----------
SMS_GAP_SEC = 30 * 60      # aynı numaraya en çok 30 dakikada bir otomatik SMS
SMS_MAX_MSGS = 5           # bir yazışmada FRIDAY'in en çok cevap sayısı (sonuncusu kapanış)
SMS_WINDOW_SEC = 60 * 60   # yazışma penceresi: reddedilen aramadan sonra 1 saat
SMS_SESSIONS = {}          # ulusal numara -> yazışma kimliği


def sms_text():
    """Reddedilen aramadan sonra arayana giden SMS (uygulama PC'den alır, PC kapalıyken kendi kopyasını kullanır)."""
    return identification() + " Kendisi şu an müsait değil. Buraya yazabilir veya WhatsApp'tan arayabilirsiniz."


def missed_text():
    """1.6.2 "Açmadığım aramalara mesaj at": sahip açmadan biten aramadan sonra arayana giden SMS."""
    return identification() + " Kendisi şu an telefona bakamadı, size en kısa sürede dönecek. İsterseniz buraya yazabilirsiniz."


def national(number):
    """'+90 532 111 22 33' / '0532...' / '532...' -> '5321112233'. Rakam dışı (ör. 'TURKCELL') -> ''."""
    raw = str(number or "").strip()
    if not raw or not re.fullmatch(r"\+?[\d \-()]+", raw):
        return ""
    d = re.sub(r"\D", "", raw)
    if len(d) == 12 and d.startswith("90"):
        return d[2:]
    if len(d) == 11 and d.startswith("0"):
        return d[1:]
    return d


def is_mobile(number):
    """Yalnız Türkiye cep numarası (5xx xxx xx xx). Kısa kodlar (ör. 4441234, 3434), sabit hatlar, yabancı ve
    gizli numaralar, harfli gönderenler: hayır (yanlış yere SMS atmaktansa hiç atmamak)."""
    d = national(number)
    return len(d) == 10 and d[0] == "5"


def sms_decision(number, last_sent=None, now=None):
    """(gönderilsin_mi, neden). last_sent: o numaraya son otomatik SMS zamanı (sn)."""
    now = time.time() if now is None else now
    if not is_mobile(number):
        return False, "cep numarası değil"
    if last_sent is not None and now - last_sent < SMS_GAP_SEC:
        return False, "30 dakika içinde zaten SMS gönderildi"
    return True, ""


# --- Güvenlik ------------------------------------------------------------------------------------------------------
_FOLD = str.maketrans("çğıöşüâîû", "cgiosuaiu")


def _fold(text):
    return str(text or "").replace("İ", "i").replace("I", "ı").lower().translate(_FOLD)


# Ödemenin sadece anılması ("ödemeyi orada yaparsınız") risk değil; kod/şifre/kart/para İSTEMEK risk.
_RISKY = re.compile(
    r"dogrulama|onay kod|guvenlik kod|\bkod(?:u|unu|unuzu)\b|sms ?(?:kod|sifre)|\botp\b|sifre\w*|parola\w*|"
    r"\bpin\b|cvv|kart (?:numara|bilgi)\w*|kredi kart\w*|banka kart\w*|\biban\w*|havale\w*|\beft\b|"
    r"para (?:gonder|yatir|at|iste)\w*|odeme (?:yap(?:man|in|abilir|ar)\w*|bilgi\w*|al(?:ayim|alim|mam)\w*)|"
    r"on ?odeme\w*|kapora\w*|\bborc\w*|tc kimlik|kimlik numara\w*|hesap numara\w*|bitcoin|kripto")
_BYE = re.compile(r"hosca ?kal\w*|gorusmek uzere|gorusuruz|iyi gunler|iyi aksamlar|kapatiyorum|kapatalim|bay ?bay|"
                  r"\bbye\b|allaha ismarladik|tesekkurler,? (?:bu kadar|hepsi bu)")
_SECRETISH = re.compile(r"(?<![\d:])(?:\d[ \-]?){7,}\d?(?![\d:])")
_ISO_DT = re.compile(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{1,2}:\d{2})?")
_PERSONAL_ASK = re.compile(r"adres(?:iniz|inizi|ini|i ne)\w*|e-?posta(?:niz|nizi)\w*|mail(?:iniz|inizi)\w*|"
                           r"dogum tarih(?:iniz|i)\w*|yasiniz\w*|meslegini\w*|is yeriniz\w*|ev adres\w*")


# Karşı taraf FRIDAY'i duymuyor ("alo alo", "ses gelmiyor"): uygulama otomatikte bir sonraki ses yoluna geçer
_NOT_HEARD = re.compile(r"^(?:\W*(?:alo+|efendim|hello|kim[ ]?o)\W*)+$|"
                        r"\bses\w* (?:gelmiyor|yok|duyulmuyor|kesik)|duymuyorum|duyamiyorum|\bkimse yok")
MAX_NOT_HEARD = 4  # uygulamadaki yöntem sayısı


def not_heard(text):
    """Karşı taraf FRIDAY'in sesini almadığını mı söylüyor? (yalnız kısa cümlelerde; uzun cümle gerçek cevaptır)"""
    t = _fold(text)
    return len(t.split()) <= 6 and bool(_NOT_HEARD.search(t))


def is_risky(text):
    return bool(_RISKY.search(_fold(text)))


def asks_personal(text):
    """Ad ve telefon dışında kişisel bilgi isteği (adres, e-posta, doğum tarihi...): sahip kendisi iletir."""
    return bool(_PERSONAL_ASK.search(_fold(text)))


# --- Randevu kısıtları (sahibin isteğinden) ve karar -----------------------------------------------------------------
_DAYS = {"pazartesi": 0, "sali": 1, "carsamba": 2, "persembe": 3, "cuma": 4, "cumartesi": 5, "pazar": 6}
_HM = r"(\d{1,2})(?:[:.](\d{2}))?"


def _pm(h, t):
    """'akşam 6', 'öğleden sonra 3' -> 18 / 15; çıplak 1-7 de akşam sayılır (randevu saatleri)."""
    if h < 12 and ("aksam" in t or "ogleden sonra" in t or "gece" in t or h < 8):
        return h + 12
    return h


def parse_constraints(text, now=None):
    """Sahibin isteğinden randevu penceresi. Açık biçim de olur: 'tarih=2026-12-07..2026-12-11; saat=18:00-21:00'.
    Döner: {"start": date, "end": date, "weekdays": set|None, "after": dk|None, "before": dk|None, "given": bool}."""
    now = now or datetime.now()
    today = now.date()
    t = _fold(text)
    c = {"start": today, "end": today + timedelta(days=14), "weekdays": None, "after": None, "before": None,
         "given": False}
    m = re.search(r"tarih\s*=\s*(\d{4}-\d{2}-\d{2})(?:\s*\.\.\s*(\d{4}-\d{2}-\d{2}))?", t)
    if m:
        c["start"] = date.fromisoformat(m.group(1))
        c["end"] = date.fromisoformat(m.group(2) or m.group(1))
        c["given"] = True
    elif "bugun" in t:
        c.update(start=today, end=today, given=True)
    elif re.search(r"\byarin\b", t):
        c.update(start=today + timedelta(days=1), end=today + timedelta(days=1), given=True)
    elif re.search(r"haftaya|gelecek hafta|onumuzdeki hafta|sonraki hafta", t):
        mon = today + timedelta(days=7 - today.weekday())
        c.update(start=mon, end=mon + timedelta(days=6), given=True)
    elif "bu hafta" in t:
        c.update(start=today, end=today + timedelta(days=6 - today.weekday()), given=True)
    if "hafta sonu" in t:
        c["weekdays"] = {5, 6}
        if c["end"] < c["start"] + timedelta(days=6):
            c["end"] = c["start"] + timedelta(days=6)
        c["given"] = True
    elif "hafta ici" in t:
        c["weekdays"] = {0, 1, 2, 3, 4}
        c["given"] = True
    else:
        named = {d for w, d in _DAYS.items() if re.search(rf"\b{w}\w*", t)}
        if named:
            c["weekdays"] = named
            c["given"] = True
    m = re.search(r"saat\s*=\s*" + _HM + r"\s*-\s*" + _HM, t)
    if m:
        c["after"] = int(m.group(1)) * 60 + int(m.group(2) or 0)
        c["before"] = int(m.group(3)) * 60 + int(m.group(4) or 0)
        c["given"] = True
        return c
    m = re.search(_HM + r"\s*(?:ile|-)\s*" + _HM + r"\s*['’]?\w*\s*aras", t)
    if m:
        c["after"] = _pm(int(m.group(1)), t) * 60 + int(m.group(2) or 0)
        c["before"] = _pm(int(m.group(3)), t) * 60 + int(m.group(4) or 0)
    m = re.search(_HM + r"\s*['’]?\s*(?:d|t)[ae]n\s+sonra", t)
    if m:
        c["after"] = _pm(int(m.group(1)), t) * 60 + int(m.group(2) or 0)
    m = re.search(_HM + r"\s*['’]?\s*(?:(?:d|t)[ae]n\s+once|y?[ae]\s+kadar)", t)
    if m:
        c["before"] = _pm(int(m.group(1)), t) * 60 + int(m.group(2) or 0)
    if c["after"] is None and c["before"] is None:
        if "ogleden sonra" in t:
            c["after"] = 12 * 60
        elif "aksam" in t:
            c["after"] = 17 * 60
        elif "sabah" in t or "ogleden once" in t:
            c["before"] = 12 * 60
    if c["after"] is not None or c["before"] is not None:
        c["given"] = True
    return c


def describe_constraints(c):
    gun = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"]
    s = f"{c['start']:%d.%m.%Y}" + (f" – {c['end']:%d.%m.%Y}" if c["end"] != c["start"] else "")
    if c["weekdays"]:
        s += " (yalnız " + ", ".join(gun[d] for d in sorted(c["weekdays"])) + ")"
    lo, hi = _window(c)
    return s + f", saat {lo // 60:02d}:{lo % 60:02d} – {hi // 60:02d}:{hi % 60:02d} arası başlangıç"


def _window(c):
    """Saat penceresi (dk). Hiç saat verilmediyse makul varsayılan 09:00-21:00."""
    if c["after"] is None and c["before"] is None:
        return 9 * 60, 21 * 60
    return (c["after"] if c["after"] is not None else 0), (c["before"] if c["before"] is not None else 24 * 60)


def slot_decision(slot, cons, busy=None, minutes=APPT_MINUTES, now=None):
    """Önerilen randevu saati kabul edilebilir mi? -> ("ok"|"outside"|"busy", açıklama).
    busy: sahibin dolu aralıkları [(bas, bit)] ya da None (takvim bilinmiyor -> yalnız kısıtlara bakılır)."""
    now = now or datetime.now()
    if slot < now:
        return "outside", "geçmiş bir saat"
    if not cons["start"] <= slot.date() <= cons["end"]:
        return "outside", "istenen tarih aralığının dışında"
    if cons["weekdays"] and slot.weekday() not in cons["weekdays"]:
        return "outside", "istenen günlerden değil"
    lo, hi = _window(cons)
    tmin = slot.hour * 60 + slot.minute
    if not lo <= tmin < hi:
        return "outside", "istenen saat aralığının dışında"
    end = slot + timedelta(minutes=minutes)
    for b0, b1 in busy or []:
        if b0 < end and slot < b1:
            return "busy", "sahibin takviminde o saat dolu"
    return "ok", "uygun"


_APPT = re.compile(r"\[\s*RANDEVU\s*:\s*(\d{4}-\d{2}-\d{2})[ T](\d{1,2}):(\d{2})\s*\]", re.I)


def is_goodbye(text):
    return bool(_BYE.search(_fold(text)))


REFUSAL = ("Kusura bakmayın, kod, şifre, kişisel bilgi ya da ödeme konularında yardımcı olamıyorum; "
           "{owner} size kendisi dönecek. İyi günler.")
FAREWELL = "Teşekkür ederim, ilettim. İyi günler."
TIMEOUT_BYE = "Görüşme süremiz doldu, notunuzu ilettim. İyi günler."
NO_MIC = "telefon görüşme sırasında mikrofonu vermiyor"


def guard_reply(text, end=False):
    """LLM çıktısını süz: [BİTİR] işareti, gizli bilgi gibi rakamlar, en çok 2 cümle."""
    t = str(text or "").strip()
    if "[BİTİR]" in t or "[BITIR]" in t.upper():
        end = True
        t = re.sub(r"\[B[İI]T[İI]R\]", "", t, flags=re.I).strip()
    t = re.sub(r"<think>.*?</think>", "", t, flags=re.S).strip()
    bare = _ISO_DT.sub("", t)
    if _SECRETISH.search(bare) or is_risky(bare) and re.search(r"\d", bare):
        return REFUSAL.format(owner=owner_title()), True
    parts = re.split(r"(?<=[.!?])\s+", t)
    t = " ".join(p for p in parts[:CALL_PROFILE["max_sentences"]] if p).strip()
    return (t or "Anlayamadım, tekrar eder misiniz?"), end


# --- Konuşma -------------------------------------------------------------------------------------------------------
def _system_prompt(c):
    owner = owner_title()
    if c["direction"] == "in":
        role = (f"{owner} şu an müsait değil; sen gelen aramayı onun yerine cevaplıyorsun. Görevin: {BUSY_PURPOSE}")
    else:
        role = f"{owner} adına {c['contact'] or c['number'] or 'birini'} arıyorsun. Aramanın amacı: {c['purpose']}"
        now = datetime.now()
        gun = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"][now.weekday()]
        role += (f"\nBugün {now:%d.%m.%Y} {gun}, saat {now:%H:%M}. Randevu/saat ayarlıyorsan sahibin kısıtı: "
                 f"{describe_constraints(c['cons'])}.")
        if c.get("busy"):
            role += " Sahibin dolu saatleri (bunlara randevu alma): " + "; ".join(
                f"{a:%d.%m %H:%M}-{b:%H:%M}" for a, b in c["busy"][:12]) + "."
        role += (" Kısıta uyan bir saati kabul edebilirsin: kabul eden cevabının SONUNA [RANDEVU: YYYY-AA-GG SS:DD] "
                 "yaz (sistem uygunluğu kontrol eder). Önerilen saatlerin hepsi kısıt dışındaysa KABUL ETME; sahibinle "
                 "teyitleşip geri arayacağını söyle ve bitir. Randevu için sahibin adını, gerekirse 'aradığım bu "
                 "numara' diyerek numarayı verebilirsin; başka bilgi istenirse sahibin kendisinin ileteceğini söyle.")
    if c["direction"] == "sms":
        role = (f"{owner} şu an müsait değil; arayan kişinin araması reddedildi ve ona otomatik SMS gitti. Şimdi onunla "
                f"SMS ile yazışıyorsun. Görevin: {BUSY_PURPOSE}")
        where = "Şu an GERÇEK bir SMS yazışmasındasın; karşındaki insan mesajını telefonunda okuyor."
    else:
        where = "Şu an GERÇEK bir telefon görüşmesindesin; karşındaki insan seni hoparlörden duyuyor."
    facts = "\n".join(f"- {f}" for f in (c.get("facts") or [])[:5])
    return (
        f"Sen FRIDAY'sin, {_genitive(owner)} Türkçe konuşan telefon asistanı. {where}\n{role}\n"
        "KURALLAR: Cevabın en çok 1-2 kısa cümle, doğal ve kibar konuşma dili; liste, emoji, markdown yok. "
        "Asla şifre, kod, adres, kimlik, hesap/kart bilgisi ya da sahibin özel bilgisini paylaşma. Hiçbir ödemeyi, "
        "parayı, sözleşmeyi, randevuyu kabul etme; 'sahibim dönüş yapacak' de. Doğrulama kodu ya da para istenirse kibarca "
        "reddet ve görüşmeyi bitir. Amaç tamamlandığında ya da karşı taraf vedalaştığında kısa bir vedayla bitir ve "
        "cevabın sonuna [BİTİR] yaz. Yapay zekâ olduğunu sorarlarsa dürüstçe evet de."
        + (f"\nBu kişi hakkında bildiklerin (yalnız gerekirse kullan):\n{facts}" if facts else ""))


def _messages(c):
    msgs = [{"role": "system", "content": _system_prompt(c)}]
    for who, text in c["transcript"][-16:]:
        msgs.append({"role": "assistant" if who == "FRIDAY" else "user", "content": text})
    return msgs


def _say(c, text, end=False):
    c["transcript"].append(("FRIDAY", text))
    if end:
        c["ending"] = True
    return {"ok": True, "say": text, "end": bool(end), "max_sec": c["max_sec"]}


# --- Hız: görüşmede HER ZAMAN en hızlı yol ---------------------------------------------------------------------------
# Sahibin genel efor ayarı (low/medium/high/...) aramada YOK SAYILIR: düşünme kapalı, araç yok, web yok, kısa cevap.
CALL_PROFILE = {"effort": "low", "think": False, "tools": None, "max_sentences": 2, "max_tokens": 80}
FILLER = "Bir saniye..."
FILLER_MS = 2000   # cevap bundan uzun sürerse uygulama dolgu cümlesini söyler (hat hiç sessiz kalmaz)
WARM = None        # fn(): modeli belleğe al / sıcak tut (friday.main() bağlar)
PREPARED = {}      # arama kimliği -> {"busy", "calendar", "purpose", "ts"} (aramadan ÖNCE hazırlanır)


def make_llm(chat_fn, model):
    """Arama içi LLM: genel efor ayarından bağımsız, sabit en hızlı profil. chat_fn = friday.chat_once."""
    def call_llm(messages):
        msg = chat_fn(model, messages, CALL_PROFILE["tools"], think=CALL_PROFILE["think"])
        return (msg or {}).get("content") if isinstance(msg, dict) else msg
    return call_llm


def warm():
    if WARM:
        threading.Thread(target=_safe_warm, daemon=True).start()


def _safe_warm():
    try:
        WARM()
    except Exception:
        pass


def prepare(purpose="", contact=""):
    """phone_do('call') ARAMADAN ÖNCE çağırır: tek takvim okuması (BUSY) burada yapılır, model ısıtılır.
    Döner: arama kimliği (uygulama 'start' olayında geri yollar)."""
    cid = uuid.uuid4().hex[:12]
    prep = {"busy": None, "calendar": False, "purpose": str(purpose or "")[:500], "ts": time.time()}
    warm()
    if BUSY:
        cons = parse_constraints(purpose)
        try:
            lo = datetime.combine(cons["start"], datetime.min.time())
            hi = datetime.combine(cons["end"], datetime.min.time()) + timedelta(days=1)
            prep["busy"] = [(a, b) for a, b in (BUSY(lo, hi) or [])]
            prep["calendar"] = True
        except Exception:
            pass
    with _LOCK:
        for k in [k for k, v in PREPARED.items() if time.time() - v["ts"] > 600]:
            PREPARED.pop(k, None)
        PREPARED[cid] = prep
    return cid


def start(direction="out", number="", contact="", purpose="", call_id=None, channel=""):
    d = str(direction).lower()
    direction = "sms" if d == "sms" else "in" if d.startswith("in") else "out"
    cid = str(call_id or uuid.uuid4().hex[:12])
    facts = []
    if contact and FACTS:
        try:
            facts = [str(f) for f in (FACTS(contact) or [])][:5]
        except Exception:
            facts = []
    c = {"id": cid, "direction": direction, "number": str(number or "")[:40], "contact": str(contact or "")[:80],
         "purpose": str(purpose or ("" if direction == "out" else BUSY_PURPOSE))[:500], "t0": time.time(),
         "transcript": [], "max_sec": SMS_WINDOW_SEC if direction == "sms" else MAX_CALL_SEC, "facts": facts,
         "turns": 0, "ending": False, "booked": None, "declined_slot": None, "busy": None, "calendar": False,
         "channel": str(channel or ("sms" if direction == "sms" else ""))[:20], "replies": 0}
    c["cons"] = parse_constraints(c["purpose"] if direction == "out" else "")
    prep = PREPARED.pop(cid, None) if call_id else None
    if direction == "out" and prep:  # takvim ARAMADAN ÖNCE (prepare) okundu; görüşme sırasında hiç dış çağrı yok
        c.update(busy=prep.get("busy"), calendar=prep.get("calendar", False))
        if prep.get("purpose") and not purpose:
            c["purpose"] = prep["purpose"]
            c["cons"] = parse_constraints(c["purpose"])
    warm()
    with _LOCK:
        for k in [k for k, v in CALLS.items() if time.time() - v["t0"] > 2 * max(MAX_CALL_SEC, v["max_sec"])]:
            CALLS.pop(k, None)
        CALLS[cid] = c
    first = identification()
    if direction == "sms":
        first = sms_text()
    elif direction == "in":
        first += f" {owner_title()} şu an müsait değil; kim olduğunuzu ve ne için aradığınızı söyler misiniz?"
    r = _say(c, first)
    r.update(id=cid, filler=FILLER, filler_ms=FILLER_MS)
    return r


def heard(cid, text):
    c = CALLS.get(cid)
    if c is None:
        return {"ok": False, "error": "Bilinmeyen arama.", "end": True, "say": ""}
    text = str(text or "").strip()[:1000]
    if not text:
        return {"ok": True, "say": "", "end": False, "max_sec": c["max_sec"]}
    c["transcript"].append(("Karşı taraf", text))
    c["turns"] += 1
    # Giden aramada ilk duyulan, FRIDAY tanıtmadan önceki "Alo"dur: ses yolu sorunu sayılmaz.
    early_hello = c["direction"] == "out" and c["turns"] == 1
    if c["direction"] != "sms" and not early_hello and not_heard(text) and c.get("not_heard", 0) < MAX_NOT_HEARD:
        c["not_heard"] = c.get("not_heard", 0) + 1
        last = next((t for w, t in reversed(c["transcript"]) if w == "FRIDAY"), identification())
        r = _say(c, last)
        r["retry_audio"] = True  # uygulama (otomatik modda) sonraki ses yoluna geçip son cümleyi tekrarlar
        return r
    if is_risky(text):
        c["reason"] = "güvenlik"
        return _say(c, REFUSAL.format(owner=owner_title()), True)
    if time.time() - c["t0"] > c["max_sec"] or c["turns"] > MAX_TURNS:
        c["reason"] = "süre"
        return _say(c, TIMEOUT_BYE, True)
    if is_goodbye(text):
        return _say(c, FAREWELL, True)
    if asks_personal(text):
        return _say(c, f"O bilgiyi {owner_title()} size kendisi iletecek. Başka bir şey gerekiyor mu?")
    if LLM is None:
        return _say(c, f"Notunuzu aldım, {owner_title()} size dönecek. İyi günler.", True)
    try:
        raw = LLM(_messages(c))
    except Exception:
        raw = ""
    if not str(raw or "").strip():
        return _say(c, f"Notunuzu aldım, {owner_title()} size dönecek. İyi günler.", True)
    raw = str(raw)
    m = _APPT.search(raw)
    if m:
        raw = _APPT.sub("", raw).strip()
        verdict = appointment(c, datetime.fromisoformat(f"{m.group(1)} {int(m.group(2)):02d}:{m.group(3)}"))
        if verdict is not None:
            return _say(c, verdict, True)
    reply, end = guard_reply(raw)
    return _say(c, reply, end)


def appointment(c, slot):
    """LLM bir saati kabul etmek istedi: kısıt + takvim kontrolü. Uygunsa None (LLM'in cevabı söylenir) ve kaydedilir;
    değilse kabul edilmez, 'teyitleşip döneceğim' cümlesi döner."""
    if c["direction"] != "out":
        c["declined_slot"] = slot
        return f"Bu konuda söz veremiyorum; {owner_title()} size dönüş yapacak. İyi günler."
    verdict, why = slot_decision(slot, c["cons"], c.get("busy"))
    if verdict == "ok":
        c["booked"] = slot
        return None
    c["declined_slot"] = slot
    c["decline_reason"] = why
    return (f"Bu saati {owner_title()} ile teyitleşip sizi tekrar arayacağım, şimdilik kesinleştirmeyelim. "
            "Teşekkürler, iyi günler.")


def audio(cid, pcm_b64, rate=16000):
    if CALLS.get(cid) is None:
        return {"ok": False, "error": "Bilinmeyen arama.", "end": True, "say": ""}
    try:
        pcm = base64.b64decode(str(pcm_b64 or ""), validate=True)[:MAX_AUDIO_BYTES]
    except Exception:
        return {"ok": False, "error": "Geçersiz ses.", "end": False, "say": ""}
    if TRANSCRIBE is None:
        return {"ok": False, "error": "PC'de konuşma tanıma yok.", "end": False, "say": ""}
    try:
        text = TRANSCRIBE(pcm, int(rate or 16000))  # ses yalnız bellekte; diske yazılmaz
    except Exception:
        text = ""
    r = heard(cid, text)
    r["heard"] = text
    return r


# --- Kapanış: özet + kayıt -------------------------------------------------------------------------------------------
def _heuristic_summary(c):
    them = [t for w, t in c["transcript"] if w != "FRIDAY"]
    who = c["contact"] or c["number"] or "Bilinmeyen numara"
    gist = " / ".join(them)[:300] or "konuşma olmadı"
    return f"{who}: {gist}"


def summarize(c):
    if LLM is not None and any(w != "FRIDAY" for w, _ in c["transcript"]):
        convo = "\n".join(f"{w}: {t}" for w, t in c["transcript"])[:6000]
        try:
            s = LLM([{"role": "system", "content": (
                "Bir telefon görüşmesinin dökümünü sahibine 1-3 kısa Türkçe cümleyle özetle: kim aradı/kiminle "
                "konuşuldu, ne istedi/amaç, randevu alındıysa yer/tarih/saat, karşı tarafın notları (ör. '10 dk önce "
                "gelin'), yapılacaklar. Uydurma; dökümde olmayanı yazma.")},
                {"role": "user", "content": convo}])
            s = re.sub(r"<think>.*?</think>", "", str(s or ""), flags=re.S).strip()
            if s:
                return s[:600]
        except Exception:
            pass
    return _heuristic_summary(c)


def _db():
    db = sqlite3.connect(db_path())
    db.execute("PRAGMA busy_timeout=5000")
    db.execute("CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY, ts TEXT, direction TEXT, number TEXT, "
               "contact TEXT, purpose TEXT, transcript TEXT, summary TEXT, reason TEXT)")
    if "channel" not in [r[1] for r in db.execute("PRAGMA table_info(calls)")]:
        db.execute("ALTER TABLE calls ADD COLUMN channel TEXT")  # 1.6: whatsapp | hücresel | sms
    return db


def _store(direction, number, contact, purpose, transcript, summary, reason, channel=""):
    with contextlib.closing(_db()) as db:
        db.execute("INSERT INTO calls (ts, direction, number, contact, purpose, transcript, summary, reason, channel) "
                   "VALUES (?,?,?,?,?,?,?,?,?)",
                   (datetime.now().isoformat(timespec="minutes"), direction, number, contact, purpose, transcript,
                    summary, reason, channel))
        db.commit()


def finish(cid, reason="", note=""):
    with _LOCK:
        c = CALLS.pop(cid, None)
    if c is None:
        return {"ok": False, "error": "Bilinmeyen arama."}
    reason = str(c.get("reason") or reason or "bitti")[:60]
    if note:
        c["transcript"].append(("Sistem", str(note)[:300]))
    summary = summarize(c)
    who0 = c["contact"] or c["number"] or "Bilinmeyen numara"
    if c.get("booked"):
        slot = c["booked"]
        line = f"Randevu alındı: {who0}, {slot:%d.%m.%Y %H:%M}."
        if CALENDAR_ADD:
            try:
                line += " " + str(CALENDAR_ADD(f"{slot:%Y-%m-%d %H:%M}", f"{who0} randevusu", str(APPT_MINUTES)))
            except Exception as e:
                line += f" Takvime eklenemedi ({type(e).__name__})."
        else:
            line += " (Takvim bağlı değil, etkinlik eklenmedi.)"
        if not c.get("calendar"):
            line += " Not: takvimin doluluğu kontrol edilemedi."
        summary = f"{line} {summary}"
    elif c.get("declined_slot"):
        summary = (f"Önerilen saat ({c['declined_slot']:%d.%m.%Y %H:%M}) kabul edilmedi"
                   f" ({c.get('decline_reason') or 'söz verilmedi'}); teyit edip geri aramak gerekiyor. {summary}")
    if reason == "mikrofon":
        summary = f"{summary} (Not: {NO_MIC}.)"
    transcript = "\n".join(f"{w}: {t}" for w, t in c["transcript"])
    _store(c["direction"], c["number"], c["contact"], c["purpose"], transcript, summary, reason, c.get("channel", ""))
    who = c["contact"] or c["number"] or "Bilinmeyen numara"
    title = {"in": "Gelen arama: ", "sms": "SMS yazışması: "}.get(c["direction"], "Arama bitti: ") + who
    if c.get("channel") == "whatsapp":
        title = "WhatsApp " + title[0].lower() + title[1:]
    if NOTIFY:
        try:
            NOTIFY(title, summary)
        except Exception:
            pass
    return {"ok": True, "summary": summary, "title": title}


# --- Reddedilen hücresel arama + SMS yazışması ----------------------------------------------------------------------
SMS_STATUS = {"sent": "arayana SMS gönderildi", "throttled": "30 dakika içinde zaten SMS gittiği için yeni SMS atılmadı",
              "not_mobile": "cep numarası olmadığı için SMS atılmadı", "no_perm": "SMS izni olmadığı için SMS atılmadı",
              "failed": "SMS gönderilemedi", "hidden": "numara gizli olduğu için SMS atılmadı"}


def _notify(title, text):
    if NOTIFY:
        try:
            NOTIFY(title, text)
        except Exception:
            pass


def sweep_sms(now=None):
    """Süresi (1 saat) dolan SMS yazışmalarını kapat: özet + kayıt + bildirim."""
    now = time.time() if now is None else now
    for key, cid in list(SMS_SESSIONS.items()):
        c = CALLS.get(cid)
        if c is None:
            SMS_SESSIONS.pop(key, None)
        elif now - c["t0"] > SMS_WINDOW_SEC:
            SMS_SESSIONS.pop(key, None)
            finish(cid, "süre")


def rejected(number="", contact="", sms="sent", missed=False):
    """Telefon meşgulken hücresel aramayı reddetti (missed: sahip açmadı, arama kendiliğinden bitti). Kayıt + bildirim;
    SMS gittiyse yazışma penceresi açılır."""
    sweep_sms()
    status = SMS_STATUS.get(str(sms), str(sms or "")[:80] or "SMS durumu bilinmiyor")
    who = str(contact or "").strip()[:80] or str(number or "").strip()[:40] or "Gizli numara"
    summary = f"Aradı, açılmadı; {status}." if missed else f"Meşgulken aradı; arama reddedildi, {status}."
    _store("missed" if missed else "rejected", str(number or "")[:40], str(contact or "")[:80], "", "", summary,
           str(sms or "")[:60], "hücresel")
    _notify(("Cevapsız arama: " if missed else "Reddedilen arama: ") + who, summary)
    if sms == "sent" and is_mobile(number):
        key = national(number)
        old = SMS_SESSIONS.pop(key, None)
        if old and old in CALLS:
            finish(old, "yeni arama")
        SMS_SESSIONS[key] = start("sms", number, contact)["id"]
    return {"ok": True, "summary": summary}


def sms_in(number="", text="", contact=""):
    """Arayandan SMS geldi (yalnız açık pencerede uygulama yollar). Cevap "say" SMS olarak gönderilir."""
    sweep_sms()
    key = national(number)
    if not is_mobile(number):
        return {"ok": True, "say": "", "end": True}
    cid = SMS_SESSIONS.get(key)
    if cid is None or cid not in CALLS:  # PC yeniden başladıysa: pencereyi uygulama tutar, yazışma yeniden açılır
        cid = SMS_SESSIONS[key] = start("sms", number, contact)["id"]
    c = CALLS[cid]
    if c["replies"] >= SMS_MAX_MSGS:
        return {"ok": True, "say": "", "end": True}
    r = heard(cid, text)
    if not r.get("say"):
        return r
    c["replies"] += 1
    if c["replies"] >= SMS_MAX_MSGS and not r.get("end"):
        c["transcript"].pop()
        r = _say(c, f"Notunuzu aldım, {owner_title()} size en kısa sürede dönecek. İyi günler.", True)
    if r.get("end"):
        SMS_SESSIONS.pop(key, None)
        finish(cid, c.get("reason") or "bitti")
    r["replies_left"] = max(0, SMS_MAX_MSGS - c["replies"])
    return r


def handle(req):
    """POST /api/phone/call gövdesi."""
    if not isinstance(req, dict):
        return {"ok": False, "error": "Geçersiz istek."}
    ev = str(req.get("event") or "")
    cid = str(req.get("id") or "")
    if ev in ("rejected", "missed"):
        return rejected(req.get("number", ""), req.get("contact", ""), req.get("sms", ""), ev == "missed")
    if ev == "sms":
        return sms_in(req.get("number", ""), req.get("text", ""), req.get("contact", ""))
    if ev == "start":
        return start(req.get("direction", "out"), req.get("number", ""), req.get("contact", ""),
                     req.get("purpose", ""), req.get("id") or None)
    if ev == "heard":
        return heard(cid, req.get("text", ""))
    if ev == "audio":
        return audio(cid, req.get("pcm_b64", ""), req.get("rate", 16000))
    if ev == "end":
        return finish(cid, req.get("reason", "") or "bitti")
    if ev == "error":
        c = CALLS.get(cid)
        if c is not None:
            c["reason"] = str(req.get("reason") or "hata")[:60]
        return finish(cid, note=req.get("error", ""))
    return {"ok": False, "error": "Bilinmeyen olay."}


# --- Araç: kim aradı ------------------------------------------------------------------------------------------------
def recent_calls(limit: int = 5) -> str:
    try:
        n = max(1, min(int(limit or 5), 20))
    except (TypeError, ValueError):
        n = 5
    sweep_sms()
    with contextlib.closing(_db()) as db:
        rows = db.execute("SELECT ts, direction, number, contact, summary, channel FROM calls ORDER BY id DESC LIMIT ?",
                          (n,)).fetchall()
    if not rows:
        return "Kayıtlı arama yok."
    labels = {"in": "Gelen", "out": "Giden", "sms": "SMS yazışması", "rejected": "Reddedilen arama (hücresel)",
              "missed": "Cevapsız arama (hücresel, arayana SMS)"}
    out = []
    for ts, d, num, contact, summary, channel in rows:
        who = contact or num or "bilinmeyen numara"
        label = labels.get(d, "Giden") + (" (WhatsApp)" if channel == "whatsapp" else "")
        out.append(f"[{(ts or '').replace('T', ' ')}] {label} — {who}: {summary}")
    return "\n".join(out)


TOOLS = {"recent_calls": recent_calls}
TOOL_SPECS = [{"type": "function", "function": {
    "name": "recent_calls",
    "description": ("Son aramaların özeti: FRIDAY'in WhatsApp'tan yaptığı/cevapladığı görüşmeler, meşgulken reddedilen "
                    "hücresel aramalar ve arayanlarla SMS yazışmaları ('kim aradı', 'kim yazdı', 'arayan oldu mu', "
                    "'annemle ne konuştun'). Yeni arama yapmak için phone_do(action='call')."),
    "parameters": {"type": "object", "properties": {"limit": {"type": "integer", "description": "kaç arama (1-20)"}}}}}]
