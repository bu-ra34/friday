"""Arayüz köprüsü: FRIDAY'in olaylarını ui.py'ye taşıyan kancalar (araç satırları, paneller, kartlar, kamera durumu).

friday.py'den ayrıldı. F = friday modülü (friday.py bağlar): olay kancası (F.UI_EMIT), panel görüntü deposu
(F.UI_MEDIA) ve diğer ortak durum orada durur ve çağrı anında F üzerinden okunur; arayüz kapalıyken F.UI_EMIT hiçbir
şey yapmaz, testlerin `patch.object(f, "UI_EMIT", ...)` ek yerleri aynen çalışır.
"""
import concurrent.futures
import contextlib
import ctypes
import html
import math
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import automation
import bridge
import channels
import claudebrain
import codews
import desktop
import docs
import gmail
import guard
import idle
import imagegen
import mcpclient
import mind
import rag
import reminders
import skills
import spotify
import workflows

_NVIDIA_SMI = shutil.which("nvidia-smi")
_NOWIN = 0x08000000 if os.name == "nt" else 0

F = None  # friday modülü; friday.py içe aktarırken bind() ile bağlar


def bind(friday):
    global F
    F = friday


# Araç satırında gösterilebilecek argümanlar, öncelik sırasıyla. Yazılacak metin, kod, hafıza bilgisi, not gibi
# içerik taşıyanlar (text, code, fact, note, steps, task...) hiç gösterilmez.
DETAIL_KEYS = ("query", "url", "target", "title", "path", "folder", "command", "question", "name", "action", "keys",
               "level", "when", "start", "days", "times", "kind", "direction", "pattern", "file", "glob", "arg", "goal")
SECRET = re.compile(r"(?i)\b(token|api[_-]?key|secret|password|passwd|parola|şifre|bearer|authorization)\b"
                    r"(\s*[:=]\s*|\s+)(?:(?:bearer|basic)\s+)?\S+")  # "Authorization: Bearer x": x de gizlenir
OPAQUE = re.compile(r"\b(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[\w-]{24,}\b", re.A)  # anahtar/jeton benzeri uzun dizi


def tool_detail(args):
    """Arayüzdeki araç satırı: tek kısa argüman (sorgu, adres, yol, komut...). Adresin sorgu kısmı (jeton taşıyabilir)
    atılır, şifre/jeton benzeri değerler gizlenir. En çok 80 karakter."""
    if not isinstance(args, dict):
        return ""
    key = next((k for k in DETAIL_KEYS if args.get(k) not in (None, "")), None)
    if key is None:
        return ""
    text = " ".join(str(args[key]).split())
    if key == "url":
        text = re.split(r"[?#]", text, maxsplit=1)[0]
    text = OPAQUE.sub("…", SECRET.sub(r"\1 …", text))
    return text if len(text) <= 80 else text[:79] + "…"


TOOL_FAILED = ("Araç hatası", "ENGELLENDİ", "Hata")  # bu önekle dönen araç sonucu başarısız sayılır (ok: false)
NO_RESULT = {"get_clipboard"}  # sonucu sahibe de arayüzde gösterilmeyen araçlar
PREVIEW = 600  # tool_done sonuç önizlemesi (karakter)
URL_QUERY = re.compile(r"(\bhttps?://[^\s?#]+)[?#]\S*")  # adresin sorgu kısmı jeton taşıyabilir


PANELS = threading.local()  # .on: sahibin turunda araç çalışıyor (misafirin turunda panel yok)
_panel_ids = iter(range(1, 1 << 62))


def ui_preview(text, limit=PREVIEW):
    """Araç sonucunun arayüz önizlemesi: tek satır, adres sorguları atılmış, şifre/jeton benzeri değerler gizli."""
    text = " ".join(str(text)[:limit * 3].split())
    text = OPAQUE.sub("…", SECRET.sub(r"\1 …", URL_QUERY.sub(r"\1", text)))
    return text if len(text) <= limit else text[:limit - 1] + "…"


LIVE_LIMIT = 20000  # canlı akış panelindeki tam çıktı/argüman sınırı (karakter)


