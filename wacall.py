"""WhatsApp Desktop üzerinden sesli arama (sürüm 1.6 ana yol): FRIDAY sahibin KENDİ WhatsApp hesabıyla arar /
meşgulken gelen WhatsApp aramasını cevaplar ve konuşmayı yürütür. Ücretsiz, telefon markasından bağımsız, telefon
PC'den uzaktayken de çalışır (WhatsApp Desktop telefondan bağımsız bağlı cihazdır).

Ses yolu: FRIDAY TTS -> "CABLE Input" (VB-Audio Virtual Cable) -> WhatsApp'ın mikrofonu = "CABLE Output" -> karşı taraf.
Karşı taraf -> WhatsApp -> WhatsApp'ın hoparlörü -> WASAPI loopback (soundcard / pyaudiowpatch) -> STT (calls.TRANSCRIBE).
WhatsApp'ın mikrofonu UYGULAMA BAZINDA seçilir (WhatsApp > Ayarlar > Sesli ve görüntülü aramalar > Mikrofon, ya da
Windows Ses karıştırıcı); sahibin varsayılan mikrofonu değişmez. Konuşma mantığı calls.py'dendir. Ses diske yazılmaz.

Pencere otomasyonu UIA (pywinauto): önce otomasyon kimliği (AutomationId), sonra Türkçe/İngilizce adlar. Adlar
WhatsApp sürümüne/diline göre değişebilir; bulunamazsa açık bir Türkçe hata döner.
UYARI: WhatsApp'ı otomatikleştirmek WhatsApp kullanım koşullarına aykırıdır; hesabın kısıtlanması riski (küçük de olsa)
vardır. Bkz. docs/TELEFON_KURULUMU.md "Aramalar".
"""
import importlib.util
import json
import os
import re
import threading
import time
import urllib.parse
from pathlib import Path

import calls

BASE = Path(__file__).resolve().parent
SETTINGS = BASE / "data" / "wacall.json"  # {"mode", "busy", "dnd_auto", "dnd_hold", "rev", "delay"}
PFN_PREFIX = "5319275A.WhatsAppDesktop_"
PROCESSES = ("whatsapp.root.exe", "whatsapp.exe")
CABLE_PLAY = "CABLE Input"    # FRIDAY buraya çalar
CABLE_REC = "CABLE Output"    # WhatsApp'ın mikrofonu bu olmalı
RATE = 16000
CACHE_SEC = 30
DEFAULT_DELAY = 6

# UIA hedefleri: kimlikler önce, sonra TR/EN adlar (tam eşleşme, büyük/küçük harf duyarsız).
CALL_BTN = {"ids": ("AudioCallButton", "VoiceCallButton", "StartVoiceCallButton"), "types": ("Button",),
            "names": r"^(Sesli arama|Sesli ara|Sesli arama yap|Ara|Voice call|Audio call|Start voice call|Call)$"}
END_BTN = {"ids": ("EndCallButton", "HangUpButton", "EndButton"), "types": ("Button",),
           "names": r"^(Aramayı sonlandır|Aramayı bitir|Sonlandır|Kapat ve çık|End call|Leave call|Hang up|End)$"}
ANSWER_BTN = {"ids": ("AcceptCallButton", "AcceptButton", "AnswerButton"), "types": ("Button",),
              "names": r"^(Kabul et|Yanıtla|Cevapla|Aç|Accept|Answer)$"}
SEARCH_BOX = {"ids": ("SearchQueryTextBox", "SearchBox", "ChatListSearch"), "types": ("Edit",),
              "names": r"^(Ara|Arama|Aratın.*|Sohbet ara.*|Search.*)$"}
LOGIN_SCREEN = {"ids": ("QrCode", "QRCode", "LinkWithPhoneNumber"), "types": ("Text", "Image", "Hyperlink", "Button"),
                "names": r".*(QR|telefonunuzla tarayın|bağlı cihaz|Scan|Linked devices|Log in with phone|Telefon "
                         r"numarasıyla giriş).*"}
LABELS = re.compile(r"^(WhatsApp|Sesli arama|Görüntülü arama|Gelen.*|Voice call|Video call|Incoming.*|Kabul et|"
                    r"Reddet|Yanıtla|Accept|Decline|Answer|Kapat|Close|Simge durumuna küçült|Minimize|Ekranı kapla|"
                    r"Maximize|\d{1,2}:\d{2})$", re.I)
