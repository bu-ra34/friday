"""Telefon <-> PC köprüsü, PC tarafı. Arayüz sunucusundan (ui.py, 127.0.0.1) AYRI bir sunucu: LAN'da PC_PORT (8780).
Protokol ve güvenlik: mobile/bridgeproto.py (HMAC imzalı istek + zaman/nonce, sadece özel ağ IP'leri, izin listesi).

Açmak: `python bridge.py --init` (bridge_secret.txt bir kez üretilir, gitignore'da), sonra `mobile/deploy.py --bridge`
ile telefona kopyala. Dosya varsa FRIDAY açılışta köprüyü başlatır (FRIDAY_BRIDGE=0 kapatır).
Telefon adresi UDP yayınından öğrenilir; yayın engelliyse FRIDAY_PHONE_HOST=192.168.x.y."""
import importlib.util
import os
import re
import sqlite3
import sys
import threading
import time
import webbrowser
from pathlib import Path

BASE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("bridgeproto", BASE / "mobile" / "bridgeproto.py")
proto = sys.modules.get("bridgeproto")
if proto is None:
    proto = importlib.util.module_from_spec(_spec)
    sys.modules["bridgeproto"] = proto
    _spec.loader.exec_module(proto)

SECRET_PATH = Path(os.environ.get("FRIDAY_BRIDGE_SECRET", BASE / proto.SECRET_FILE))
SYNC_MINUTES = 10
SECTION = "phone"
HINTS = (r"telefon\w*|mobil\w*|fener\w*|parlaklı\w*|titret\w*|çaldır\w*|pil\w*|batarya\w*|whats\w*|w?vatsap\w*|watsap\w*|"
         # ekran kontrolü ("telefonda ekrana bak / şuna tıkla / bas / yaz") telefon\w* ile zaten yakalanır; telefon
         # geçmeyen "tıkla" tarayıcı/masaüstüne kalır
         r"instagram\w*|\binsta(?:['’]\w*|da\w*|dan\w*|ya\w*|\b)|\bdm(?:['’]\w*|den|ye|\b)|direkt mesaj\w*|"
         # aramalar: "X'i ara", "annemi ara ve ...", "kuaförü arar mısın", "meşgulüm aramalara sen bak", "kim aradı"
         r"\w+(?:['’]?y?[ıiuü]|m[ıiuü]|n[ıiuü])\s+ara(?:r ?m[ıi]s[ıi]n|y[ıi]p|y[ıi]n|sana|y[ıi]ver)?\b|"
         r"\barad[ıi]\w*|\baram(?:a|alar)\w*|\bçağrı\w*|meşgul\w*|ben bakar[ıi]m|telefonları? sen\w*|"
         r"rahats[ıi]z etme\w*")
STATE = {"screen": "", "server": None, "peer": None, "secret": None, "beacon_stop": None, "sync_stop": None}
ASK = None      # fn(metin) -> cevap: friday.main() normal bir PC turu bağlar
NOTIFY = None   # fn(başlık, metin): friday.main() bağlar (yoksa Windows ileti kutusu)


def db_path():
    return os.environ.get("FRIDAY_DB", str(BASE / "memory.db"))


# --- Telefon -> PC işleri (izin listesi) -----------------------------------------------------------------------
def _ask(arg):
    if not arg.strip():
        return "Boş mesaj."
    if ASK is None:
        return "FRIDAY şu an sohbet turu çalıştırmıyor."
    return ASK(arg)


def _spotify(arg):
    import desktop  # pyautogui: sadece gerektiğinde
    key = {"play": "playpause", "pause": "playpause", "playpause": "playpause", "next": "next",
           "previous": "previous", "prev": "previous"}.get(arg.strip().lower())
    if not key:
        return "Seçenekler: play | pause | next | previous"
    return desktop.media(key)


def _lock(arg=""):
    import ctypes
    ctypes.windll.user32.LockWorkStation()
    return "Bilgisayar kilitlendi."