def live_text(text, limit=LIVE_LIMIT):
    """Canlı akış paneli için çok satırlı metin: satırlar korunur, adres sorguları ve şifre/jeton benzeri değerler
    gizlenir; uzunsa başı ve sonu tutulur."""
    text = str(text)
    text = OPAQUE.sub("…", SECRET.sub(r"\1 …", URL_QUERY.sub(r"\1", text)))
    if len(text) > limit:
        text = text[:limit // 2] + f"\n… ({len(text) - limit} karakter atlandı) …\n" + text[-limit // 2:]
    return text


def live_args(args):
    """Araç argümanlarının okunur, gizlenmiş tam hâli (komut, kod, yol...)."""
    if isinstance(args, dict):
        parts = [f"{k}:\n{v}" if isinstance(v, str) and "\n" in v else f"{k}: {v}" for k, v in args.items()]
        return live_text("\n".join(parts), 6000)
    return live_text(args or "", 6000)


def tool_done(name, result, ms, owner):
    """tool_done olayı: süre (ms); hata/engelde ok: false; sonuç önizlemesi sadece sahibin turunda.
    result None: araç yarıda kesildi (Durdur)."""
    event = {"type": "tool_done", "name": name, "ms": ms}
    if result is None:
        return event
    text = str(result)
    if guard.outcome(name, text) != "ok":  # hata, "iş olmadı", engel ya da reddedilen onay
        event["ok"] = False
    if owner and name not in NO_RESULT:
        event["result"] = ui_preview(text)
        event["output"] = live_text(text)
    return event


def ui_panel(kind, title, content="", lang="", url=""):
    """Arayüzün yan paneli (image/text/code/list). Sadece sahibin turunda araç çalışırken; geçmişe girmez."""
    if F.UI_EMIT is F._no_ui or not getattr(PANELS, "on", False):
        return
    F.UI_EMIT({"type": "panel", "id": f"p{next(_panel_ids)}", "kind": kind, "title": title, "content": content,
             "lang": lang, "url": url})


def ui_image(image, title):
    """Görüntüyü (PIL ya da JPEG baytları; en çok 1600 px JPEG) arayüzün bellek deposuna koyup görüntü paneli açar.
    Arayüz yoksa ya da misafirin turuysa hiçbir şey yapmaz (kodlama da yok)."""
    if F.UI_MEDIA is None or F.UI_EMIT is F._no_ui or not getattr(PANELS, "on", False):
        return
    try:  # panel gösterilemese de araç (fotoğraf, görme) işini yapsın
        link = F.UI_MEDIA(image if isinstance(image, bytes) else F._jpeg(image))
    except Exception:
        return
    ui_panel("image", title, url=link)


def ui_panel_for(name, result):
    """Başarılı araç sonucundan panel: takvim/mail listesi, mail metni, kod, uzun Python çıktısı."""
    text = str(result)
    if name == "google_events":
        ui_panel("list", "Takvim", text)
    elif name == "read_mail":
        ui_panel("list", "Mailler", text)
    elif name == "open_mail":
        subject = re.search(r"^Konu: *(.*)$", text, re.M)
        ui_panel("text", (subject.group(1).strip() if subject else "") or "Mail", text)
    elif name == "ask_coder":
        ui_panel("code", "Kod", text, "python" if re.search(r"\b(def|import)\b", text) else "")
    elif name in ("code_edit", "code_patch"):
        ui_panel("code", "Kod Değişikliği", text, "diff")
    elif name == "code_symbols":
        ui_panel("text", "Sembol Haritası", text)
    elif name == "code_task":
        ui_panel("text", "Görev Planı", text)
    elif name == "code_autopilot":
        ui_panel("text", "Otopilot Raporu", text)
    elif name == "code_git" and ("diff --git" in text or len(text) > 200):
        ui_panel("code" if "diff --git" in text else "text", "Git", text, "diff" if "diff --git" in text else "")
    elif name == "run_python" and len(text) > 800:
        ui_panel("text", "Çıktı", text)


def ui_say(text, who=None):
    """Modelden geçmeyen cevap (kısayol, karşılama, vedalaşma) arayüzde de FRIDAY mesajı olarak görünsün."""
    F.UI_EMIT({"type": "assistant_start", "who": who})
    F.UI_EMIT({"type": "assistant_delta", "text": text})
    F.UI_EMIT({"type": "assistant_end", "text": text, "who": who})


CONFIRM_WAIT = 60  # sn: onay kartı bu kadar bekler; cevap gelmezse komut çalıştırılmaz
_confirms = {}     # kart kimliği -> {"done": Event, "ok": bool | None}


def ui_confirm(kind, text, why):
    """Arayüz penceresinde onay kartı gösterir ve sahibin cevabını bekler (arayüzden/telefondan gelen tur konsoldan
    soru soramaz). Dönüş: True / False; açık pencere yoksa None (çağıran sese ya da redde düşer). Cevap gelmezse
    (CONFIRM_WAIT) ya da Durdur'a basılırsa False."""
    ui = sys.modules.get("ui")
    if F.UI_EMIT is F._no_ui or ui is None or not ui.clients():
        return None
    cid, slot = secrets.token_hex(8), {"done": threading.Event(), "ok": None}
    _confirms[cid] = slot
    F.UI_EMIT({"type": "confirm", "id": cid, "kind": kind, "text": str(text)[:2000], "why": why,
               "seconds": CONFIRM_WAIT})
    end = time.monotonic() + CONFIRM_WAIT
    try:
        while not slot["done"].wait(0.2):
            if F.CANCEL.is_set() or time.monotonic() >= end:
                break
    finally:
        _confirms.pop(cid, None)
        F.UI_EMIT({"type": "confirm_done", "id": cid})
    return bool(slot["ok"])


def ui_confirm_answer(cid, ok):
    """Onay kartının cevabı (ui.handlers["confirm"], Session.ui_confirm üzerinden). None = alındı, metin = reddedildi."""
    slot = _confirms.get(str(cid))
    if slot is None:
        return "Bu onay isteği artık geçerli değil."
    slot["ok"] = bool(ok)
    slot["done"].set()
    return None


def ui_listen(verify):
    """voice.listen; arayüzde dinleme durumu görünür."""
    import voice
    F.UI_EMIT({"type": "state", "state": "listening"})
    try:
        return voice.listen(verify=verify)
    finally:
        F.UI_EMIT({"type": "state", "state": "idle"})


def ui_presence(watcher):
    """Kamera açık mı, son 20 sn'de kimler tanındı (sahip "Efendim" diye görünür)."""
    if watcher is None or not watcher.available:
        return {"camera": False, "people": []}
    recent = watcher.people_recent(20)
    known = F.people() if recent - {"owner"} else {}  # kişi kayıtları diskten okunur: sadece gerekince
    names = sorted(known[p]["name"] for p in recent if p in known)
    return {"camera": True, "people": (["Efendim"] if "owner" in recent else []) + names}


def watch_ui_presence(ui, watcher, interval=2):
    """Arka plan: kamera durumunu ~2 sn'de bir arayüze yollar (ui.emit sadece değişince iletir)."""
    while ui.url() is not None:
        try:
            F.UI_EMIT({"type": "presence", **ui_presence(watcher)})
        except Exception:
            pass
        time.sleep(interval)


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


class _NVML_MEM(ctypes.Structure):
    _fields_ = [("total", ctypes.c_uint64), ("free", ctypes.c_uint64), ("used", ctypes.c_uint64)]


class _NVML_UTIL(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


_nvml_lib = False  # False: henüz denenmedi, None: yüklenemedi, CDLL: hazır


def _nvml_gpu():
    """Windows nvml.dll üzerinden alt süreç başlatmadan anlık GPU sıcaklığı/VRAM/kullanım okur."""
    global _nvml_lib
    if _nvml_lib is False:
        _nvml_lib = None
        for cand in ("nvml.dll", r"C:\Windows\System32\nvml.dll"):
            try:
                lib = ctypes.CDLL(cand)
                if lib.nvmlInit_v2() == 0:
                    _nvml_lib = lib
                    break
            except Exception:
                continue
    if _nvml_lib is None:
        return None
    try:
        handle = ctypes.c_void_p()
        if _nvml_lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(handle)) != 0:
            return None
        temp = ctypes.c_uint()
        mem = _NVML_MEM()
        util = _NVML_UTIL()
        if _nvml_lib.nvmlDeviceGetTemperature(handle, 0, ctypes.byref(temp)) != 0:
            return None
        if _nvml_lib.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(mem)) != 0:
            return None
        _nvml_lib.nvmlDeviceGetUtilizationRates(handle, ctypes.byref(util))
        return {
            "gpu_temp": int(temp.value),
            "vram_used": int(mem.used // (1024 * 1024)),
            "vram_total": int(mem.total // (1024 * 1024)),
            "gpu_util": int(util.gpu),
        }
    except Exception:
        return None


def ui_telemetry():
    """Stark HUD üst çubuğu için anlık yerel donanım (RAM/GPU) ve beyin/proje telemetrisi."""
    data = {}
    try:
        if hasattr(ctypes, "windll"):
            st = _MEMORYSTATUSEX()
            st.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)) and st.ullTotalPhys:
                total_gb = st.ullTotalPhys / (1024 ** 3)
                used_gb = (st.ullTotalPhys - st.ullAvailPhys) / (1024 ** 3)
                data.update(ram_used=round(used_gb, 1), ram_total=round(total_gb, 1), ram_pct=int(st.dwMemoryLoad))
    except Exception:
        pass
    gpu = _nvml_gpu()
    if gpu:
        data.update(gpu)
    elif _NVIDIA_SMI:
        try:
            r = subprocess.run(
                [_NVIDIA_SMI, "--query-gpu=temperature.gpu,memory.used,memory.total,utilization.gpu",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=3, stdin=subprocess.DEVNULL, creationflags=_NOWIN,
            )
            if r.returncode == 0 and r.stdout.strip():
                parts = [p.strip() for p in r.stdout.strip().splitlines()[0].split(",")]
                if len(parts) >= 4:
                    data.update(
                        gpu_temp=int(float(parts[0])),
                        vram_used=int(float(parts[1])),
                        vram_total=int(float(parts[2])),
                        gpu_util=int(float(parts[3])),
                    )
        except Exception:
            pass
    raw_model = str(getattr(F, "MODEL", "") or "")
    model = raw_model.replace("-Uncensored", "") if len(raw_model) > 22 and "-Uncensored" in raw_model else raw_model[:24]
    ctx_k = int(getattr(F, "CTX", 0) or 0) // 1024
    stats = getattr(F, "STATS", None) or {}
    tps = None
    try:
        if stats.get("predicted_per_second"):
            tps = round(float(stats["predicted_per_second"]), 1)
        elif stats.get("eval_count") and stats.get("eval_duration"):
            tps = round(float(stats["eval_count"]) / (float(stats["eval_duration"]) / 1e9), 1)
        elif stats.get("predicted_n") and stats.get("predicted_ms"):
            tps = round(float(stats["predicted_n"]) / (float(stats["predicted_ms"]) / 1000.0), 1)
    except (TypeError, ValueError, ZeroDivisionError):
        tps = None
    proj = Path(codews.STATE["root"]).name if codews.STATE.get("root") else ""
    data.update(model=model, ctx=ctx_k, project=proj, mode=getattr(F, "PERF_MODE", "dengeli"),
                effort=getattr(F, "EFFORT", "medium"), code_mode=bool(getattr(F, "CODE_MODE", False)),
                fast_low=bool(getattr(F, "FAST_LOW", False)))
    if tps is not None:
        data["tps"] = tps
    return data


def watch_ui_telemetry(ui, interval=4):
    """Arka plan: RAM/GPU/beyin/proje telemetrisini düzenli aralıklarla HUD'a yollar."""
    first = True
    while ui.url() is not None:
        if first or ui.clients() > 0:
            first = False
            try:
                fn = getattr(F, "ui_telemetry", ui_telemetry)
                F.UI_EMIT({"type": "telemetry", **fn()})
            except Exception:
                pass
        time.sleep(interval)


# --- Kartlar: takvim, okunmamış mail, çalan şarkı, hatırlatmalar. Model kullanılmaz; kaynak hata verirse atlanır ---
CARD_EVERY = 600  # sn: kartlar 10 dk'da bir yenilenir
CARD_TIMEOUT = 15  # sn: yanıt vermeyen kaynak beklenmez


def card_calendar():
    if not gmail.TOKEN_FILE.exists():  # giriş yoksa sormadan tarayıcıda izin sayfası açardı
        return None
    text = gmail.google_events("1")
    if text.startswith("Hata"):
        return None
    lines = [] if "etkinlik yok" in text else [re.sub(r"^\d\d\.\d\d \S+ ", "", x) for x in text.splitlines()
                                               if x.strip()]
    return {"kind": "calendar", "title": "Bugün", "lines": lines[:6] or ["Bugün etkinlik yok."],
            "ask": "Bugünkü programımı anlat"}


def card_mail():
    if not gmail.TOKEN_FILE.exists():
        return None
    text = gmail.read_mail("is:unread", "3")
    if text.startswith("Hata"):
        return None
    lines = []
    for r in (x.split(" | ", 2) for x in text.splitlines() if x.startswith("[")):
        if len(r) == 3:
            sender = re.sub(r"\s*<[^>]*>", "", r[1]).strip(' "') or r[1]
            lines.append(f"{sender} — {r[2]}")
    if not lines:
        return {"kind": "mail", "title": "Okunmamış mail yok", "lines": [], "ask": "Okunmamış maillerimi özetle"}
    try:  # yaklaşık sayı; okunamazsa listedekiler
        count = int(gmail._api("GET", f"{gmail.GMAIL}/messages", q="is:unread", maxResults=1)["resultSizeEstimate"])
    except Exception:
        count = len(lines)
    return {"kind": "mail", "title": f"{max(count, len(lines))} okunmamış mail", "lines": lines,
            "ask": "Okunmamış maillerimi özetle"}


def card_music():
    if not spotify.TOKEN_FILE.exists():  # giriş yoksa _api tarayıcı açardı; Spotify hiç başlatılmaz
        return None
    text = spotify.spotify_now()
    if text.startswith("Hata") or "çalmıyor" in text:
        return None
    return {"kind": "music", "title": "Çalıyor", "lines": [text], "ask": ""}


def card_reminders():
    text = reminders.list_reminders()
    if not text.startswith("#"):  # "Kurulu hatırlatıcı yok."
        return None
    return {"kind": "reminder", "title": "Hatırlatmalar",
            "lines": [re.sub(r"^#\d+ ", "", x) for x in text.splitlines()][:4], "ask": "Hatırlatmalarımı göster"}


CARD_SOURCES = [card_calendar, card_mail, card_music, card_reminders]


def ui_cards(timeout=CARD_TIMEOUT):
    """Kaynaklar paralel ve süre sınırıyla; hata veren, geciken ya da boş kaynak atlanır. Bu iş parçacıklarında
    Google girişi (tarayıcı) açılmaz."""
    out = {}

    def work(i, fn):
        gmail.QUIET.on = True
        try:
            out[i] = fn()
        except Exception:
            pass
    threads = [threading.Thread(target=work, args=(i, fn), daemon=True) for i, fn in enumerate(F.CARD_SOURCES)]
    for t in threads:
        t.start()
    end = time.monotonic() + timeout
    for t in threads:
        t.join(max(0, end - time.monotonic()))
    got = dict(out)
    return [got[i] for i in sorted(got) if got[i]]


def watch_ui_cards(ui, watcher, every=CARD_EVERY, interval=2):
    """Arka plan: kartları hemen ve 10 dk'da bir yeniler. Kartlarda mail konusu/takvim var: sahip ekranda değilken
    (owner_at_screen) boş liste yollanır, dönünce geri gelir. ui.emit sadece değişince iletir."""
    items, built = [], None
    while ui.url() is not None:
        try:
            if built is None or time.monotonic() - built >= every:
                built = time.monotonic()
                items = F.ui_cards()
            F.UI_EMIT({"type": "cards", "items": items if F.owner_at_screen(watcher) else []})
        except Exception:
            pass
        time.sleep(interval)


def start_ui(open_window=True):
    """Arayüz sunucusunu açar (sadece 127.0.0.1) ve olay kancalarını bağlar, adresi bir kez yazar. Açılamazsa FRIDAY
    arayüzsüz devam eder (None)."""
    import ui
    try:
        link = ui.start()
    except OSError as e:
        print(f"(Arayüz açılamadı: {e})", flush=True)
        return None
    F.UI_EMIT, F.UI_MEDIA, F.UI_SET_HISTORY = ui.emit, ui.add_media, ui.set_history
    F.UI_SET_CHAT = lambda cid, title: ui.emit({"type": "chat", "id": cid, "title": title})
    imagegen.SHOW = ui_image
    if "voice" in sys.modules:
        sys.modules["voice"].UI_EMIT = ui.emit
    print(f"Arayüz: {link}", flush=True)
    try:  # GitHub'da yeni sürüm var mı (açılışta + 6 saatte bir; çevrimdışıyken sessiz)
        import updater
        updater.start(ui.emit)
    except Exception:  # noqa: BLE001
        pass
    if ui.remote_hosts():  # telefon bağlantısı (Tailscale) bekçisi: dakikada bir denetler, durum değişince uyarır
        try:
            import remote_health
            remote_health.start(ui.emit, notify=lambda text: reminders.notify(remote_health.TITLE, text))
        except Exception:  # noqa: BLE001
            pass
    if open_window:
        ui.open_window()
    return ui


def stop_ui(ui):
    if "remote_health" in sys.modules:
        sys.modules["remote_health"].stop()
    ui.handlers.clear()
    ui.stop()
    F.UI_EMIT, F.UI_MEDIA = F._no_ui, None
    F.UI_SET_HISTORY = lambda messages: None
    F.UI_SET_CHAT = lambda chat_id, title: None
    if "voice" in sys.modules:
        sys.modules["voice"].UI_EMIT = sys.modules["voice"]._no_ui


# --- Etkileşimli HUD kontrolleri (/api/action): model beklemeden anında çalışan yerel işlemler --------------
_MEDIA_ALLOW = frozenset({"next", "previous", "playpause", "volume_up", "volume_down", "mute"})
_SPOTIFY_KINDS = frozenset({"playlist", "track", "artist", "album"})
_PHONE_SUBS = frozenset({
    "alarm", "timer", "volume", "brightness", "flashlight", "vibrate", "ring",
    "battery", "status", "open_app", "tts", "wifi", "sync",
})
_GIT_SUBS = frozenset({"status", "diff", "log", "checkpoint"})


def _safe_int(val, lo, hi, default=None):
    """Sayısal değeri güvenli biçimde [lo, hi] aralığında tam sayıya çevirir."""
    if isinstance(val, bool) or val is None:
        return default
    try:
        num = float(str(val).strip(" %"))
    except (TypeError, ValueError):
        return default
    if math.isnan(num) or math.isinf(num):
        return default
    return max(lo, min(hi, int(num)))


def _pc_volume_get():
    """Windows ana ses düzeyini (%0-100) ve sessiz durumunu okur; başarısız olursa None."""
    try:
        from pycaw.pycaw import AudioUtilities
        vol = AudioUtilities.GetSpeakers().EndpointVolume
        return {"level": round(vol.GetMasterVolumeLevelScalar() * 100), "muted": bool(vol.GetMute())}
    except Exception:
        return None


def _clean_sender(raw):
    """'Ad Soyad <mail@ornek.com>' biçiminden okunaklı gönderici adını çıkarır."""
    s = str(raw or "")
    return re.sub(r"\s*<[^>]*>", "", s).strip(' "') or s


@contextlib.contextmanager
def _quiet_gmail():
    """Arka plan HUD çağrılarında OAuth tarayıcı penceresi açılmasını geçici olarak engeller."""
    prev = getattr(gmail.QUIET, "on", False)
    gmail.QUIET.on = True
    try:
        yield
    finally:
        gmail.QUIET.on = prev


def _spotify_now_info():
    """Spotify API (veya masaüstü pencere başlığı) üzerinden çalan şarkı bilgisini döndürür."""
    has_tok = spotify.TOKEN_FILE.exists()
    if has_tok:
        try:
            data = spotify._api("GET", "/me/player") or {}
            it = data.get("item")
            if it:
                track = str(it.get("name") or "")
                artist = ", ".join(a.get("name", "") for a in (it.get("artists") or []) if a.get("name"))
                dev = str((data.get("device") or {}).get("name") or "")
                playing = bool(data.get("is_playing"))
                text = f"{artist} — {track}" if artist else track
                return {
                    "connected": True, "playing": playing, "track": track, "artist": artist,
                    "device": dev, "progress_ms": data.get("progress_ms") or 0,
                    "duration_ms": it.get("duration_ms") or 0, "text": text,
                }
        except Exception:
            pass
    title = ""
    try:
        title = str(desktop._spotify_title() or "").strip()
    except Exception:
        title = ""
    if title and not title.lower().startswith("spotify"):
        return {"connected": has_tok, "playing": True, "track": title, "artist": "", "device": "PC", "text": title}
    return {"connected": has_tok, "playing": False, "track": "", "artist": "", "device": "PC",
            "text": "Şu an bir şey çalmıyor."}


def _mail_list(query, count):
    """Gmail'den son mailleri başlık/gönderen/özet/okunmamış bilgisiyle paralel çeker."""
    if not gmail.TOKEN_FILE.exists():
        return {"ok": False, "error": "Google hesabı bağlı değil.", "status": 400}
    q = query or "in:inbox"
    with _quiet_gmail():
        resp = gmail._api("GET", f"{gmail.GMAIL}/messages", q=q, maxResults=count) or {}
        msgs = resp.get("messages") or []

        def fetch_meta(m):
            gmail.QUIET.on = True
            msg = gmail._api("GET", f"{gmail.GMAIL}/messages/{m['id']}", format="metadata",
                             metadataHeaders=["From", "Subject", "Date"])
            frm = gmail._header(msg, "from")
            subj = gmail._header(msg, "subject") or "(konusuz)"
            dt = gmail._header(msg, "date")
            labels = msg.get("labelIds") or []
            snippet = " ".join(gmail.INVISIBLE.sub("", html.unescape(msg.get("snippet", ""))).split())
            return {
                "id": m["id"], "from": _clean_sender(frm), "from_raw": frm,
                "subject": subj, "date": dt[:25], "snippet": snippet, "unread": "UNREAD" in labels,
                "ts": int(msg.get("internalDate") or 0) // 1000,
            }

        if msgs:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(msgs))) as ex:
                items = list(ex.map(fetch_meta, msgs))
        else:
            items = []
        est = int(resp.get("resultSizeEstimate", len(items)))
    return {"ok": True, "data": {"items": items, "query": q, "estimate": est}}