_NUMBER = re.compile(r"\+?\d[\d \-()]{6,}\d")

_cache = {"t": 0.0, "r": None}
_lock = threading.Lock()


class WaError(Exception):
    """Açık Türkçe hata (sahibe aynen söylenir)."""


# --- Ayarlar ---------------------------------------------------------------------------------------------------------
def settings():
    try:
        d = json.loads(SETTINGS.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_settings(**kw):
    d = settings()
    d.update(kw)
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    return d


# --- "Aramaları FRIDAY cevaplasın" ana anahtarı (1.6.1) ------------------------------------------------------------
# Tek anahtar hem gelen WhatsApp aramasını (bilgisayarda cevapla) hem hücresel aramayı (telefonda reddet + SMS) yönetir.
#   busy      : anahtar elle AÇIK ("aramalara sen bak")
#   dnd_auto  : "Rahatsız Etme açıkken otomatik" (varsayılan açık): telefonda Rahatsız Etme açıkken anahtar kendiliğinden
#               açık sayılır
#   dnd_hold  : anahtar KAPATILDI: Rahatsız Etme bu oturumda da devreye girmez (KAPALI = FRIDAY hiçbir şeyi
#               cevaplamaz). Telefon Rahatsız Etme'nin kapandığını bildirince kalkar.
#   rev       : her değişiklikte artar; bekleyen telefon yoklaması hemen döner (iki yönlü eşitleme, ui.phone_poll)
# Telefon (CallAgent.java) aynı kuralı uygular; durum /api/phone/poll üzerinden iki yönlü eşitlenir (phone_sync).
PHONE_DND_TTL = 120.0  # telefonun bildirdiği Rahatsız Etme durumu bu kadar sn geçerli (sonra "bilinmiyor")
REASON_ON, REASON_DND, REASON_OFF = "Açık", "Rahatsız Etme nedeniyle açık", "Kapalı"
_ans_lock = threading.RLock()
_phone_dnd = {"on": None, "t": 0.0}


def phone_dnd():
    """Telefonun son bildirdiği Rahatsız Etme durumu; bilinmiyorsa / eskidiyse None."""
    if _phone_dnd["on"] is None or time.monotonic() - _phone_dnd["t"] > PHONE_DND_TTL:
        return None
    return _phone_dnd["on"]


def answer_state():
    """{"on", "reason", "manual", "dnd_auto", "dnd_hold", "dnd", "rev", "delay"}: anahtarın şu anki durumu."""
    s = settings()
    manual, auto, hold = bool(s.get("busy")), bool(s.get("dnd_auto", True)), bool(s.get("dnd_hold"))
    dnd = phone_dnd()
    by_dnd = not manual and auto and not hold and bool(dnd)
    return {"on": manual or by_dnd, "reason": REASON_ON if manual else REASON_DND if by_dnd else REASON_OFF,
            "manual": manual, "dnd_auto": auto, "dnd_hold": hold, "dnd": dnd, "rev": int(s.get("rev") or 0),
            "delay": answer_delay(), "missed": bool(s.get("missed_sms"))}


def busy_now():
    """Gelen WhatsApp aramasını FRIDAY cevaplasın mı (anahtar açık ya da Rahatsız Etme nedeniyle açık)?"""
    return answer_state()["on"]


def _wake_phone():
    try:
        import ui
        ui.phone_wake()
    except Exception:
        pass


def _save_answer(**kw):
    """Anahtar alanlarını yazar, rev'i artırır ve bekleyen telefon yoklamasını uyandırır (telefon hemen görsün)."""
    with _ans_lock:
        kw["rev"] = int(settings().get("rev") or 0) + 1
        save_settings(**kw)
    _wake_phone()
    return answer_state()


def set_answer(on):
    """Ana anahtar. KAPALI: FRIDAY hiçbir aramayı cevaplamaz, Rahatsız Etme açık olsa bile (dnd_hold)."""
    with _ans_lock:
        return _save_answer(busy=bool(on), dnd_hold=(not on) and bool(settings().get("dnd_auto", True)))


def set_missed(on):
    """1.6.2 "Açmadığım aramalara mesaj at": telefon, sahip açmadan biten hücresel aramada arayana SMS atar."""
    return _save_answer(missed_sms=bool(on))


def set_dnd_auto(on):
    """İkincil seçenek: "Rahatsız Etme açıkken otomatik"."""
    return _save_answer(dnd_auto=bool(on), dnd_hold=False)


def phone_sync(q):
    """Telefonun yoklamasıyla gelen durum (q: sorgu parametreleri, değerler metin; eski APK hiçbirini göndermez).
    dnd: telefonda Rahatsız Etme açık mı. dirty=1: anahtar telefonda değişti -> telefonun değerleri geçer.
    Döner: yanıtın "answer" alanı için onay sırası (seq) ya da None."""
    def flag(k):
        v = q.get(k)
        return None if v is None else str(v).strip() in ("1", "true", "on")
    dnd = flag("dnd")
    with _ans_lock:
        if dnd is not None:
            _phone_dnd.update(on=dnd, t=time.monotonic())
            if not dnd and settings().get("dnd_hold"):
                save_settings(dnd_hold=False)  # Rahatsız Etme bitti: bir sonraki Rahatsız Etme yine otomatik
        if flag("dirty") and flag("ans") is not None:
            kw = {"busy": flag("ans"), "dnd_hold": bool(flag("hold"))}
            if flag("dnda") is not None:
                kw["dnd_auto"] = flag("dnda")
            kw["rev"] = int(settings().get("rev") or 0) + 1
            save_settings(**kw)  # telefonu uyandırmaya gerek yok: cevap zaten bu yoklamayla gider
            return str(q.get("seq") or "")[:20]
    return None


def answer_payload(ack=None):
    """Yoklama cevabındaki "answer" alanı: telefon dirty değilse bunları benimser."""
    a = answer_state()
    out = {"answer": a["manual"], "dnd_auto": a["dnd_auto"], "hold": a["dnd_hold"], "rev": a["rev"],
           "missed": a["missed"]}
    if ack is not None:
        out["ack"] = ack
    return out


def answer_text():
    a = answer_state()
    dnd = {True: "telefonda Rahatsız Etme açık", False: "telefonda Rahatsız Etme kapalı",
           None: "telefonun Rahatsız Etme durumu bilinmiyor"}[a["dnd"]]
    head = f"Aramaları FRIDAY cevaplasın: {a['reason']}"
    auto = "Rahatsız Etme açıkken otomatik: " + ("evet" if a["dnd_auto"] else "hayır")
    if a["dnd_hold"] and a["dnd_auto"]:
        auto += " (anahtar kapatıldı: bu Rahatsız Etme süresince devreye girmez)"
    missed = "Açmadığın aramalara SMS: " + ("AÇIK" if a["missed"] else "kapalı")
    return f"{head}. {auto}; {dnd}. {missed}."


def busy_command(arg):
    """phone_do busy'nin PC aynası: 'on' | 'off' | 'on|8' | 'dnd on' | 'dnd off' | 'status'."""
    a = str(arg or "").strip().lower()
    cmd, _, delay = a.partition("|")
    cmd = cmd.strip()
    if delay.strip().isdigit():
        save_settings(delay=max(0, min(30, int(delay))))
    if cmd.startswith("missed"):
        set_missed(not cmd.endswith(("off", "kapat")))
    elif cmd.startswith("dnd"):
        set_dnd_auto(not cmd.endswith(("off", "kapat")))
    elif cmd in ("on", "aç", "ac", "true", "1"):
        set_answer(True)
    elif cmd in ("off", "kapat", "false", "0"):
        set_answer(False)
    return settings()


def busy_text():
    a = answer_state()
    if not a["on"]:
        return ("WhatsApp aramaları: meşgul modu kapalı (gelen WhatsApp aramalarını sen cevaplarsın). "
                + answer_text())
    return (f"WhatsApp aramaları: meşgul modu AÇIK; gelen WhatsApp aramasını FRIDAY {answer_delay()} sn sonra "
            "bilgisayarda cevaplar" + ("." if readiness()["ready"] else " (ama WhatsApp aramaları hazır değil).")
            + " " + answer_text())


# --- Hazırlık denetimi (yalnız okuma) --------------------------------------------------------------------------------
def _installed():
    """Store sürümü (paket) ya da klasik kurulum."""
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\Local Settings\Software\Microsoft\Windows"
                                                     r"\CurrentVersion\AppModel\Repository\Packages")
        i = 0
        while True:
            if winreg.EnumKey(k, i).startswith(PFN_PREFIX):
                return True
            i += 1
    except OSError:
        pass
    local = os.environ.get("LOCALAPPDATA", "")
    return bool(local) and (Path(local) / "WhatsApp" / "WhatsApp.exe").exists()