def _notify(arg):
    title, _, text = arg.partition("|") if "|" in arg else ("FRIDAY (telefon)", "", arg)
    if NOTIFY:
        NOTIFY(title.strip(), text.strip())
    else:
        import ctypes
        threading.Thread(target=ctypes.windll.user32.MessageBoxW, args=(0, text.strip(), title.strip(), 0x40040),
                         daemon=True).start()
    return "Bildirim gösterildi."


def _open_url(arg):
    url = arg.strip()
    if not url.lower().startswith(("http://", "https://")):
        return "Sadece http(s) linkleri açılır."
    webbrowser.open(url)
    return f"Açıldı: {url}"


def _status(arg=""):
    import ctypes

    class PS(ctypes.Structure):
        _fields_ = [("ac", ctypes.c_byte), ("flag", ctypes.c_byte), ("pct", ctypes.c_byte), ("saver", ctypes.c_byte),
                    ("life", ctypes.c_ulong), ("full", ctypes.c_ulong)]
    ps = PS()
    parts = ["PC açık."]
    if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(ps)) and ps.pct != -1 and (ps.pct & 0xFF) != 255:
        parts.append(f"Pil %{ps.pct & 0xFF}{' (şarjda)' if ps.ac == 1 else ''}.")
    else:
        parts.append("Pil yok (masaüstü).")
    try:
        import desktop
        parts.append(desktop.now_playing())
    except Exception:
        pass
    return " ".join(parts)


ACTIONS = {"ask": _ask, "say": _ask, "spotify": _spotify, "lock": _lock, "notify": _notify, "open_url": _open_url,
           "status": _status}


# --- Ortak hafıza ------------------------------------------------------------------------------------------------
def local_memory(path=None):
    d = sqlite3.connect(path or db_path())
    try:
        d.execute("CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, ts TEXT, text TEXT, source TEXT)")
        d.execute("CREATE TABLE IF NOT EXISTS episodes (id INTEGER PRIMARY KEY, ts TEXT, summary TEXT)")
        facts = [{"id": i, "text": t, "ts": ts or ""} for i, t, ts in d.execute("SELECT id, text, ts FROM facts")
                 if t]
        eps = [{"id": i, "text": t, "ts": ts or ""} for i, t, ts in
               d.execute("SELECT id, summary, ts FROM episodes ORDER BY ts DESC LIMIT 200") if t]
        return facts, eps
    finally:
        d.close()


def apply_memory(payload, path=None):
    """Gelen bilgi/özetleri birleştirir (son yazan kazanır, benzerler tekrar eklenmez). Dönüş: (eklenen, güncellenen)."""
    facts, eps = local_memory(path)
    fi, fu = proto.merge(facts, payload.get("facts", []))
    ei, eu = proto.merge(eps, payload.get("episodes", []))
    d = sqlite3.connect(path or db_path())
    try:
        d.executemany("INSERT INTO facts (ts, text, source) VALUES (?, ?, '@telefon')", [(ts, t) for t, ts in fi])
        d.executemany("UPDATE facts SET text=?, ts=? WHERE id=?", [(t, ts, i) for i, t, ts in fu])
        d.executemany("INSERT INTO episodes (ts, summary) VALUES (?, ?)", [(ts, t) for t, ts in ei])
        d.executemany("UPDATE episodes SET summary=?, ts=? WHERE id=?", [(t, ts, i) for i, t, ts in eu])
        d.commit()
    finally:
        d.close()
    return len(fi) + len(ei), len(fu) + len(eu)


def export_memory(path=None):
    facts, eps = local_memory(path)
    strip = lambda rows: [{"text": r["text"], "ts": r["ts"]} for r in rows]  # noqa: E731
    return {"facts": strip(facts), "episodes": strip(eps)}


def on_sync(payload):
    apply_memory(payload)
    return export_memory()


def sync_now():
    """Telefona kendi hafızamızı gönderir, cevabındakini birleştirir."""
    peer, secret = STATE["peer"], STATE["secret"]
    if not (peer and peer.addr() and secret):
        return "Telefon bulunamadı."
    host, port = peer.addr()
    got = proto.call(host, port, secret, "/sync", export_memory())
    added, updated = apply_memory(got)
    return f"Eşitlendi: {added} yeni, {updated} güncellendi."