def _mail_open(mail_id):
    """Seçilen Gmail mesajının tam düz-metin içeriğini döndürür."""
    mid = str(mail_id or "").strip("[] ")
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", mid):
        return {"ok": False, "error": "Geçersiz mail kimliği.", "status": 400}
    if not gmail.TOKEN_FILE.exists():
        return {"ok": False, "error": "Google hesabı bağlı değil.", "status": 400}
    with _quiet_gmail():
        msg = gmail._api("GET", f"{gmail.GMAIL}/messages/{mid}", format="full")
        frm = gmail._header(msg, "from")
        to = gmail._header(msg, "to")
        dt = gmail._header(msg, "date")
        subj = gmail._header(msg, "subject") or "(konusuz)"
        raw_body = gmail._body(msg.get("payload", {}))
        body = re.sub(r"\n\s*\n+", "\n\n", gmail.INVISIBLE.sub("", raw_body)).strip()[:12000]
        labels = msg.get("labelIds") or []
    text = f"Kimden: {frm}\nKime: {to}\nTarih: {dt}\nKonu: {subj}\n\n{body}"
    return {"ok": True, "data": {
        "id": mid, "from": _clean_sender(frm), "from_raw": frm, "to": to, "date": dt,
        "subject": subj, "body": body, "unread": "UNREAD" in labels, "text": text,
    }}