def _pids():
    try:
        import psutil
        return {p.pid for p in psutil.process_iter(["name"]) if (p.info.get("name") or "").lower() in PROCESSES}
    except Exception:
        return set()


def _running():
    return bool(_pids())


def _devices():
    try:
        import sounddevice as sd
        return [{"name": d["name"], "in": d["max_input_channels"], "out": d["max_output_channels"]}
                for d in sd.query_devices()]
    except Exception:
        return []


def _has(module):
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def cable_index():
    for i, d in enumerate(_devices()):
        if CABLE_PLAY.lower() in d["name"].lower() and d["out"] > 0:
            return i
    return None


def _cable_ids():
    """CABLE Output (kayıt uç noktası) kimlikleri: HKLM MMDevices (yalnız okuma)."""
    ids = set()
    try:
        import winreg
        root = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture"
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root)
        i = 0
        while True:
            guid = winreg.EnumKey(k, i)
            i += 1
            try:
                pk = winreg.OpenKey(k, guid + r"\Properties")
                name = str(winreg.QueryValueEx(pk, "{a45c254e-df1c-4efd-8020-67d146a850e0},2")[0])
                if CABLE_REC.lower() in name.lower() or "vb-audio" in name.lower():
                    ids.add(guid.lower())
            except OSError:
                continue
    except OSError:
        pass
    return ids