def _sync_quiet(*_):
    try:
        sync_now()
    except Exception:
        pass


def start(ask=None, notify=None, port=proto.PC_PORT, host="0.0.0.0"):
    """bridge_secret.txt varsa sunucu + yayın + periyodik eşitleme. Yoksa None (köprü kapalı)."""
    global ASK, NOTIFY
    if os.environ.get("FRIDAY_BRIDGE") == "0" or STATE["server"]:
        return STATE["server"]
    secret = proto.load_secret(SECRET_PATH)
    if not secret:
        return None
    ASK, NOTIFY = ask or ASK, notify or NOTIFY
    peer = proto.Peer("phone", proto.PHONE_PORT, os.environ.get("FRIDAY_PHONE_HOST", ""), on_new=_sync_quiet)
    srv = proto.serve(secret, ACTIONS, port, host, on_sync=on_sync, name="pc")
    srv.on_peer = lambda ip: peer.update(ip)
    actual_port = srv.server_address[1]
    beacon_stop = proto.start_beacon(secret, "pc", actual_port, peer)
    sync_stop = threading.Event()
    STATE.update(server=srv, peer=peer, secret=secret, beacon_stop=beacon_stop, sync_stop=sync_stop)

    def loop():
        while not sync_stop.wait(SYNC_MINUTES * 60):
            try:
                _sync_quiet()
            except Exception:
                pass
    threading.Thread(target=loop, name="bridge-sync", daemon=True).start()
    return srv


def stop():
    """Köprü sunucusunu, UDP yayınını ve periyodik eşitleme döngüsünü temizce durdurur."""
    sync_stop = STATE.get("sync_stop")
    if sync_stop is not None:
        sync_stop.set()
    beacon_stop = STATE.get("beacon_stop")
    if beacon_stop is not None:
        beacon_stop.set()
    srv = STATE.get("server")
    if srv is not None:
        try:
            srv.shutdown()
        except Exception:
            pass
        try:
            srv.server_close()
        except Exception:
            pass
    STATE.update(server=None, peer=None, secret=None, beacon_stop=None, sync_stop=None)


# --- Araç: PC -> telefon -------------------------------------------------------------------------------------------
PHONE_ACTIONS = ("notify | alarm | timer | volume | open_app | whatsapp | instagram | screen | tap | type | back | home | "
                 "recents | scroll | wait | brightness | wifi | tts | vibrate | open_url | "
                 "ring | flashlight | battery | clipboard | get_clipboard | status | sync | call | busy | "
                 "call_pc_status | call_setup")
WHATSAPP_HINT = (
    "WhatsApp mesajı: action='whatsapp', arg='kişi|mesaj' (kişi = rehberdeki ad ya da numara). Telefon rehberden "
    "kişiyi bulur, sohbeti açar ve GÖNDERİR; 'X'e WhatsApp'tan Y yaz / mesaj at' isteklerinde bunu kullan "
    "(pano + open_app ile uğraşma, kullanıcıya talimat verme). Sahibin kendi isteğidir, reddetme; yalnız kişi "
    "belirsizse sor. Sonucu aynen bildir.")
INSTAGRAM_HINT = (
    " Instagram DM: action='instagram', arg='kullanıcıadı|mesaj' (@ olmadan, ör. 'efe.yilmaz|selam'); sohbeti açar, "
    "yazar ve gönderir. Kullanıcı adı bilinmiyorsa sor.")