def _err(msg, status=400):
    return {"ok": False, "error": str(msg), "status": status}


def _act_media(action, args):
    if action == "media":
        key = str(args.get("key") or "")
        if key not in _MEDIA_ALLOW:
            return _err("Geçersiz medya tuşu.")
        out = str(desktop.media(key))
        if out.startswith(("Hata:", "Geçersiz işlem")):
            return _err(out, 500)
        title = ""
        try:
            title = str(desktop._spotify_title() or "").strip()
        except Exception:
            title = ""
        return {"ok": True, "message": out, "data": {"track": title, "volume": _pc_volume_get()}}
    if action == "pc_volume_get":
        return {"ok": True, "data": _pc_volume_get() or {"level": None, "muted": False}}
    if action == "pc_volume_set":
        level = _safe_int(args.get("level"), 0, 100, None)
        if level is None:
            return _err("Geçersiz ses seviyesi.")
        out = str(desktop.set_volume(str(level)))
        if out.startswith("Hata:"):
            return _err(out, 500)
        return {"ok": True, "message": out, "data": {"level": level, "muted": False}}
    if action == "spotify_now":
        return {"ok": True, "data": _spotify_now_info()}
    if not spotify.TOKEN_FILE.exists():
        return _err("Spotify hesabı bağlı değil.")
    if action == "spotify_playlists":
        data = spotify._api("GET", "/me/playlists", limit=30) or {}
        items = [
            {
                "id": str(p.get("id") or ""),
                "name": str(p.get("name") or ""),
                "tracks": int((p.get("tracks") or p.get("items") or {}).get("total") or 0),
                "owner": str((p.get("owner") or {}).get("display_name") or ""),
            }
            for p in (data.get("items") or []) if p
        ]
        return {"ok": True, "data": {"items": items}}
    query = str(args.get("query") or "").strip()[:160]
    if not query:
        return _err("Şarkı veya liste adı gerekli.")
    if action == "spotify_play":
        kind = str(args.get("kind") or "playlist")
        if kind not in _SPOTIFY_KINDS:
            return _err("Geçersiz çalma türü.")
        out = str(spotify.spotify_play(query, kind=kind, shuffle="true" if args.get("shuffle") else ""))
        return _err(out) if out.startswith("Hata") else {"ok": True, "message": out}
    out = str(spotify.spotify_queue(query))
    return _err(out) if out.startswith("Hata") else {"ok": True, "message": out}


def _act_cal_rem(action, args):
    if action in ("calendar_list", "calendar_add"):
        if not gmail.TOKEN_FILE.exists():
            return _err("Google hesabı bağlı değil.")
        with _quiet_gmail():
            if action == "calendar_list":
                days = _safe_int(args.get("days"), 1, 30, 7)
                out = str(gmail.google_events(str(days)))
                if out.startswith("Hata"):
                    return _err(out)
                events = [] if "etkinlik yok" in out else [ln.strip() for ln in out.splitlines() if ln.strip()]
                return {"ok": True, "data": {"events": events, "text": out, "days": days}}
            start = str(args.get("start") or "").strip()[:64]
            title = str(args.get("title") or "").strip()[:200]
            if not start or not title:
                return _err("Başlık ve başlangıç saati gerekli.")
            dur = _safe_int(args.get("duration"), 5, 720, 60)
            out = str(gmail.google_add_event(start, title, str(dur)))
            if out.startswith(("Hata", "Tarih anlaşılamadı")):
                return _err(out)
            return {"ok": True, "message": out}
    if action == "reminders_list":
        with contextlib.closing(reminders._db()) as db:
            rows = db.execute("SELECT id, due, text, repeat FROM reminders WHERE done=0 ORDER BY due").fetchall()
        items = [{"id": r[0], "due": r[1], "text": r[2], "repeat": r[3] or ""} for r in rows]
        return {"ok": True, "data": {"items": items}}
    if action == "reminder_add":
        when = str(args.get("when") or "").strip()[:64]
        text = str(args.get("text") or "").strip()[:300]
        repeat = str(args.get("repeat") or "").strip().lower()
        if not when or not text:
            return _err("Zaman ve hatırlatma metni gerekli.")
        out = str(reminders.set_reminder(when, text, repeat=repeat))
        return {"ok": True, "message": out} if out.startswith("Hatırlatıcı kuruldu") else _err(out)
    rid = _safe_int(args.get("id"), 1, 2 ** 31 - 1, None)
    if rid is None:
        return _err("Geçersiz hatırlatıcı numarası.")
    out = str(reminders.cancel_reminder(str(rid)))
    return {"ok": True, "message": out} if out.startswith(("İptal", "iptal", "Silin", "silin")) else _err(out, 404)


def _act_phone(action, args):
    if action == "phone_status":
        peer = bridge.STATE.get("peer")
        import ui
        connected = bool(peer and peer.addr() and bridge.STATE.get("secret")) or ui.phone_online()
        st = bridge.phone_do("status") if (connected and args.get("refresh")) else ""
        return {"ok": True, "data": {"connected": connected, "status": st}}
    if action == "phone_do":
        sub = str(args.get("sub") or "").strip()
        if sub not in _PHONE_SUBS:
            return _err("İzin verilmeyen telefon komutu.")
        out = str(bridge.phone_do(sub, str(args.get("arg") or "").strip()[:300]))
        if out.startswith(("Hata", "Telefon köprüsü", "Telefon bağlı değil", "Telefon cevap vermedi", "Bilinmeyen")):
            return _err(out)
        return {"ok": True, "message": out, "data": {"output": out}}
    times = str(args.get("times") or "").strip()[:64]
    label = str(args.get("label") or "Alarm").strip()[:80]
    if not times:
        return _err("Alarm saati gerekli.")
    with _quiet_gmail():
        out = str(gmail.set_phone_alarm(times, label))
    if out.startswith(("Hata", "Geçersiz", "Saat belirtilmedi")) or "anlaşılamadı" in out:
        return _err(out)
    return {"ok": True, "message": out}


def _act_phone_pair(action, args):
    """Telefon eşleştirme QR'ı (https://<tailscale>/?t=<anahtar>). Anahtar içerdiği için yalnız bu bilgisayardan."""
    import telefon
    import ui
    if ui.is_remote_request():
        return _err("Eşleştirme kodu yalnız bilgisayardaki FRIDAY penceresinde gösterilir.", 403)
    link = ui.remote_url()
    if not link:
        return {"ok": True, "message": "Uzaktan erişim kapalı: FRIDAY klasöründeki telefon_bagla.bat dosyasını çalıştırın.",
                "data": {"configured": False, "url": "", "svg": ""}}
    return {"ok": True, "data": {"configured": True, "url": link, "svg": telefon.qr_svg(link) or ""}}


def _act_answer(action, args):
    """"Aramaları FRIDAY cevaplasın" ana anahtarı (wacall): durum / aç-kapat / "Rahatsız Etme açıkken otomatik".
    Değişiklik telefona bekleyen yoklamayla hemen geçer (iki yönlü eşitleme)."""
    import wacall
    if action == "answer_set":
        if "on" in args:
            wacall.set_answer(bool(args.get("on")))
        if "dnd_auto" in args:
            wacall.set_dnd_auto(bool(args.get("dnd_auto")))
    st = wacall.answer_state()
    return {"ok": True, "message": wacall.answer_text(), "data": {**st, "phone_online": _phone_online()}}


def _phone_online():
    try:
        import ui
        return bool(ui.phone_online())
    except Exception:
        return False