def app_mic_is_cable():
    """WhatsApp'ın uygulama bazlı mikrofonu CABLE Output mu? True / None (bilinmiyor: elle doğrulanmalı).
    Windows'un uygulama bazlı ses kayıtları (HKCU ...\\Audio\\PolicyConfig\\PropertyStore) okunur; biçim belgesiz
    olduğu için yalnız olumlu sonuç güvenilirdir. WhatsApp'ın kendi ayarlarındaki mikrofon seçimi burada görünmez.
    Önce callsetup'ın okuduğu Windows ses ilkesi (IAudioPolicyConfigFactory) denenir."""
    try:
        import callsetup
        if callsetup.app_mic_state() is True:
            return True
    except Exception:
        pass
    ids = _cable_ids()
    if not ids:
        return None
    try:
        import winreg
        root = r"Software\Microsoft\Internet Explorer\LowRegistry\Audio\PolicyConfig\PropertyStore"
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, root)
        i = 0
        while True:
            sub = winreg.EnumKey(k, i)
            i += 1
            texts = []
            try:
                sk = winreg.OpenKey(k, sub)
                texts.append(str(winreg.QueryValueEx(sk, "")[0]))
                j = 0
                while True:
                    try:
                        n, v, _ = winreg.EnumValue(sk, j)
                    except OSError:
                        break
                    texts += [str(n), str(v)]
                    j += 1
            except OSError:
                continue
            blob = " ".join(texts).lower()
            if "whatsapp" in blob and any(g in blob for g in ids):
                return True
    except OSError:
        pass
    return None


def readiness(force=False, uia=None):
    """{"ready": bool, "items": [(ad, durum, Türkçe çözüm)]}; durum True/False/None (None = bilinmiyor, engellemez).
    30 sn önbellekli."""
    with _lock:
        if not force and _cache["r"] is not None and time.time() - _cache["t"] < CACHE_SEC:
            return _cache["r"]
    uia = uia or UIA
    installed = _installed()
    running = installed and _running()
    logged = uia.logged_in() if running else None
    names = [d["name"].lower() for d in _devices()]
    cable = any(CABLE_PLAY.lower() in n for n in names) and any(CABLE_REC.lower() in n for n in names)
    loopback = _has("soundcard") or _has("pyaudiowpatch")
    audio = _has("sounddevice") and _has("numpy")
    items = [
        ("WhatsApp Desktop kurulu", installed,
         "Microsoft Store'dan 'WhatsApp' uygulamasını kurun (Meta'nın resmi masaüstü uygulaması)."),
        ("WhatsApp Desktop'ta oturum açık", logged,
         "WhatsApp Desktop'ı açın ve telefonunuzda WhatsApp > Ayarlar > Bağlı cihazlar > Cihaz bağla ile QR kodu "
         "okutun." if logged is False else
         "WhatsApp Desktop kapalı; FRIDAY arama yaparken kendisi açar. Oturumun açık olduğundan emin olun."),
        ("Sanal ses kablosu (VB-Audio Virtual Cable)", cable,
         "https://vb-audio.com/Cable/ adresinden VBCABLE_Driver_Pack'i indirip VBCABLE_Setup_x64.exe'yi yönetici "
         "olarak kurun, PC'yi yeniden başlatın."),
        ("Hoparlörü dinleme (WASAPI loopback)", loopback, "Komut satırında: python -m pip install soundcard"),
        ("Ses kütüphaneleri (sounddevice, numpy)", audio, "Komut satırında: python -m pip install sounddevice numpy"),
        ("Pencere otomasyonu (pywinauto)", _has("pywinauto"), "Komut satırında: python -m pip install pywinauto"),
    ]
    r = {"ready": all(ok is not False for _, ok, _ in items), "items": items, "app_mic": app_mic_is_cable()}
    with _lock:
        _cache.update(t=time.time(), r=r)
    return r


