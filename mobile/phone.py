"""Telefon katmanı: Termux:API komutları ve Android `am` niyetleri (alarm, zamanlayıcı, bildirim, pil, fener, ses,
uygulama/link açma, pano) + sesli konuşma (termux-tts-speak) ve dinleme (termux-speech-to-text).
Hiçbir komut asılı kalmaz: hepsi zaman aşımlı çalışır, eksik komutta ne kurulacağını söyleyen bir mesaj döner.
SMS, arama, rehber, konum ve kamera çekimi bilerek YOK (gizlilik/güvenlik)."""
import json
import queue
import re
import subprocess
import threading

try:
    from core import tool
except ImportError:  # core.py henüz yok / tek başına test: aynı biçimde kayda geçiren küçük yedek
    TOOLS_FALLBACK = {}

    def tool(name, sections=frozenset({"phone"}), description="", params=None, required=()):
        def deco(fn):
            TOOLS_FALLBACK[name] = {"fn": fn, "sections": set(sections), "spec": {"type": "function", "function": {
                "name": name, "description": description,
                "parameters": {"type": "object", "properties": params or {}, "required": list(required)}}}}
            return fn
        return deco

TIMEOUT = 15
API_HINT = "Termux'ta `pkg install termux-api` kurun ve Termux:API uygulamasını yükleyin, Efendim."


def _run(argv, timeout=TIMEOUT, input=None):
    """Komutu çalıştırır: (başarılı_mı, çıktı). Asla asılı kalmaz, istisna fırlatmaz."""
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, input=input)
    except FileNotFoundError:
        return False, f"'{argv[0]}' komutu yok. " + (API_HINT if argv[0].startswith("termux-") else "Termux içinde misiniz, Efendim?")
    except subprocess.TimeoutExpired:
        return False, f"'{argv[0]}' {timeout} sn içinde cevap vermedi (Termux:API izinlerini kontrol edin)."
    except OSError as e:
        return False, f"'{argv[0]}' çalıştırılamadı: {e}"
    out = ((p.stdout or "") + (p.stderr or "")).strip()
    # Termux'un `am`'i hatada da 0 dönebiliyor; çıktıdaki "Error" satırı da başarısızlık sayılır
    return p.returncode == 0 and not re.search(r"^Error", out, re.M), out


def _am(*args):
    return _run(["am", "start", *args])


# --- Alarm / zamanlayıcı ----------------------------------------------------------------------------------
def parse_times(text):
    """'7', '7:30', '07.30', '19:05', '0730', '06:30, 06:40 ve 7' -> [(7, 0), ...]. Geçersizde ValueError."""
    parts = [p.strip() for p in re.split(r",|;|\bve\b|\n", str(text)) if p.strip()]
    if not parts:
        raise ValueError("saat yok")
    out = []
    for p in parts:
        p = re.sub(r"^(saat)\s*", "", p.lower()).strip()
        m = re.fullmatch(r"(\d{1,2})(?:\s*[:.\s]\s*(\d{1,2}))?", p) or re.fullmatch(r"(\d{2})(\d{2})", p)
        if not m:
            raise ValueError(f"'{p}' saat değil")
        h, mi = int(m.group(1)), int(m.group(2) or 0)
        if not (0 <= h <= 23 and 0 <= mi <= 59):
            raise ValueError(f"'{p}' aralık dışında")
        out.append((h, mi))
    return out


def alarm_argv(hour, minute, label=""):
    argv = ["am", "start", "-a", "android.intent.action.SET_ALARM",
            "--ei", "android.intent.extra.alarm.HOUR", str(hour), "--ei", "android.intent.extra.alarm.MINUTES", str(minute)]
    if label:
        argv += ["--es", "android.intent.extra.alarm.MESSAGE", label]
    return argv + ["--ez", "android.intent.extra.alarm.SKIP_UI", "true"]


@tool("set_alarm", sections={"phone"}, description="Telefonda gerçek alarm kur. Birden çok saat virgülle verilebilir",
      params={"time": {"type": "string", "description": "'07:30' ya da '06:30, 06:40'"},
              "label": {"type": "string", "description": "Alarm adı (isteğe bağlı)"}}, required=("time",))