def _act_callsetup(action, args):
    """WhatsApp aramaları tek tık kurulumu (callsetup.py): başlat / durum. Kurulum UAC onayı ve sürücü kurduğu için
    yalnız bu bilgisayardaki FRIDAY penceresinden başlatılır."""
    import callsetup
    if action == "call_setup_start":
        import ui
        if ui.is_remote_request():
            return _err("Arama kurulumu yalnız bilgisayardaki FRIDAY penceresinden başlatılır.", 403)
        started = callsetup.start()
        return {"ok": True, "message": "Kurulum başladı." if started else "Kurulum zaten sürüyor.",
                "data": callsetup.status()}
    return {"ok": True, "data": callsetup.status()}


def _act_remote_health(action, args):
    """Telefon bağlantısı sağlığı (Telefon sekmesindeki durum satırı). refresh=True hemen yeniden denetler."""
    import remote_health
    snap = remote_health.refresh() if args.get("refresh") else remote_health.snapshot()
    return {"ok": True, "data": snap}


def _act_pc(action, args):
    if action == "brightness_get":
        now = str(F._ps("(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness).CurrentBrightness") or "").strip()
        return {"ok": True, "data": {"level": int(now) if now.isdigit() else None}}
    if action == "brightness_set":
        level = _safe_int(args.get("level"), 0, 100, None)
        if level is None:
            return _err("Geçersiz parlaklık seviyesi.")
        F._ps(f"(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | "
              f"Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{{Timeout=1; Brightness={level}}}) | Out-Null")
        now = str(F._ps("(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness).CurrentBrightness") or "").strip()
        val = int(now) if now.isdigit() else level
        return {"ok": True, "message": f"Parlaklık %{val}", "data": {"level": val}}
    if action == "open_app":
        name = str(args.get("name") or "").strip()[:64]
        if not name:
            return _err("Uygulama adı gerekli.")
        app = F._find_app(name)
        if not app:
            return _err(f"Uygulama bulunamadı: {name}", 404)
        F.launch_app(app[1])
        return {"ok": True, "message": f"{app[0]} açılıyor."}
    if action == "clipboard_get":
        return {"ok": True, "data": {"text": str(F.get_clipboard())[:8000]}}
    if action == "take_photo":
        prev = getattr(PANELS, "on", False)
        PANELS.on = True
        try:
            out = str(F.take_photo(show=bool(args.get("show", True))))
        finally:
            PANELS.on = prev
        return _err(out, 500) if out.startswith("Hata") else {"ok": True, "message": out}
    if action == "camera_reset":
        w = F.LIVE.get("watcher") if isinstance(getattr(F, "LIVE", None), dict) else None
        if w is None or not hasattr(w, "reset_camera"):
            return _err("Kamera izleyicisi aktif değil.")
        w.reset_camera()
        return {"ok": True, "message": "Kamera sıfırlanıyor, birkaç saniye içinde yeniden bağlanacak."}
    if args.get("confirmed") is not True:
        return _err("Onay gerekli.")
    F.lock_workstation()
    return {"ok": True, "message": "Bilgisayar kilitleniyor."}


def _act_code(action, args):
    if action == "code_status":
        root = str(codews.STATE["root"]) if codews.STATE.get("root") else ""
        return {"ok": True, "data": {
            "root": root,
            "readonly": bool(codews.STATE.get("readonly")),
            "task": codews.code_task("") if root else "",
        }}
    if action == "code_open":
        path = str(args.get("path") or "").strip()[:300]
        if not path:
            return _err("Proje yolu gerekli.")
        out = str(codews.open_project(path))
        if not out.startswith("Proje:"):
            return _err(out)
        if codews.STATE.get("root"):
            try:
                F.UI_EMIT({"type": "telemetry", **ui_telemetry()})
            except Exception:
                pass
        return {"ok": True, "message": out, "data": {"root": str(codews.STATE.get("root") or "")}}
    if not codews.STATE.get("root"):
        return _err("Önce bir proje açın.")
    if action == "code_symbols":
        out = str(codews.code_symbols(str(args.get("path") or ""), str(args.get("query") or "")))
        return {"ok": True, "data": {"text": out}}
    if action == "code_git":
        sub = str(args.get("sub") or "status").strip()
        if sub not in _GIT_SUBS:
            return _err("Geçersiz git komutu.")
        out = str(codews.code_git(sub, str(args.get("arg") or "")))
        if out.startswith(("Hata", "Git hatası", "Bu projede .git", "Bu proje (FRIDAY", "Geçersiz", "Checkpoint alınamadı")):
            return _err(out)
        return {"ok": True, "message": out[:300], "data": {"text": out, "is_diff": "diff --git" in out or sub == "diff"}}
    out = str(codews.run_tests(str(args.get("cmd") or "")))
    if out.startswith("Hata"):
        return _err(out)
    return {"ok": True, "message": out[:300], "data": {"text": out}}


def _act_brain(action, args):
    if action == "brain_status":
        running = bool(F.llama_up()) if getattr(F, "BACKEND", "") == "llamacpp" else True
        model_file = getattr(F, "LLAMA_MODEL_FILE", None)
        mode = getattr(F, "PERF_MODE", "dengeli")
        prof = F.PERF_PROFILES.get(mode, {})
        return {"ok": True, "data": {
            "running": running,
            "mode": mode,
            "model": model_file.name if model_file else str(getattr(F, "MODEL", "")),
            "ctx": int(getattr(F, "CTX", 0) or 0) // 1024,
            "ram_pct": F.ram_percent() if hasattr(F, "ram_percent") else None,
            "auto_sleep": bool(getattr(F, "AUTO_SLEEP", True)),
            "unload_idle": prof.get("unload_idle", 0),
            "ram_limit": prof.get("ram_limit", 100),
            "profiles": {k: v["label"] for k, v in F.PERF_PROFILES.items()},
        }}
    if action == "auto_sleep_set":
        enabled = args.get("enabled")
        if not isinstance(enabled, bool):
            return _err("Geçersiz otomatik uyku değeri.")
        info = F.apply_auto_sleep(enabled, persist=True)
        try:
            F.UI_EMIT({"type": "telemetry", **ui_telemetry()})
        except Exception:
            pass
        msg = ("Otomatik beyin uykusu açıldı (RAM %94 üstünde 15+ dk boşta uyur)."
               if info["auto_sleep"] else "Otomatik beyin uykusu kapatıldı — sen uyutmadıkça beyin kapanmaz.")
        return {"ok": True, "message": msg, "data": info}
    if action == "brain_unload":
        if getattr(F, "BACKEND", "") != "llamacpp":
            return _err("Yalnızca yerel llama-server modunda desteklenir.")
        if F.TURN_LOCK.locked():
            return _err("FRIDAY şu an yanıt üretiyor, bitince tekrar deneyin.", 409)
        with F._BRAIN_LOCK:
            F.stop_brain()
        try:
            F.UI_EMIT({"type": "telemetry", **ui_telemetry()})
        except Exception:
            pass
        return {"ok": True,
                "message": "Beyin uyutuldu — RAM ve VRAM serbest bırakıldı. Mesaj yazınca otomatik uyanır.",
                "data": {"running": False, "ram_pct": F.ram_percent() if hasattr(F, "ram_percent") else None}}
    mode = str(args.get("mode") or "").strip().lower()
    if mode not in F.PERF_PROFILES:
        return _err("Geçersiz performans modu. Seçenekler: hafif, dengeli, zirve")
    if F.TURN_LOCK.locked():
        return _err("FRIDAY şu an yanıt üretiyor, bitince tekrar deneyin.", 409)
    info = F.apply_perf_mode(mode, persist=True)
    if getattr(F, "BACKEND", "") == "llamacpp" and F.llama_up():
        with F._BRAIN_LOCK:
            F.stop_brain()
    try:
        F.UI_EMIT({"type": "telemetry", **ui_telemetry()})
    except Exception:
        pass
    return {"ok": True,
            "message": f"Performans modu '{info['label']}' olarak ayarlandı (sonraki mesajda etkin).",
            "data": info}