def missing_names(r=None):
    r = r or readiness()
    return [name for name, ok, _ in r["items"] if ok is False]


def missing_text(r=None):
    r = r or readiness()
    miss = [f"{name} — {fix}" for name, ok, fix in r["items"] if ok is False]
    return "; ".join(miss)


def status_text(force=True):
    r = readiness(force)
    if settings().get("mode") == "off":
        head = "WhatsApp aramaları ayarlarda KAPALI (data/wacall.json mode=off)."
    else:
        head = "WhatsApp aramaları " + ("HAZIR." if r["ready"] else "hazır değil; eksikler aşağıda.")
    lines = [head]
    for name, ok, fix in r["items"]:
        state = {True: "TAMAM", False: "EKSİK", None: "BİLİNMİYOR"}[ok]
        lines.append(f"{state}: {name}" + ("" if ok else f" — {fix}"))
    if r.get("app_mic"):
        lines.append("TAMAM: WhatsApp'ın mikrofonu 'CABLE Output' (Windows uygulama ses ayarında).")
    else:
        lines.append("Elle doğrulanmalı: WhatsApp > Ayarlar > Sesli ve görüntülü aramalar > Mikrofon = 'CABLE Output "
                     "(VB-Audio Virtual Cable)', Hoparlör = her zamanki hoparlörünüz (varsayılan mikrofonunuz "
                     "değişmez).")
    if not r["ready"]:
        lines.append("Hepsini FRIDAY kurabilir: 'aramaları kur' deyin ya da Telefon sekmesinde 'WhatsApp aramalarını "
                     "kur'a basın.")
    lines.append(busy_text())
    return "\n".join(lines)


def use_pc():
    return settings().get("mode", "auto") != "off" and readiness()["ready"]


# --- Pencere otomasyonu (pywinauto, UIA) -----------------------------------------------------------------------------
def _matches(el, spec):
    """Önce otomasyon kimliği, sonra ad (TR/EN)."""
    try:
        info = el.element_info
        aid = (info.automation_id or "").strip()
        if aid and aid.lower() in {i.lower() for i in spec["ids"]}:
            return 2
        name = (info.name or "").strip()
        if name and re.match(spec["names"], name, re.I):
            return 1
    except Exception:
        pass
    return 0