def set_alarm(time, label=""):
    try:
        times = parse_times(time)
    except ValueError as e:
        return f"Saat anlaşılamadı ({e}). Örnek: '07:30' ya da '06:30, 06:40', Efendim."
    done, errs = [], []
    for h, m in times:
        ok, out = _run(alarm_argv(h, m, label.strip()))
        (done if ok else errs).append(f"{h:02d}:{m:02d}" if ok else f"{h:02d}:{m:02d} ({out[:120]})")
    msg = ("Alarm kuruldu: " + ", ".join(done) + (f" — {label}" if label else "")) if done else ""
    return (msg + ("; " if msg else "") + "kurulamadı: " + ", ".join(errs)) if errs else msg


def _num(v):
    try:
        return float(str(v).replace(",", ".").strip() or 0)
    except ValueError:
        raise ValueError(f"'{v}' sayı değil")


@tool("set_timer", sections={"phone"}, description="Saat uygulamasında geri sayım zamanlayıcısı kur",
      params={"minutes": {"type": "string", "description": "Dakika"},
              "seconds": {"type": "string", "description": "Saniye (isteğe bağlı)"}})
def set_timer(minutes="0", seconds="0"):
    try:
        total = int(round(_num(minutes) * 60 + _num(seconds)))
    except ValueError as e:
        return f"Süre anlaşılamadı ({e}), Efendim."
    if not 1 <= total <= 86400:
        return "Süre 1 saniye ile 24 saat arasında olmalı, Efendim."
    ok, out = _am("-a", "android.intent.action.SET_TIMER", "--ei", "android.intent.extra.alarm.LENGTH", str(total),
                  "--ez", "android.intent.extra.alarm.SKIP_UI", "true")
    m, s = divmod(total, 60)
    return f"Zamanlayıcı kuruldu: {m} dk" + (f" {s} sn" if s else "") if ok else f"Zamanlayıcı kurulamadı: {out[:200]}"


# --- Bildirim / pil / fener / ses ---------------------------------------------------------------------------
@tool("notify", sections={"phone"}, description="Telefona bildirim gönder",
      params={"title": {"type": "string"}, "text": {"type": "string"}}, required=("title",))
def notify(title, text=""):
    ok, out = _run(["termux-notification", "--title", title, "--content", text or " "])
    return "Bildirim gönderildi." if ok else f"Bildirim gönderilemedi: {out[:200]}"


def format_battery(d):
    st, plug = str(d.get("status", "")).upper(), str(d.get("plugged", "UNPLUGGED")).upper()
    durum = "dolu" if st == "FULL" else "şarjda" if st == "CHARGING" or plug not in ("UNPLUGGED", "") else "şarjda değil"
    s = f"Pil %{d.get('percentage', '?')}, {durum}"
    t = d.get("temperature")
    return s + (f", {round(float(t))} °C" if t is not None else "")


@tool("battery", sections={"phone"}, description="Pil yüzdesi, şarj durumu ve sıcaklığı")
def battery():
    ok, out = _run(["termux-battery-status"])
    if not ok:
        return f"Pil bilgisi alınamadı: {out[:200]}"
    try:
        return format_battery(json.loads(out))
    except (ValueError, AttributeError):
        return f"Pil bilgisi okunamadı: {out[:200]}"


def _truthy(v):
    return v if isinstance(v, bool) else str(v).strip().lower() in ("true", "1", "on", "aç", "ac", "evet", "yak")


@tool("flashlight", sections={"phone"}, description="El fenerini aç (true) ya da kapat (false)",
      params={"on": {"type": "boolean"}}, required=("on",))
def flashlight(on=True):
    on = _truthy(on)
    ok, out = _run(["termux-torch", "on" if on else "off"])
    return ("Fener açıldı." if on else "Fener kapandı.") if ok else f"Fener ayarlanamadı: {out[:200]}"


STREAMS = {"müzik": "music", "muzik": "music", "medya": "music", "music": "music", "alarm": "alarm",
           "bildirim": "notification", "notification": "notification", "zil": "ring", "ring": "ring",
           "sistem": "system", "system": "system", "arama": "call", "call": "call"}