def _act_effort(action, args):
    if action == "effort_get":
        return {
            "ok": True,
            "data": {
                "level": getattr(F, "EFFORT", "medium"),
                "code_mode": bool(getattr(F, "CODE_MODE", False)),
                "fast_low": bool(getattr(F, "FAST_LOW", False)),
                "levels": [
                    {
                        "id": k,
                        "label": v["label"],
                        "short": v["short"],
                        "desc": v["desc"],
                        "think_mode": v["think_mode"],
                    }
                    for k, v in F.EFFORT_PROFILES.items()
                ],
            },
        }
    if action == "fast_low_set":
        enabled = args.get("enabled")
        if not isinstance(enabled, bool):
            return _err("Geçersiz hızlı model değeri.")
        info = F.apply_fast_low(enabled, persist=True)
        lv = getattr(F, "EFFORT", "medium")
        prof = F.EFFORT_PROFILES.get(lv, {})
        try:
            F.UI_EMIT({"type": "effort", "level": lv, **prof,
                       "code_mode": bool(getattr(F, "CODE_MODE", False)),
                       "fast_low": info["fast_low"]})
            F.UI_EMIT({"type": "telemetry", **ui_telemetry()})
        except Exception:
            pass
        msg = ("Low modunda hızlı yerel model kullanılacak."
               if info["fast_low"] else "Low modunda varsayılan 35B beyin kullanılacak.")
        return {"ok": True, "message": msg, "data": info}
    if action == "code_mode_set":
        enabled = args.get("enabled")
        if not isinstance(enabled, bool):
            return _err("Geçersiz kod modu değeri.")
        info = F.apply_code_mode(enabled, persist=True)
        lv = getattr(F, "EFFORT", "medium")
        prof = F.EFFORT_PROFILES.get(lv, {})
        try:
            F.UI_EMIT({"type": "effort", "level": lv, **prof, "code_mode": info["code_mode"],
                       "fast_low": bool(getattr(F, "FAST_LOW", False))})
            F.UI_EMIT({"type": "telemetry", **ui_telemetry()})
        except Exception:
            pass
        msg = ("Kod modu açıldı — proje ve test araçları etkin."
               if info["code_mode"] else "Kod modu kapatıldı — günlük sohbet hızlandırıldı.")
        return {"ok": True, "message": msg, "data": info}
    level = str(args.get("level") or "").strip().lower()
    if level not in F.EFFORT_PROFILES:
        return _err("Geçersiz düşünme seviyesi. Seçenekler: low, medium, high, xhigh, ultra")
    info = F.apply_effort(level, persist=True)
    info = {**info, "code_mode": bool(getattr(F, "CODE_MODE", False)),
            "fast_low": bool(getattr(F, "FAST_LOW", False))}
    try:
        F.UI_EMIT({"type": "effort", **info})
        F.UI_EMIT({"type": "telemetry", **ui_telemetry()})
    except Exception:
        pass
    return {"ok": True, "message": f"Düşünme seviyesi '{info['label']}' olarak ayarlandı.", "data": info}


def _act_claude(action, args):
    """İstek nereye gitsin: FRIDAY (yerel model) / Claude (sahibin kendi Claude Code'u). Açma/kapama yalnız bu
    bilgisayardan yapılır; telefondan yalnız açık bağlantı seçilebilir."""
    if action == "claude_status":
        return {"ok": True, "data": claudebrain.state()}
    try:
        if action == "claude_enable":
            ui = sys.modules.get("ui")
            if ui is not None and ui.is_remote_request():
                return _err("Claude bağlantısı yalnız bilgisayardaki FRIDAY ekranından açılıp kapatılabilir.", 403)
            on = args.get("enabled")
            if not isinstance(on, bool):
                return _err("Geçersiz istek.")
            claudebrain.set_enabled(on, paid_ok=args.get("paid_ok") is True)
            if on:
                claudebrain.set_route("claude")
            msg = "Claude bağlantısı açıldı." if on else "Claude bağlantısı kapatıldı; istekler FRIDAY'e gider."
        else:
            claudebrain.set_route(args.get("route"))
            msg = "İstekler Claude'a gidecek." if claudebrain.route() == "claude" else "İstekler FRIDAY'e gidecek."
    except claudebrain.ClaudeError as e:
        return {**_err(e, 409), "code": e.code}
    except ValueError as e:
        return _err(e)
    F.UI_EMIT({"type": "brain_route", **claudebrain.state()})
    return {"ok": True, "message": msg, "data": claudebrain.state()}


def _live_session():
    live = getattr(F, "LIVE", None)
    return live.get("session") if isinstance(live, dict) else None


def _act_chats(action, args):
    if action == "chat_list":
        query = str(args.get("query") or "").strip()[:120]
        limit = _safe_int(args.get("limit"), 1, 100, 50)
        with F.DB_LOCK:
            items = F.history.list_chats(F.DB, query=query, limit=limit)
        return {"ok": True, "data": {"items": items, "active_id": getattr(_live_session(), "chat_id", None)}}
    if action == "chat_new":
        sess = _live_session()
        if sess is None:
            return _err("Oturum henüz hazır değil.", 503)
        if not F.TURN_LOCK.acquire(blocking=False):
            return _err("FRIDAY şu an yanıt üretiyor, bitince yeni sohbet açabilirsiniz.", 409)
        try:
            sess.new_chat()
        finally:
            F.TURN_LOCK.release()
        return {"ok": True, "message": "Yeni sohbet başlatıldı.", "data": {"id": None, "title": ""}}
    if action == "chat_resume":
        cid = str(args.get("id") or "").strip()[:64]
        if not cid:
            return _err("Sohbet kimliği gerekli.")
        sess = _live_session()
        if sess is None:
            return _err("Oturum henüz hazır değil.", 503)
        if not F.TURN_LOCK.acquire(blocking=False):
            return _err("FRIDAY şu an yanıt üretiyor, bitince sohbet değiştirilebilir.", 409)
        try:
            data = sess.resume_chat(cid)
        finally:
            F.TURN_LOCK.release()
        if data is None:
            return _err("Sohbet bulunamadı.", 404)
        return {
            "ok": True,
            "message": f"Sohbet yüklendi: {data['title']}",
            "data": {"id": data["id"], "title": data["title"], "count": len(data["messages"])},
        }
    if action == "chat_rename":
        cid = str(args.get("id") or "").strip()[:64]
        title = " ".join(str(args.get("title") or "").split())[:100]
        if not cid or not title:
            return _err("Sohbet kimliği ve yeni ad gerekli.")
        with F.DB_LOCK:
            ok = F.history.rename_chat(F.DB, cid, title)
        if not ok:
            return _err("Sohbet bulunamadı.", 404)
        sess = _live_session()
        if sess and getattr(sess, "chat_id", None) == cid:
            sess.chat_title = title
            try:
                hook = getattr(F, "UI_SET_CHAT", None)
                if hook is not None:
                    hook(cid, title)
                else:
                    F.UI_EMIT({"type": "chat", "id": cid, "title": title})
            except Exception:
                pass
        return {"ok": True, "message": "Sohbet adı güncellendi.", "data": {"id": cid, "title": title}}
    cid = str(args.get("id") or "").strip()[:64]
    if not cid:
        return _err("Sohbet kimliği gerekli.")
    sess = _live_session()
    if sess and getattr(sess, "chat_id", None) == cid:
        if not F.TURN_LOCK.acquire(blocking=False):
            return _err("FRIDAY şu an yanıt üretiyor, bitince sohbet silinebilir.", 409)
        try:
            sess.new_chat()
        finally:
            F.TURN_LOCK.release()
    with F.DB_LOCK:
        ok = F.history.delete_chat(F.DB, cid)
    if not ok:
        return _err("Sohbet bulunamadı.", 404)
    return {"ok": True, "message": "Sohbet silindi.", "data": {"id": cid}}


_UPLOAD_IMG_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_UPLOAD_AUDIO_EXTS = frozenset({".mp3", ".wav", ".m4a", ".ogg", ".flac", ".webm"})
_UPLOAD_DOC_EXTS = frozenset({
    ".pdf", ".docx", ".xlsx", ".csv", ".txt", ".md", ".py", ".json",
    ".js", ".ts", ".html", ".xml", ".log", ".tsv", ".yaml", ".yml",
})


def ui_upload(name: str, mime: str, raw_bytes: bytes) -> dict:
    """Sürükle-bırak yüklenen görsel, ses veya belgeyi doğrular, uploads/ altına yazar ve uygun işleyiciye aktarır."""
    base = Path(str(name or "").strip()).name
    if not base:
        return _err("Geçersiz dosya adı.")
    if base.lower().startswith(".env") or docs._is_secret(Path(base)):
        return _err("Güvenlik: gizli anahtar/token dosyaları yüklenmez.")
    clean = re.sub(r"[^a-zA-Z0-9._\-\u00c0-\u024f\u0400-\u04ff ]+", "_", base).strip(" .")[:100]
    if not clean:
        return _err("Geçersiz dosya adı.")
    if clean.lower().startswith(".env") or docs._is_secret(Path(clean)):
        return _err("Güvenlik: gizli anahtar/token dosyaları yüklenmez.")
    ext = Path(clean).suffix.lower()
    if ext not in _UPLOAD_IMG_EXTS and ext not in _UPLOAD_DOC_EXTS and ext not in _UPLOAD_AUDIO_EXTS:
        return _err(f"Desteklenmeyen dosya türü: {ext or clean}")

    rag.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    saved = rag.UPLOADS_DIR / f"{secrets.token_hex(4)}_{clean}"
    saved.write_bytes(raw_bytes)

    if ext in _UPLOAD_IMG_EXTS:
        try:
            from PIL import Image
            with Image.open(saved) as img:
                img.load()
                prev = getattr(PANELS, "on", False)
                PANELS.on = True
                try:
                    ui_image(img, clean)
                finally:
                    PANELS.on = prev
        except Exception as e:
            saved.unlink(missing_ok=True)
            return _err(f"Görsel okunamadı: {e}")
        workflows.record_audit("upload", "image_uploaded", clean, f"Görsel yüklendi ({len(raw_bytes)} B)", actor="owner")
        return {
            "ok": True,
            "message": f"Görsel yüklendi: {clean}",
            "data": {"kind": "image", "name": clean, "path": str(saved), "size": len(raw_bytes)},
        }

    if ext in _UPLOAD_AUDIO_EXTS:
        try:
            res = automation.transcribe_audio_file(str(saved), title=clean)
        except Exception as e:
            saved.unlink(missing_ok=True)
            return _err(f"Ses dökümü çıkarılamadı: {e}")
        return {
            "ok": True,
            "message": f"Ses dökümü çıkarıldı ve bilgi bankasına eklendi: {clean}",
            "data": {"kind": "audio", "name": clean, "path": str(saved), "size": len(raw_bytes), **res},
        }

    try:
        info = rag.index_file(str(saved), title=clean, workspace=skills.get_active_workspace())
    except Exception as e:
        saved.unlink(missing_ok=True)
        return _err(f"Belge işlenemedi: {e}")
    workflows.record_audit("rag", "doc_indexed", info["doc_id"],
                           f"{clean} ({info['chunks']} parça) indekslendi", actor="owner")
    return {
        "ok": True,
        "message": f"Belge bilgi bankasına eklendi: {clean} ({info['chunks']} parça)",
        "data": {"kind": "doc", "name": clean, "path": str(saved), "size": len(raw_bytes), **info},
    }