class _Uia:
    """WhatsApp Desktop pencerelerinde (ve WhatsApp'ın Windows bildirimlerinde) öğe bul/bas. Testlerde sahtesi var."""

    def _windows(self, toasts=False):
        from pywinauto import Desktop
        pids = _pids()
        out = []
        for w in Desktop(backend="uia").windows():
            try:
                if w.process_id() in pids:
                    out.append(w)
                elif toasts and re.search(r"bildirim|notification", w.window_text() or "", re.I):
                    # Windows bildirimi (gelen arama tostu): yalnız içinde 'WhatsApp' geçiyorsa
                    if any("whatsapp" in (t.window_text() or "").lower() for t in w.descendants()):
                        out.append(w)
            except Exception:
                continue
        return out

    def find(self, spec, toasts=False):
        best = (None, None, 0)
        for w in self._windows(toasts):
            try:
                for t in spec["types"]:
                    for el in w.descendants(control_type=t):
                        score = _matches(el, spec)
                        if score == 2:
                            return w, el
                        if score and best[2] == 0:
                            best = (w, el, score)
            except Exception:
                continue
        return best[0], best[1]

    def exists(self, spec, toasts=False):
        try:
            return self.find(spec, toasts)[1] is not None
        except Exception:
            return False

    def click(self, spec, toasts=False):
        try:
            _, el = self.find(spec, toasts)
            if el is None:
                return False
            try:
                el.invoke()
            except Exception:
                el.click_input()
            return True
        except Exception:
            return False

    def type_search(self, text):
        """Sohbet listesindeki arama kutusuna yaz ve ilk sonucu aç (Enter)."""
        try:
            _, el = self.find(SEARCH_BOX)
            if el is None:
                return False
            el.click_input()
            el.type_keys("^a{BACKSPACE}", set_foreground=True)
            el.type_keys(text, with_spaces=True, set_foreground=True)
            time.sleep(1.2)
            el.type_keys("{ENTER}", set_foreground=True)
            return True
        except Exception:
            return False

    def logged_in(self):
        """True: sohbet listesi (arama kutusu) görünüyor; False: QR / giriş ekranı; None: anlaşılamadı."""
        try:
            if self.exists(SEARCH_BOX):
                return True
            if self.exists(LOGIN_SCREEN):
                return False
        except Exception:
            pass
        return None

    def caller(self):
        """Gelen arama penceresindeki ad ya da numara (varsa)."""
        try:
            w, _ = self.find(ANSWER_BTN, toasts=True)
            if w is None:
                return ""
            for t in w.descendants(control_type="Text"):
                s = (t.window_text() or "").strip()
                if s and not LABELS.match(s):
                    return s[:80]
        except Exception:
            pass
        return ""


UIA = _Uia()


# --- Arama açma ------------------------------------------------------------------------------------------------------
def digits(who):
    return re.sub(r"\D", "", str(who or ""))


def dialable(who):
    who = str(who).strip()
    return bool(_NUMBER.fullmatch(who) or re.fullmatch(r"\+?\d{7,}", re.sub(r"[ \-()]", "", who)))


def wa_number(who):
    """WhatsApp uluslararası biçim ister: '0532...' / '532...' -> '90532...'; '+44...' -> '44...'."""
    raw = str(who).strip()
    d = digits(raw)
    if raw.startswith("+") or raw.startswith("00"):
        return d[2:] if raw.startswith("00") else d
    n = calls.national(raw)
    if len(n) == 10:
        return "90" + n
    return d


def _open_uri(uri):
    os.startfile(uri)  # noqa: S606 — whatsapp: adresi WhatsApp Desktop'ı açar


OPEN_URI = _open_uri


def _wait(pred, sec, step=0.5):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(step)
    return pred()


def ensure_app(uia=None):
    """WhatsApp Desktop açık ve oturum açık olsun; değilse WaError."""
    uia = uia or UIA
    if not _running():
        OPEN_URI("whatsapp:")
        if not _wait(_running, 15):
            raise WaError("WhatsApp Desktop açılamadı. Başlat menüsünden WhatsApp'ı açıp tekrar deneyin.")
    if not _wait(lambda: uia.logged_in() is not None, 20):
        raise WaError("WhatsApp Desktop penceresi okunamadı (sürüm/dil farklı olabilir). Pencereyi öne getirip "
                      "tekrar deneyin.")
    if uia.logged_in() is False:
        raise WaError("WhatsApp Desktop'ta oturum açık değil: telefonda WhatsApp > Ayarlar > Bağlı cihazlar > Cihaz "
                      "bağla ile QR kodu okutun.")


def dial(target, by_name=False, uia=None):
    """Sohbeti aç (numara: whatsapp://send?phone=, ad: arama kutusu), sesli arama düğmesine bas. Hata: WaError."""
    uia = uia or UIA
    ensure_app(uia)
    if by_name:
        if not uia.type_search(target):
            raise WaError("WhatsApp'ta arama kutusu bulunamadı (WhatsApp sürümü farklı olabilir). Numarayla deneyin.")
    else:
        OPEN_URI("whatsapp://send?phone=" + urllib.parse.quote(wa_number(target)))
    if not _wait(lambda: uia.exists(CALL_BTN), 12):
        raise WaError(f"WhatsApp'ta '{target}' sohbeti açılamadı ya da 'Sesli arama' düğmesi bulunamadı "
                      "(kişi WhatsApp kullanmıyor olabilir).")
    if not uia.click(CALL_BTN):
        raise WaError("WhatsApp'ta 'Sesli arama' düğmesine basılamadı.")
    if not _wait(lambda: uia.exists(END_BTN), 10):
        raise WaError("WhatsApp araması başlamadı ('Aramayı sonlandır' düğmesi görünmedi).")
    return True