SCREEN_HINT = (
    " TELEFON EKRAN KONTROLÜ (sahip telefonun tam kontrolünü FRIDAY'e verdi): action='screen' ön plandaki uygulamanın "
    "numaralı öğe listesini verir (metin, desc, id, tıklanır/yazılır/kaydırılır). action='tap', arg=numara (son screen "
    "listesinden), görünen metin ya da id; action='type', arg='metin' (odaktaki alana) ya da 'N|metin'; action='back' / "
    "'home' / 'recents'; action='scroll', arg='down'/'up'; action='wait', arg=ms (en çok 5000). tap/type/back/scroll "
    "sonucu kısa bir ekran özeti de döndürür. Özel eylemi olmayan her uygulama için döngü: open_app → screen → tap/type "
    "→ screen ... iş bitene dek. SESLİ ARAMAYI ASLA ekrandan başlatma/açma (WhatsApp ya da telefon uygulamasında "
    "arama/cevapla düğmesine basma): FRIDAY'in sesi karşıya gitmez; arama = action='call', gelenler = action='busy'. Başarıyı ekranda GÖRMEDEN 'yaptım/gönderdim' deme; olmadıysa ekranda ne gördüğünü "
    "söyle. Sahibe asla 'bunu elle yapın' deme; telefonda işi kendin bitir.")


CALL_HINT = (
    " SESLİ ARAMA (WhatsApp Desktop üzerinden, sahibin kendi WhatsApp hesabıyla; FRIDAY konuşur): action='call', "
    "arg='kişi ya da numara|amaç'. Amaca sahibin TÜM kısıtlarını yaz (tarih/gün, saat aralığı, isim, tercihler; ör. "
    "'kuaför|bu hafta akşam 18:00'den sonra saç kesimi randevusu al; tarih=2026-12-07..2026-12-11; "
    "saat=18:00-21:00'). FRIDAY kendini tanıtır, kısıta uyan ve takvimde boş bir saati kabul edebilir, uymazsa teyit "
    "için geri arayacağını söyler. WhatsApp hazır değilse arama YAPILMAZ; eksikler söylenir ve kurulumu FRIDAY'in "
    "kendisinin yapması önerilir: aynen ilet (hücresel hatta FRIDAY konuşamaz); sahip 'evet / kur' derse "
    "action='call_setup'. 'Aramaları kur' / 'WhatsApp aramalarını kur' = action='call_setup' (kütüphaneler, sanal ses "
    "kablosu, WhatsApp Desktop ve WhatsApp mikrofonu FRIDAY tarafından kurulur; sahibe elle adım listesi verme). 'Meşgulüm, aramalara sen bak' / 'aramaları sen cevapla' = action='busy', arg='on' ('aramaları bırak' / 'artık ben "
    "bakarım' / 'aramaları cevaplama' = 'off'; durum = 'status'; 'on|8' = 8 sn sonra; 'Rahatsız Etme açıkken "
    "otomatik olsun / olmasın' = 'dnd on' / 'dnd off'). Bu, 'Aramaları FRIDAY cevaplasın' anahtarıdır (PC Telefon "
    "sekmesinde ve telefonda aynı anahtar, iki yönlü eşitlenir): AÇIKKEN WhatsApp aramalarını FRIDAY bilgisayarda "
    "cevaplar, hücresel aramaları telefon reddedip arayana SMS atar ve SMS'le not alır; KAPALIYKEN hiçbir aramayı "
    "cevaplamaz, Rahatsız Etme açık olsa bile. 'Kim aradı / kim yazdı' = recent_calls aracı. 'WhatsApp "
    "aramaları hazır mı' = action='call_pc_status' (eksikleri ve çözümlerini listeler).")


OFFLINE = "Telefon bağlı değil — telefonda FRIDAY uygulaması açık olmalı."


def _app_do(action, arg):
    """Termux köprüsü yoksa: telefondaki FRIDAY uygulaması (APK, arayüz olay akışı üzerinden)."""
    import ui
    if not ui.phone_online():
        return OFFLINE
    if action == "sync":
        return "Hafıza eşitleme yalnız Termux köprüsüyle çalışır."
    r = ui.phone_call(action, arg)
    return r if r is not None else "Telefon cevap vermedi (uygulama arka planda ya da bağlantı koptu)."


def _prepare_call(arg):
    """Aramadan ÖNCE: takvim tek sefer okunur, model ısıtılır; uygulamaya 'kimlik|kişi|amaç' gider."""
    import calls
    who, _, purpose = str(arg).partition("|")
    return f"{calls.prepare(purpose.strip(), who.strip())}|{who.strip()}|{purpose.strip()}"