def _act_mcp(action, args):
    if action == "mcp_list":
        return {"ok": True, "data": {"items": mcpclient.MANAGER.list_servers()}}
    if action == "mcp_reload":
        items = mcpclient.MANAGER.reload()
        mcpclient.MANAGER.sync_to_friday(F)
        workflows.record_audit("mcp", "reloaded", "", f"{len(items)} MCP sunucusu yenilendi", actor="owner")
        return {"ok": True, "message": "MCP sunucuları yenilendi.", "data": {"items": items}}
    if action == "mcp_add":
        name = str(args.get("name") or "").strip()[:48]
        transport = str(args.get("transport") or "stdio").strip().lower()
        command = str(args.get("command") or "").strip()[:260]
        raw_args = args.get("args")
        if isinstance(raw_args, str):
            try:
                parsed = shlex.split(raw_args, posix=os.name != "nt")
                arg_list = [
                    (x[1:-1] if len(x) >= 2 and x[0] == x[-1] and x[0] in ('"', "'") else x)
                    for x in parsed
                ]
                arg_list = [x for x in arg_list if x]
            except ValueError:
                arg_list = [x for x in raw_args.split() if x]
        elif isinstance(raw_args, list):
            arg_list = [str(x) for x in raw_args[:20]]
        else:
            arg_list = []
        url = str(args.get("url") or "").strip()[:300]
        trust = str(args.get("trust") or "ask").strip().lower()
        try:
            item = mcpclient.MANAGER.add_server(name, transport=transport, command=command,
                                                args=arg_list, url=url, trust=trust, enabled=True)
        except ValueError as e:
            return _err(e)
        mcpclient.MANAGER.sync_to_friday(F)
        workflows.record_audit("mcp", "added", item["name"],
                               f"MCP eklendi: {item['name']} ({item['tool_count']} araç)", actor="owner")
        return {"ok": True, "message": f"MCP eklendi: {item['name']} ({item['tool_count']} araç).", "data": item}
    name = str(args.get("name") or "").strip()[:48]
    if not name:
        return _err("MCP sunucu adı gerekli.")
    if action == "mcp_toggle":
        item = mcpclient.MANAGER.toggle_server(name, bool(args.get("enabled")))
        if item is None:
            return _err("MCP sunucusu bulunamadı.", 404)
        mcpclient.MANAGER.sync_to_friday(F)
        workflows.record_audit("mcp", "toggled", name, f"Durum: {'açık' if item['enabled'] else 'kapalı'}", actor="owner")
        return {"ok": True, "message": f"{name} {'açıldı' if item['enabled'] else 'kapatıldı'}.", "data": item}
    ok = mcpclient.MANAGER.remove_server(name)
    if not ok:
        return _err("MCP sunucusu bulunamadı.", 404)
    mcpclient.MANAGER.sync_to_friday(F)
    workflows.record_audit("mcp", "removed", name, f"MCP silindi: {name}", actor="owner")
    return {"ok": True, "message": f"MCP silindi: {name}", "data": {"name": name}}


def _act_rag(action, args):
    if action == "rag_list":
        ws = str(args.get("workspace") or "").strip() or skills.get_active_workspace()
        return {"ok": True, "data": {"items": rag.list_docs(_safe_int(args.get("limit"), 1, 100, 50), workspace=ws)}}
    if action == "rag_search":
        q = str(args.get("query") or "").strip()[:200]
        if not q:
            return _err("Arama sorgusu gerekli.")
        ws = str(args.get("workspace") or "").strip() or skills.get_active_workspace()
        hits = rag.search(q, top_k=_safe_int(args.get("top_k"), 1, 12, 5), workspace=ws)
        return {"ok": True, "data": {"items": hits, "query": q}}
    doc_id = str(args.get("id") or "").strip()[:40]
    if not doc_id:
        return _err("Belge kimliği gerekli.")
    if not rag.delete_doc(doc_id):
        return _err("Belge bulunamadı.", 404)
    workflows.record_audit("rag", "doc_deleted", doc_id, "Belge silindi", actor="owner")
    return {"ok": True, "message": "Belge silindi.", "data": {"id": doc_id}}


def _wf_action_result(res):
    ok = bool(res.get("ok"))
    out = {"ok": ok, "message": res.get("message", ""), "data": res}
    if not ok:
        out["error"] = res.get("message") or "İşlem reddedildi."
    return out


def _act_workflow(action, args):
    if action == "invoice_list":
        return {"ok": True, "data": {"items": workflows.list_invoices_data(
            status=str(args.get("status") or ""), limit=_safe_int(args.get("limit"), 1, 100, 30))}}
    if action == "invoice_draft":
        try:
            inv = workflows.draft_invoice_data(
                customer=args.get("customer", ""),
                tax_id=args.get("tax_id", ""),
                items=args.get("items", []),
                vat_rate=args.get("vat_rate", 20),
                currency=args.get("currency", "TRY"),
                source_ref=args.get("source_ref", "hud"),
            )
        except ValueError as e:
            return _err(e)
        return {"ok": True, "message": f"Fatura taslağı oluşturuldu: {inv['total']} {inv['currency']}", "data": inv}
    if action == "invoice_approve":
        did = str(args.get("id") or "").strip()[:40]
        if not did:
            return _err("Fatura taslak kimliği gerekli.")
        prev_active = getattr(F.UI_THREAD, "active", False)
        F.UI_THREAD.active = True
        try:
            res = workflows.approve_invoice_data(did)
        except ValueError as e:
            return _err(e)
        finally:
            F.UI_THREAD.active = prev_active
        return _wf_action_result(res)
    if action == "invoice_cancel":
        did = str(args.get("id") or "").strip()[:40]
        if not workflows.cancel_invoice_data(did):
            return _err("Taslak bulunamadı veya zaten işlenmiş.", 404)
        return {"ok": True, "message": "Fatura taslağı iptal edildi.", "data": {"id": did}}
    if action == "workflow_list":
        return {"ok": True, "data": {"items": workflows.list_workflows_data(_safe_int(args.get("limit"), 1, 100, 50))}}
    if action == "workflow_create":
        try:
            wf = workflows.create_workflow_data(
                name=args.get("name", ""),
                steps=args.get("steps", []),
                description=args.get("description", ""),
                schedule=args.get("schedule", ""),
                require_approval=args.get("require_approval", True) is not False,
            )
        except ValueError as e:
            return _err(e)
        return {"ok": True, "message": f"İş akışı kaydedildi: {wf['name']}", "data": wf}
    if action == "workflow_toggle":
        wid = str(args.get("id") or "").strip()[:40]
        if not workflows.toggle_workflow_data(wid, bool(args.get("enabled"))):
            return _err("İş akışı bulunamadı.", 404)
        return {"ok": True, "message": "İş akışı güncellendi.", "data": {"id": wid}}
    if action == "workflow_delete":
        wid = str(args.get("id") or "").strip()[:40]
        if not workflows.delete_workflow_data(wid):
            return _err("İş akışı bulunamadı.", 404)
        return {"ok": True, "message": "İş akışı silindi.", "data": {"id": wid}}
    if action == "workflow_run":
        wid = str(args.get("id") or "").strip()[:80]
        prev_active = getattr(F.UI_THREAD, "active", False)
        F.UI_THREAD.active = True
        try:
            res = workflows.run_workflow_data(wid)
        except ValueError as e:
            return _err(e)
        finally:
            F.UI_THREAD.active = prev_active
        return _wf_action_result(res)
    return {"ok": True, "data": {"items": workflows.recent_audit(
        limit=_safe_int(args.get("limit"), 1, 200, 30),
        category=str(args.get("category") or "").strip()[:32],
    )}}