def volume_level(level, max_volume):
    """'50%' / 'yüzde 50' / '%50' yüzde; düz sayı max'tan büyükse (≤100) yine yüzde sayılır; yoksa doğrudan seviye."""
    s = str(level).strip().lower()
    pct = "%" in s or "yüzde" in s or "yuzde" in s
    n = _num(re.sub(r"[^\d.,]", "", s) or "x")
    if not pct and n > max_volume:
        pct = True
    if pct:
        if not 0 <= n <= 100:
            raise ValueError("yüzde 0-100 olmalı")
        return round(n * max_volume / 100)
    if n < 0:
        raise ValueError("seviye negatif olamaz")
    return int(round(n))


@tool("volume", sections={"phone"}, description="Ses seviyesini ayarla (0-15 ya da yüzde). Boş seviye = mevcut durum",
      params={"level": {"type": "string", "description": "'8' ya da '%50'"},
              "stream": {"type": "string", "description": "müzik | alarm | bildirim | zil"}})
def volume(level="", stream="music"):
    st = STREAMS.get(str(stream or "music").strip().lower())
    if not st:
        return "Ses kanalı: müzik, alarm, bildirim, zil, sistem ya da arama olmalı, Efendim."
    ok, out = _run(["termux-volume"])
    if not ok:
        return f"Ses bilgisi alınamadı: {out[:200]}"
    try:
        info = {d["stream"]: d for d in json.loads(out)}[st]
    except (ValueError, KeyError, TypeError):
        return f"Ses bilgisi okunamadı: {out[:200]}"
    mx = int(info.get("max_volume", 15))
    if str(level).strip() == "":
        return f"{st} sesi {info.get('volume')}/{mx}"
    try:
        lv = min(volume_level(level, mx), mx)
    except ValueError as e:
        return f"Seviye anlaşılamadı ({e}), Efendim."
    ok, out = _run(["termux-volume", st, str(lv)])
    return f"{st} sesi {lv}/{mx} yapıldı." if ok else f"Ses ayarlanamadı: {out[:200]}"


# --- Link / uygulama / pano --------------------------------------------------------------------------------
@tool("open_url", sections={"phone"}, description="Linki telefonun tarayıcısında aç",
      params={"url": {"type": "string"}}, required=("url",))
def open_url(url):
    url = str(url).strip()
    if not re.match(r"^https?://", url, re.I):
        if "://" in url or " " in url or "." not in url:
            return "Sadece http(s) linki açabilirim, Efendim."
        url = "https://" + url
    ok, out = _run(["termux-open-url", url])
    return f"Açıldı: {url}" if ok else f"Link açılamadı: {out[:200]}"


# Değer: paket adı ya da ("intent", eylem). Xiaomi'de saat uygulaması da com.android.deskclock.
APPS = {"spotify": "com.spotify.music", "whatsapp": "com.whatsapp", "instagram": "com.instagram.android",
        "youtube": "com.google.android.youtube", "telegram": "org.telegram.messenger", "chrome": "com.android.chrome",
        "gmail": "com.google.android.gm", "haritalar": "com.google.android.apps.maps", "maps": "com.google.android.apps.maps",
        "saat": "com.android.deskclock", "clock": "com.android.deskclock", "alarm": "com.android.deskclock",
        "kamera": ("intent", "android.media.action.STILL_IMAGE_CAMERA"),
        "camera": ("intent", "android.media.action.STILL_IMAGE_CAMERA"),
        "ayarlar": ("intent", "android.settings.SETTINGS"), "settings": ("intent", "android.settings.SETTINGS"),
        "tiktok": "com.zhiliaoapp.musically", "pubg": "com.tencent.ig", "pubgmobile": "com.tencent.ig",
        "efootball": "jp.konami.pesam", "threads": "com.instagram.barcelona", "twitter": "com.twitter.android",
        "x": "com.twitter.android", "galeri": "com.miui.gallery", "gallery": "com.miui.gallery",
        "hesapmakinesi": "com.miui.calculator", "hesapmakinası": "com.miui.calculator", "calculator": "com.miui.calculator",
        "playstore": "com.android.vending", "play": "com.android.vending"}