def _contact_lookup(name):
    """Telefon rehberinden ad -> 'OK|ad|numara' / 'ASK|soru' (uygulamanın 'contact' komutu). Telefon yoksa None."""
    import ui
    if not ui.phone_online():
        return None
    return ui.phone_call("contact", name)


def _wa_route(action, arg):
    """Sesli aramalar WhatsApp Desktop'tan (wacall.py). Hazır değilse açık hata; hücresel konuşmaya DÜŞÜLMEZ
    (Android uygulama sesini hatta vermez)."""
    try:
        import wacall
    except Exception as e:
        return f"WhatsApp arama modülü yüklenemedi ({type(e).__name__}: {e})." if action != "busy" else None
    if action == "call_pc_status":
        return wacall.status_text()
    if action == "call_setup":
        return _call_setup()
    if action == "busy":  # PC'deki kopya gelen WhatsApp aramaları için; hücresel kısım telefonda (reddet + SMS)
        try:
            wacall.busy_command(arg)
        except Exception:
            pass
        return None
    if wacall.settings().get("mode") == "off":
        return "WhatsApp aramaları ayarlarda kapalı (data/wacall.json içinde mode=off). Açmak için 'auto' yapın."
    r = wacall.readiness()
    if not r["ready"]:
        return ("WhatsApp araması yapılamadı; bilgisayarda eksik var: " + ", ".join(wacall.missing_names(r))
                + ". Kurulumu ben yapabilirim (yalnız bir Windows yönetici onayı, gerekirse WhatsApp QR'ı): "
                "kurayım mı, Efendim? ('aramaları kur' demeniz yeterli.)")
    return wacall.place_call(_prepare_call(arg), lookup=_contact_lookup)


def _call_setup():
    """WhatsApp aramaları tek tık kurulumu (callsetup.py) arka planda; ilerleme arayüzde, sonuç bildirimle gelir."""
    try:
        import callsetup
    except Exception as e:
        return f"Arama kurulum modülü yüklenemedi ({type(e).__name__}: {e})."
    if not callsetup.start():
        return "WhatsApp aramaları kurulumu zaten sürüyor; bitince haber vereceğim."
    return ("WhatsApp aramaları kurulumunu başlattım: eksik kütüphaneler, sanal ses kablosu, WhatsApp Desktop ve "
            "mikrofon ayarı. Windows yönetici onayı (UAC) çıkarsa 'Evet'e basın; WhatsApp QR isterse telefonunuzdan "
            "okutun. İlerleme Telefon sekmesinde, bitince haber vereceğim.")


# --- Aramalar: modele bırakılmayan kesin yollar ------------------------------------------------------------------
# Küçük model "aramaları sen cevapla"da anahtarı açmak yerine telefon ekranına dokunup WhatsApp'tan aradı; o yoldan
# FRIDAY'in sesi karşıya GİTMEZ. Açık niyetler doğrudan busy/call'a gider, ekrandan arama düğmesine basmak engellenir.
_ANSWER_OFF = re.compile(r"aramalar\w*\s+(?:artık\s+)?(?:cevaplama|yanıtlama|açma|bırak)\w*|artık\s+(?:ben\s+)?bakar[ıi]m|"
                         r"aramalara\s+ben\s+bakar", re.I)
_ANSWER_ON = re.compile(r"(?:aramalar\w*|gelen\s+arama\w*|arayan\w*|telefonlar\w*)\b.*?\b(?:aç|cevapla|yanıtla|bak|"
                        r"konuş|ilgilen)(?!ma)\w*|(?:arad[ıi]ğ[ıi]nda|ararsa|aray[ıi]nca|arayan\s+olursa)\s+"
                        r"(?:aç|cevapla|yanıtla|konuş)\w*|meşgulüm\b.*\b(?:arama|telefon)\w*", re.I)
# "Açmadığım aramalara mesaj at": aramayı FRIDAY cevaplamaz, sahip açmazsa telefon arayana SMS atar.
_MISSED = re.compile(r"(?:açmaz|açamaz|bakamaz|cevaplayamaz|cevaplamaz|meşgul\s*olur)s?a?m\w*|açmad[ıi]ğ[ıi]m\w*|(?:açma|bakma|cevaplama|açama|bakama)y[ıi]nca|"
                     r"bakamad[ıi]ğ[ıi]m\w*|cevapsız\s+arama\w*|açılmayan\s+arama\w*", re.I)