# --- Ses: TTS -> sanal kablo, karşı taraf <- hoparlör loopback -------------------------------------------------------
def _speak(text):
    import numpy as np
    import sounddevice as sd
    import voice
    from piper.config import SynthesisConfig
    dev = cable_index()
    if dev is None:  # varsayılan hoparlöre çalmak karşı tarafa ulaşmaz
        raise WaError("'CABLE Input' ses aygıtı bulunamadı; 'aramaları kur' ile kurulumu tamamlayın.")
    for chunk in voice._load_piper().synthesize(text, SynthesisConfig(length_scale=voice.SPEECH_SPEED)):
        sd.play(np.frombuffer(chunk.audio_int16_bytes, dtype=np.int16), chunk.sample_rate, device=dev)
        sd.wait()


def _loopback_source(sc):
    """WhatsApp'ın uygulama bazlı hoparlörü (Ses karıştırıcısında seçildiyse), yoksa varsayılan hoparlör."""
    try:
        import callsetup
        guid = callsetup.whatsapp_speaker_guid()
        if guid:
            for spk in sc.all_speakers():
                if guid in str(spk.id).lower():
                    return str(spk.id)
    except Exception:
        pass
    return str(sc.default_speaker().id)


def _listen(timeout_ms):
    """WhatsApp'ın çıkış aygıtının loopback'inden bir cümle (VAD: 700 ms sessizlikte biter, en çok 15 sn). PCM16 ya da None."""
    import numpy as np
    import soundcard as sc
    mic = sc.get_microphone(_loopback_source(sc), include_loopback=True)
    out, floor, quiet, voiced, talking = [], 0.006, 0, 0, False
    start = time.monotonic()
    with mic.recorder(samplerate=RATE, channels=1) as rec:
        while time.monotonic() - start < (15 if talking else timeout_ms / 1000):
            f = rec.record(numframes=320)[:, 0]
            rms = float(np.sqrt(np.mean(f * f))) if len(f) else 0.0
            loud = rms > max(0.015, floor * 3)
            if not talking:
                floor = 0.95 * floor + 0.05 * rms
            if loud:
                talking, quiet, voiced = True, 0, voiced + 1
            elif talking:
                quiet += 1
            if talking:
                out.append(f)
            if talking and quiet > 35:
                break
    if voiced < 10:
        return None
    return (np.clip(np.concatenate(out), -1, 1) * 32767).astype(np.int16).tobytes()


SPEAK = _speak                    # fn(metin)
LISTEN = _listen                  # fn(zaman_aşımı_ms) -> pcm16 | None
IN_CALL = lambda: UIA.exists(END_BTN)   # noqa: E731
HANG_UP = lambda: UIA.click(END_BTN)    # noqa: E731
ACTIVE = threading.Event()


def _say(text):
    if text:
        try:
            SPEAK(text)
        except Exception:
            pass


def _reply(cid, pcm):
    """Duyulanı yazıya çevir + calls.heard; cevap FILLER_MS'ten uzun sürerse dolgu cümlesi (hat sessiz kalmaz)."""
    box = {}

    def work():
        text = calls.TRANSCRIBE(pcm, RATE) if calls.TRANSCRIBE else ""
        box["r"] = calls.heard(cid, text) if text.strip() else None

    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(calls.FILLER_MS / 1000)
    if t.is_alive():
        _say(calls.FILLER)
        t.join(40)
    return box.get("r")


def run_call(direction, number="", contact="", purpose="", call_id=None):
    """Bir WhatsApp görüşmesini yürüt (arama açıldıktan / cevaplandıktan sonra). Döner: bitiş nedeni."""
    ACTIVE.set()
    st = calls.start(direction, number, contact, purpose, call_id, channel="whatsapp")
    cid = st["id"]
    reason = "bitti"
    try:
        if direction == "out":  # karşı taraf açtı mı bilinmez: ilk sesi ("Alo") bekle, gelmezse 25 sn sonra tanıt
            LISTEN(25000)
            if not IN_CALL():
                reason = "açılmadı"
                return reason
        _say(st["say"])
        silent = 0
        while IN_CALL():
            pcm = LISTEN(15000)
            if not IN_CALL():
                reason = "kapandı"
                return reason
            if pcm is None:
                silent += 1
                if silent == 2:
                    _say("Sizi duyamıyorum, orada mısınız?")
                if silent >= 4:
                    _say("Sesinizi alamıyorum, size dönüş yapılacak. İyi günler.")
                    reason = "sessizlik"
                    return reason
                continue
            silent = 0
            r = _reply(cid, pcm)
            if r is None:
                continue
            _say(r.get("say", ""))
            if r.get("end"):
                return reason
        reason = "kapandı"
        return reason
    except Exception:
        reason = "hata"
        return reason
    finally:
        try:
            if IN_CALL():
                HANG_UP()
        except Exception:
            pass
        calls.finish(cid, reason)
        ACTIVE.clear()