def resolve_app(name):
    """Takma ad -> paket ya da ('intent', eylem). Paket adı (nokta içeren) aynen döner; bilinmeyende None."""
    n = re.sub(r"\s+", "", str(name).strip().lower())
    n = re.sub(r"'.*$", "", re.sub(r"uygulamas[ıi](n[ıi])?$|uygulama$", "", n))  # "spotify'ı", "saat uygulaması"
    for cand in (n, re.sub(r"(y?[ıiuü])$", "", n)):  # "kamerayı" -> "kamera"
        if cand in APPS:
            return APPS[cand]
    return n if re.fullmatch(r"[a-z][\w]*(\.[\w]+)+", n) else None


def _launch(pkg):
    """Önce `am start` (MAIN/LAUNCHER + -p paket: Android uygulamanın açılış ekranını kendisi seçer),
    olmazsa `monkey -p paket -c LAUNCHER 1`."""
    ok, out = _am("-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER", "-p", pkg)
    if ok:
        return True, out
    ok2, out2 = _run(["monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1"])
    return ok2 and "No activities found" not in out2, out2 or out


@tool("open_app", sections={"phone"}, description="Telefonda uygulama aç (spotify, whatsapp, youtube, kamera, saat, ayarlar...)",
      params={"name": {"type": "string"}}, required=("name",))
def open_app(name):
    target = resolve_app(name)
    if target is None:  # yüklü paketlerde ara (ör. 'netflix' -> com.netflix.mediaclient)
        key = re.sub(r"\W", "", str(name).lower())
        ok, out = _run(["pm", "list", "packages"])
        hits = [l.split(":", 1)[1] for l in out.splitlines() if l.startswith("package:") and key and key in l.lower()] if ok else []
        if not hits:
            return f"'{name}' uygulamasını bulamadım, Efendim. Bilinenler: {', '.join(sorted(APPS))}"
        target = min(hits, key=len)
    if isinstance(target, tuple):
        ok, out = _am("-a", target[1])
    else:
        ok, out = _launch(target)
    return f"{name} açıldı." if ok else f"{name} açılamadı: {out[:200]}"


@tool("get_clipboard", sections={"phone"}, description="Panodaki (kopyalanan) metni oku")
def get_clipboard():
    ok, out = _run(["termux-clipboard-get"])
    if not ok:
        return f"Pano okunamadı: {out[:200]}"
    return (out[:1500] + (" …(kısaltıldı)" if len(out) > 1500 else "")) if out else "Pano boş."


@tool("set_clipboard", sections={"phone"}, description="Metni panoya kopyala",
      params={"text": {"type": "string"}}, required=("text",))
def set_clipboard(text):
    ok, out = _run(["termux-clipboard-set"], input=str(text))
    return "Panoya kopyalandı." if ok else f"Panoya kopyalanamadı: {out[:200]}"


# --- Parlaklık / Wi-Fi / durum (köprü yardımcıları) ---------------------------------------------------------
def brightness(level="auto"):
    """Ekran parlaklığını ayarla ('auto', '%50' ya da 0-255)."""
    s = str("" if level is None else level).strip().lower()
    if s in ("", "auto", "otomatik"):
        val = "auto"
    else:
        pct = "%" in s or "yüzde" in s or "yuzde" in s
        try:
            if pct:
                m = re.fullmatch(r"(?:%\s*|y[üu]zde\s*)?(-?\d+(?:[.,]\d+)?)\s*%?", s)
                if not m:
                    raise ValueError
                n = _num(m.group(1))
                if not 0 <= n <= 100:
                    return "Parlaklık yüzdesi 0-100 arasında olmalı, Efendim."
                val = max(0, min(255, int(round(n * 255 / 100))))
            elif re.fullmatch(r"\d+", s):
                val = max(0, min(255, int(s)))
            else:
                raise ValueError
        except ValueError:
            return "Parlaklık anlaşılamadı. Örnek: 'auto', '%50' ya da 0-255 arası bir sayı, Efendim."
    ok, out = _run(["termux-brightness", str(val)])
    if not ok:
        return f"Parlaklık ayarlanamadı: {out[:200]}"
    return "Parlaklık otomatik yapıldı." if val == "auto" else f"Parlaklık {val}/255 yapıldı."