def _act_os_v3(action, args):
    if action == "workspace_list":
        return {"ok": True, "data": skills.list_workspaces()}
    if action == "workspace_set":
        ws = skills.set_active_workspace(str(args.get("name") or "genel"))
        return {"ok": True, "message": f"Çalışma alanı: {ws}", "data": {"active": ws, **skills.list_workspaces()}}
    if action == "skill_list":
        ws = str(args.get("workspace") or "").strip()[:32]
        return {"ok": True, "data": {"items": skills.list_skills_data(workspace=ws)}}
    if action == "skill_save":
        try:
            item = skills.save_skill_data(
                slug=str(args.get("slug") or "").strip(),
                title=str(args.get("title") or "").strip(),
                instructions=str(args.get("instructions") or ""),
                triggers=str(args.get("triggers") or ""),
                workspace=str(args.get("workspace") or ""),
            )
        except ValueError as e:
            return _err(e)
        return {"ok": True, "message": f"Yetenek kaydedildi: {item.get('slug', '')}", "data": item}
    if action == "soul_get":
        return {"ok": True, "data": {"text": skills.read_soul(4000)}}
    if action == "soul_save":
        res = skills.write_soul(str(args.get("text") or ""))
        return {"ok": True, "message": "SOUL.md güncellendi.", "data": {"text": res}}
    if action == "watch_list":
        return {"ok": True, "data": {"items": automation.list_watch_rules()}}
    if action == "watch_add":
        try:
            rule = automation.add_watch_rule(
                str(args.get("folder") or "").strip(),
                mode=str(args.get("mode") or "rag_index").strip() or "rag_index",
                workspace=str(args.get("workspace") or "genel").strip() or "genel",
            )
        except ValueError as e:
            return _err(e)
        return {"ok": True, "message": f"Klasör izleyici eklendi: {rule.get('folder', '')}", "data": rule}
    if action == "watch_remove":
        rid = str(args.get("id") or "").strip()[:48]
        if not rid:
            return _err("İzleme kuralı kimliği gerekli.")
        if not automation.remove_watch_rule(rid):
            return _err("İzleme kuralı bulunamadı.", 404)
        return {"ok": True, "message": "İzleme kuralı silindi.", "data": {"removed": True, "id": rid}}
    if action == "watch_scan_now":
        items = automation.scan_watch_rules_once(str(args.get("id") or "").strip()[:48])
        return {"ok": True, "message": f"{len(items)} dosya işlendi.", "data": {"items": items}}
    if action == "snapshot_list":
        return {"ok": True, "data": {"items": automation.list_snapshots(_safe_int(args.get("limit"), 1, 100, 30))}}
    if action == "snapshot_restore":
        sid = str(args.get("id") or "").strip()[:48]
        if not sid:
            return _err("Snapshot kimliği gerekli.")
        try:
            res = automation.restore_snapshot(sid)
        except (ValueError, FileNotFoundError) as e:
            return _err(e, 404)
        return {"ok": True, "message": f"Dosya geri yüklendi: {res.get('orig_path', sid)}", "data": res}
    if action == "telegram_status":
        return {"ok": True, "data": channels.telegram_status()}
    if action == "telegram_save":
        try:
            channels.save_telegram_config(
                bot_token=str(args.get("bot_token") or "").strip(),
                owner_chat_id=str(args.get("owner_chat_id") or "").strip(),
                enabled=bool(args.get("enabled", True)),
            )
        except ValueError as e:
            return _err(e)
        return {"ok": True, "message": "Telegram ayarları kaydedildi.", "data": channels.telegram_status()}
    if action == "briefing_now":
        return {"ok": True, "data": {"text": channels.build_daily_briefing()}}
    if action == "roi_summary":
        return {"ok": True, "data": automation.roi_summary()}
    res = automation.export_invoices_csv(status=str(args.get("status") or "approved").strip() or "approved")
    return {"ok": True, "message": f"Muhasebe CSV dışa aktarıldı ({res.get('count', 0)} kayıt).", "data": res}


def _act_mind(action, args):
    if action == "mind_state":
        return {"ok": True, "data": mind.state_snapshot()}
    if action == "mind_think_now":
        lock = getattr(F, "TURN_LOCK", None)
        if lock is not None and lock.locked():
            return _err("FRIDAY şu an yanıt üretiyor, bitince deneyin.", 409)
        try:
            res = mind.run_cognitive_cycle(topic=str(args.get("topic") or "").strip(), force=True)
        except idle.Yield:
            return _err("FRIDAY şu an meşgul, biraz sonra tekrar deneyin.", 409)
        ok = bool(res.get("ok", True))
        out = {
            "ok": ok,
            "message": res.get("summary", "Düşünme turu tamamlandı."),
            "data": res,
            "state": mind.state_snapshot(),
        }
        if not ok:
            out["error"] = res.get("error") or out["message"] or "Düşünme turu tamamlanamadı."
        return out
    if action == "mind_focus_add":
        try:
            t = mind.add_focus_thread(
                args.get("topic", ""),
                priority=_safe_int(args.get("priority"), 1, 5, 3),
            )
        except ValueError as e:
            return _err(e)
        return {
            "ok": True,
            "message": "Düşünme konusu eklendi: " + str(t.get("topic", "")),
            "data": mind.state_snapshot(),
        }
    if action == "mind_thread_dismiss":
        ok = mind.dismiss_thread(str(args.get("id") or ""))
        if not ok:
            return _err("Konu bulunamadı.", 404)
        return {"ok": True, "data": mind.state_snapshot()}
    res = mind.resolve_action(str(args.get("id") or ""), approve=bool(args.get("approve")))
    ok = bool(res.get("ok"))
    return {
        "ok": ok,
        "message": res.get("message", ""),
        "error": "" if ok else res.get("message", "İşlem başarısız"),
        "data": res,
        "state": mind.state_snapshot(),
    }


_ACTION_ROUTES = {
    **{k: _act_media for k in ("media", "pc_volume_get", "pc_volume_set", "spotify_now",
                               "spotify_playlists", "spotify_play", "spotify_queue")},
    **{k: _act_cal_rem for k in ("calendar_list", "calendar_add", "reminders_list",
                                 "reminder_add", "reminder_cancel")},
    **{k: _act_phone for k in ("phone_status", "phone_do", "phone_alarm")},
    "phone_pair": _act_phone_pair,
    "remote_health": _act_remote_health,
    **{k: _act_callsetup for k in ("call_setup_start", "call_setup_status")},
    **{k: _act_answer for k in ("answer_get", "answer_set")},
    **{k: _act_pc for k in ("brightness_get", "brightness_set", "open_app",
                            "clipboard_get", "take_photo", "camera_reset", "lock_pc")},
    **{k: _act_code for k in ("code_status", "code_open", "code_symbols", "code_git", "code_tests")},
    **{k: _act_brain for k in ("brain_status", "brain_unload", "perf_mode", "auto_sleep_set")},
    **{k: _act_effort for k in ("effort_get", "effort_set", "code_mode_set", "fast_low_set")},
    **{k: _act_claude for k in ("claude_status", "claude_enable", "claude_route")},
    **{k: _act_chats for k in ("chat_list", "chat_new", "chat_resume", "chat_rename", "chat_delete")},
    **{k: _act_mcp for k in ("mcp_list", "mcp_add", "mcp_toggle", "mcp_remove", "mcp_reload")},
    **{k: _act_rag for k in ("rag_list", "rag_search", "rag_delete")},
    **{k: _act_workflow for k in ("invoice_list", "invoice_draft", "invoice_approve", "invoice_cancel",
                                  "workflow_list", "workflow_create", "workflow_toggle", "workflow_run",
                                  "workflow_delete", "audit_recent")},
    **{k: _act_os_v3 for k in ("workspace_list", "workspace_set", "skill_list", "skill_save",
                               "soul_get", "soul_save", "watch_list", "watch_add", "watch_remove",
                               "watch_scan_now", "snapshot_list", "snapshot_restore",
                               "telegram_status", "telegram_save", "briefing_now",
                               "roi_summary", "export_accounting_csv")},
    **{k: _act_mind for k in ("mind_state", "mind_think_now", "mind_focus_add",
                              "mind_thread_dismiss", "mind_action_resolve")},
}


def ui_action(action: str, args: dict | None = None) -> dict:
    """İzin listesindeki etkileşimli HUD işlemini çalıştırır ve yapılandırılmış JSON uyumlu sözlük döndürür."""
    act = str(action or "").strip()
    a = args if isinstance(args, dict) else {}
    try:
        if act == "mail_list":
            return _mail_list(str(a.get("query") or "is:unread").strip()[:200], _safe_int(a.get("count"), 1, 20, 12))
        if act == "mail_open":
            return _mail_open(str(a.get("id") or ""))
        handler = _ACTION_ROUTES.get(act)
        if handler is None:
            return _err("Bilinmeyen işlem.")
        return handler(act, a)
    except Exception as e:
        return _err(str(e)[:200], 500)