def resolve(who, lookup=None):
    """Ad -> (numara, görünen ad). lookup: fn(ad) -> 'OK|ad|numara' | 'ASK|soru' (birden çok eşleşme) | başka metin
    (telefon rehberi; uygulamanın 'contact' komutu). Rehberden çıkmazsa WhatsApp'ın arama kutusu: ('', ad)."""
    if dialable(who):
        return digits(who) if not str(who).strip().startswith("+") else "+" + digits(who), ""
    if lookup is not None:
        try:
            r = lookup(who)
        except Exception:
            r = None
        if isinstance(r, str) and r.startswith("OK|"):
            _, name, number = (r.split("|", 2) + ["", ""])[:3]
            if dialable(number):
                return number.strip(), name.strip()
        elif isinstance(r, str) and r.startswith("ASK|"):
            raise WaError(r[4:].strip())  # birden çok eşleşme: sahibe sor
        # rehberde yok / izin yok / telefon çevrimdışı: WhatsApp'ın kendi arama kutusu
    return "", str(who).strip()


def place_call(arg, lookup=None, uia=None):
    """phone_do('call'): arg = 'kimlik|kişi|amaç' (bridge._prepare_call biçimi). Döner: sahibe söylenecek metin."""
    cid, who, purpose = (str(arg).split("|", 2) + ["", ""])[:3]
    who = who.strip()
    if not who:
        return "Kimi arayayım, Efendim? Biçim: 'kişi|amaç'."
    if ACTIVE.is_set():
        return "Şu an zaten bir WhatsApp görüşmesi sürüyor."
    try:
        number, name = resolve(who, lookup)
        dial(number or name, by_name=not number, uia=uia)
    except WaError as e:
        return f"WhatsApp araması yapılamadı: {e}"
    threading.Thread(target=run_call, args=("out", number, name, purpose.strip(), cid.strip() or None),
                     daemon=True, name="friday-wa-call").start()
    label = f"{name} ({number})" if name and number else (name or number)
    return f"Arıyorum: {label} (WhatsApp Desktop üzerinden). Görüşmeyi ben yürüteceğim; bitince özeti bildiririm."


# --- Gelen WhatsApp araması: meşgulken cevapla -----------------------------------------------------------------------
def answer_delay():
    try:
        d = int(settings().get("delay", DEFAULT_DELAY))
    except (TypeError, ValueError):
        d = DEFAULT_DELAY
    return max(0, min(30, d))


def watch_once(state, uia=None):
    """Bir yoklama adımı (testlenebilir). state = {"seen": zaman|None}. Cevaplandıysa True."""
    uia = uia or UIA
    if ACTIVE.is_set() or not busy_now() or not use_pc():
        state["seen"] = None
        return False
    if not uia.exists(ANSWER_BTN, toasts=True):
        state["seen"] = None
        return False
    now = time.monotonic()
    if state.get("seen") is None:
        state["seen"] = now
        return False
    if now - state["seen"] < answer_delay():
        return False
    who = uia.caller()
    state["seen"] = None
    if not uia.click(ANSWER_BTN, toasts=True):
        return False
    number, contact = (re.sub(r"[^\d+]", "", who), "") if _NUMBER.fullmatch(who or "") else ("", who)
    ACTIVE.set()
    threading.Thread(target=run_call, args=("in", number, contact), daemon=True, name="friday-wa-in").start()
    return True


def start_watcher():
    """FRIDAY açılışında çağrılır; meşgul modu kapalıyken yalnız ayar dosyasına bakar (UIA taraması yok)."""
    def loop():
        state = {"seen": None}
        while True:
            try:
                watch_once(state)
            except Exception:
                state["seen"] = None
            time.sleep(1.0 if busy_now() else 5.0)
    threading.Thread(target=loop, daemon=True, name="friday-wa-watch").start()