def wifi():
    """Wi-Fi ağ adı, IP ve bağlantı hızı özeti."""
    ok, out = _run(["termux-wifi-connectioninfo"])
    if not ok:
        return f"Wi-Fi bilgisi alınamadı: {out[:200]}"
    try:
        d = json.loads(out)
    except ValueError:
        return f"Wi-Fi bilgisi okunamadı: {out[:200]}"
    if not isinstance(d, dict):
        return f"Wi-Fi bilgisi okunamadı: {out[:200]}"
    state = str(d.get("supplicant_state", "")).upper()
    ssid = str(d.get("ssid") or "").strip()
    ip = str(d.get("ip") or "").strip()
    if (state and state != "COMPLETED") or (ssid in ("", "<unknown ssid>") and ip in ("", "0.0.0.0")):
        return "Wi-Fi bağlı değil."
    parts = [f"Wi-Fi: {ssid if ssid and ssid != '<unknown ssid>' else 'bilinmiyor'}"]
    if ip and ip != "0.0.0.0":
        parts.append(f"IP: {ip}")
    if d.get("link_speed_mbps") is not None:
        parts.append(f"Hız: {d['link_speed_mbps']} Mbps")
    if d.get("rssi") is not None:
        parts.append(f"Sinyal: {d['rssi']} dBm")
    return ", ".join(parts)


def phone_status():
    """Pil, müzik sesi ve Wi-Fi durumunu tek özette döndürür."""
    return "\n".join((battery(), volume("", "music"), wifi()))


# --- Ses: konuşma ve dinleme (app.py kullanır, araç değil) ---------------------------------------------------
def speakable(text):
    """Kod bloklarını, linkleri ve markdown işaretlerini sesli okunacak hale getirir (voice.py'deki gibi)."""
    text = re.sub(r"```.*?```", " Kodu ekrana yazdım. ", str(text), flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)   # [yazı](link) -> yazı
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    text = re.sub(r"[*_#`>|~]", "", text)
    return re.sub(r"\s+", " ", text).strip()


_q = queue.Queue()
_lock = threading.Lock()
_proc = None
_worker = None


def _speak_loop():
    global _proc
    while True:
        text = _q.get()
        try:
            for i in range(0, len(text), 3500):  # Android TTS ~4000 karakter sınırı
                with _lock:
                    try:
                        _proc = subprocess.Popen(["termux-tts-speak", "-l", "tr", text[i:i + 3500]],
                                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    except OSError:
                        _proc = None
                        break
                    p = _proc
                try:
                    p.wait(timeout=120)
                except subprocess.TimeoutExpired:
                    p.kill()
                if p.returncode not in (0, None):  # stop_speaking ile öldürüldü: kalan parçaları söyleme
                    break
        finally:
            with _lock:
                _proc = None
            _q.task_done()


def speak(text):
    """Metni Türkçe seslendirir; hemen döner (arka planda sırayla okunur)."""
    global _worker
    text = speakable(text)
    if not text:
        return
    if _worker is None:
        _worker = threading.Thread(target=_speak_loop, daemon=True)
        _worker.start()
    _q.put(text)


def stop_speaking():
    """Süren konuşmayı keser, sıradakileri atar."""
    while True:
        try:
            _q.get_nowait()
            _q.task_done()
        except queue.Empty:
            break
    with _lock:
        if _proc and _proc.poll() is None:
            _proc.kill()


def speaking():
    return bool(_q.unfinished_tasks)


def wait_speaking(timeout=120):
    """Konuşma bitene kadar bekler (dinlemeden önce: yoksa mikrofon FRIDAY'in kendi sesini duyar)."""
    import time
    end = time.monotonic() + timeout
    while _q.unfinished_tasks and time.monotonic() < end:
        time.sleep(0.05)


def listen(timeout=20):
    """Android'in konuşma tanıma ekranını açar, söyleneni döndürür; zaman aşımı/hata = ''.
    Dil: telefonun Google sesli yazma dili (Türkçe olmalı)."""
    ok, out = _run(["termux-speech-to-text"], timeout=timeout)
    if not ok:
        return ""
    lines = [l.strip() for l in out.splitlines() if l.strip()]
    return lines[-1] if lines else ""  # bazı sürümler ara sonuçları satır satır yazar: sonuncusu nihai