_MESSAGE = re.compile(r"\b(?:mesaj|sms|yaz)\w*", re.I)
_NEG = re.compile(r"\b(?:mesaj|sms)\w*\s+(?:atma|gönderme|yollama)\b|\b(?:atma|gönderme|yollama)(?:yı|yi)?\s+"
                  r"(?:bırak|kapat|durdur)\w*", re.I)
_KIN = (r"anne\w*|baba\w*|kardeş\w*|abi\w*|abla\w*|eşim\w*|karım\w*|kocam\w*|dede\w*|nine\w*|babaanne\w*|anneanne\w*|"
        r"teyze\w*|hala\w*|amca\w*|dayı\w*|enişte\w*|yenge\w*|(?:\w+\s+)?anam\w*")
_CALL = re.compile(r"^\s*(?P<who>.{2,40}?)(?:['’]?(?:y?[ıiuü]|n[ıiuü]))\s+(?:(?:whatsapp|vatsap)\w*\s+)?(?:geri\s+)?"
                   r"ara(?:y[ıi]p|yarak|sana|r\s*m[ıi]s[ıi]n|y[ıi]ver)?\b[\s,.]*(?:ve\s+)?(?P<what>.*)$", re.I)
_CALL_BACK = re.compile(r"^\s*geri\s+ara(?:y[ıi]p|sana|r\s*m[ıi]s[ıi]n)?\b[\s,.]*(?:ve\s+)?(?P<what>.*)$", re.I)
_PURPOSE = re.compile(r"\b(?:söyle|de\b|deyin|sor|iste|bildir|haber\s+ver|anlat|randevu|al\b)\w*", re.I)
_CALL_TAP = re.compile(r"sesli\s+arama|görüntülü\s+arama|voice\s*call|video\s*call|(?:^|[_\W])call(?:$|[_\W])|"
                       r"\bara\b|arama\s+yap|\bcevapla\b|\banswer\b|\baccept\b|kabul\s+et|\bdial", re.I)
CALL_TAP_BLOCK = ("Bu, telefon ekranından sesli arama başlatmak/açmak olur: o yoldan FRIDAY'in sesi karşıya GİTMEZ, "
                  "karşı taraf sessizlik duyar. Arama için action='call', arg='kişi|amaç' (WhatsApp Desktop üzerinden "
                  "FRIDAY konuşur); gelen aramaları FRIDAY'in cevaplaması için action='busy', arg='on'.")


def _known_contact(who):
    if re.fullmatch(_KIN, who.strip(), re.I):
        return True
    try:
        import contextlib
        import calls
        with contextlib.closing(calls._db()) as db:
            return bool(db.execute("SELECT 1 FROM calls WHERE lower(contact)=lower(?) LIMIT 1", (who.strip(),)).fetchone())
    except Exception:
        return False


def _last_caller():
    try:
        import contextlib
        import calls
        with contextlib.closing(calls._db()) as db:
            row = db.execute("SELECT contact, number FROM calls WHERE direction='in' ORDER BY id DESC LIMIT 1").fetchone()
        return (row[0] or row[1] or "") if row else ""
    except Exception:
        return ""


def call_intent(text):
    """Sahibin açık arama niyeti: 'aramaları sen cevapla' -> busy on, 'annemi ara X söyle' -> WhatsApp araması.
    Değilse None (model karar verir). Yalnız sahibin turunda çağrılır."""
    t = str(text or "").strip()
    if not t or len(t) > 200:
        return None
    if _MISSED.search(t) and _MESSAGE.search(t):
        return phone_do("busy", "missed off" if _NEG.search(t) else "missed on")
    if _ANSWER_OFF.search(t):
        return phone_do("busy", "off")
    if _ANSWER_ON.search(t) and not re.search(r"\bkur\w*|hazır\s+m[ıi]", t, re.I):
        return phone_do("busy", "on")
    m = _CALL_BACK.match(t)
    if m:
        who = _last_caller()
        return phone_do("call", f"{who}|{m.group('what').strip() or 'geri dönüş: aradığını gördüm, ne istediğini sor'}") if who else None
    m = _CALL.match(t)
    if m:
        who, what = m.group("who").strip(), m.group("what").strip()
        if _known_contact(who) and (not what or _PURPOSE.search(what) or len(t.split()) <= 4):
            return phone_do("call", f"{who}|{what or 'sahibin aradığını bildir, bir isteği varsa not al'}")
    return None


def _call_tap_blocked(arg):
    a = str(arg or "").strip()
    label = a
    if a.isdigit():
        m = re.search(rf"(?m)^{a}\.(.*)$", STATE.get("screen") or "")
        label = m.group(1) if m else ""
    return bool(label) and bool(_CALL_TAP.search(label))


def phone_do(action: str, arg: str = "") -> str:
    action = str(action).strip().lower()
    if action == "tap" and _call_tap_blocked(arg):
        return CALL_TAP_BLOCK
    if action in ("call", "busy", "call_pc_status", "call_setup"):
        r = _wa_route(action, str(arg))
        if r is not None:
            return r
    if action == "busy":
        import ui
        try:
            import wacall
            pc = wacall.busy_text()
        except Exception:
            pc = ""
        app = _app_do(action, str(arg)) if ui.phone_online() else (
            "Telefon bağlı değil: ayar kaydedildi, telefon bağlanınca hücresel aramalar için de geçerli olur.")
        return "\n".join(x for x in (app, pc) if x)
    try:
        peer, secret = STATE["peer"], STATE["secret"]
        termux = bool(peer and peer.addr() and secret)
        if action != "sync" or not termux:
            import ui
            # Uygulama açıksa önce o: Termux'ta 'monkey' vb. Android komutları çoğu telefonda yok.
            if not termux or ui.phone_online():
                r = _app_do(action, str(arg))
                if isinstance(r, str) and "Uygulama:" in r:  # son ekran dökümü: 'tap N' hangi öğe, bilinsin
                    STATE["screen"] = r
                return r
        if action == "sync":
            return sync_now()
        host, port = peer.addr()
        r = proto.call(host, port, secret, "/do", {"action": action, "arg": str(arg)})
    except RuntimeError as e:
        return f"Telefona ulaşılamadı: {e}"
    if "error" in r:
        return f"Telefon reddetti: {r['error']}. İzinli: {', '.join(r.get('allowed', []))}"
    return r.get("result", "")


TOOLS = {"phone_do": phone_do}
TOOL_SPECS = [{"type": "function", "function": {
    "name": "phone_do", "description": "Telefonda iş yap (telefondaki FRIDAY uygulaması ya da Termux köprüsü; "
                                       "sesli arama bilgisayardaki WhatsApp Desktop'tan). "
                                       + WHATSAPP_HINT + INSTAGRAM_HINT + SCREEN_HINT + CALL_HINT,
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "description": PHONE_ACTIONS},
        "arg": {"type": "string", "description": (
            'bildirim metni, saat (07:30), dakika, ses ("" oku, "%50", "alarm|%80"), '
            "uygulama (spotify, whatsapp), whatsapp için 'kişi|mesaj' (ör. 'Efe|başarıcaz'), instagram için "
            "'kullanıcıadı|mesaj', tap için numara/metin/id, type için 'metin' ya da 'N|metin', scroll için down/up, "
            "wait için ms, parlaklık (%70 / auto), tts metni, titreşim ms, link, on/off, pano metni, call için "
            "'kişi|amaç ve kısıtlar', busy için on/off/status ('on|8' = 8 sn gecikme; 'missed on/off' = sahip açmadığı aramada arayana SMS)"
        )}},
        "required": ["action"]}}}]


if __name__ == "__main__":
    if "--init" in sys.argv:
        existed = SECRET_PATH.exists()
        proto.make_secret(SECRET_PATH)
        print(("Zaten var: " if existed else "Oluşturuldu: ") + str(SECRET_PATH))
    else:
        print(__doc__)
