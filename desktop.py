"""FRIDAY masaüstü kontrolü: pencereleri okuma, tıklama, yazma, kısayol (Windows UI Automation).

Acil durdurma: fareyi ekranın sol üst köşesine götür, sonraki her hareket iptal edilir.
"""
import time

import pyautogui
import pyperclip


def Desktop(*args, **kwargs):
    """pywinauto (comtypes) ilk pencere işleminde yüklenir: FRIDAY açılışını yavaşlatmasın."""
    from pywinauto import Desktop as _Desktop
    return _Desktop(*args, **kwargs)


pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.15
MAX_CONTROLS = 120   # büyük pencerelerde (ör. Chrome) listeyi sınırla, model bağlamı dolmasın
_last_controls = {}  # read_window'un verdiği numara -> kontrol


class Stopped(Exception):
    pass


def _check_stop():
    x, y = pyautogui.position()
    if x <= 2 and y <= 2:
        raise Stopped("Acil durdurma: fare sol üst köşede.")


def _show(action):
    print(f"  [masaüstü] {action}")


def _find_window(title):
    """Başlığında `title` geçen ilk görünür pencere."""
    for w in Desktop(backend="uia").windows(visible_only=True):
        if title.lower() in (w.window_text() or "").lower():
            return w
    raise LookupError(f"'{title}' başlıklı pencere bulunamadı. list_windows ile bak.")


INPUT_TOOLS = {"click", "type_text", "press_keys", "focus_window"}


def _safe(fn):
    def wrapper(*args, **kwargs):
        try:
            if fn.__name__ in INPUT_TOOLS:
                _check_stop()
            return fn(*args, **kwargs)
        except Stopped as e:
            return str(e)
        except Exception as e:
            return f"Hata: {e}"
    wrapper.__name__ = fn.__name__
    return wrapper


@_safe
def list_windows() -> str:
    _show("pencereler listeleniyor")
    titles = [w.window_text() for w in Desktop(backend="uia").windows(visible_only=True)]
    return "\n".join(f"- {t}" for t in titles if t.strip()) or "Açık pencere yok."


@_safe
def read_window(title: str) -> str:
    """Penceredeki düğme, menü, yazı alanı gibi öğeleri numaralı listeler."""
    w = _find_window(title)
    _show(f"pencere okunuyor: {w.window_text()}")
    _last_controls.clear()
    lines = []
    for c in w.descendants():
        name = (c.window_text() or "").strip()
        kind = c.element_info.control_type
        if not name or kind in ("Pane", "Group", "Custom", "Image", "Text") and len(name) > 80:
            continue
        n = len(_last_controls) + 1
        _last_controls[n] = c
        lines.append(f"{n}. [{kind}] {name[:80]}")
        if n >= MAX_CONTROLS:
            lines.append(f"... (ilk {MAX_CONTROLS} öğe gösterildi)")
            break
    return f"Pencere: {w.window_text()}\n" + ("\n".join(lines) or "Okunabilir öğe yok.")


@_safe
def click(target: str) -> str:
    """read_window listesindeki numara ya da öğe adıyla tıklar."""
    if target.strip().isdigit() and int(target) in _last_controls:
        c = _last_controls[int(target)]
    else:
        matches = [c for c in _last_controls.values() if target.lower() in (c.window_text() or "").lower()]
        if not matches:
            return f"'{target}' bulunamadı. Önce read_window ile pencereyi oku."
        c = matches[0]
    _show(f"tıklanıyor: {c.window_text()}")
    c.click_input()
    time.sleep(0.5)
    return f"Tıklandı: {c.window_text()}"


@_safe
def focus_window(title: str) -> str:
    w = _find_window(title)
    _show(f"öne getiriliyor: {w.window_text()}")
    w.set_focus()
    return f"Öne getirildi: {w.window_text()}"


@_safe
def type_text(text: str) -> str:
    """Aktif alana yazar. Türkçe karakterler için pano üzerinden yapıştırır, sonra panoyu geri yükler."""
    _show(f"yazılıyor: {text[:60]}")
    old = pyperclip.paste()
    pyperclip.copy(text)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.2)
    pyperclip.copy(old)
    return "Yazıldı."


@_safe
def press_keys(keys: str) -> str:
    """Kısayol: 'ctrl+s', 'enter', 'alt+f4', 'win+d' gibi."""
    _show(f"tuş: {keys}")
    pyautogui.hotkey(*[k.strip() for k in keys.lower().split("+")])
    return f"Basıldı: {keys}"


MEDIA_KEYS = {"next": "nexttrack", "previous": "prevtrack", "playpause": "playpause",
              "volume_up": "volumeup", "volume_down": "volumedown", "mute": "volumemute"}


def _spotify_title():
    """Spotify masaüstü uygulaması çalarken pencere başlığı 'Sanatçı - Şarkı' olur."""
    import ctypes
    import subprocess
    try:  # PowerShell takılırsa (WMI/profil) arayüzün şarkı çipi ve medya tuşları sonsuza dek beklemesin
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                              "(Get-Process Spotify -ErrorAction SilentlyContinue | "
                              "Where-Object MainWindowTitle).MainWindowTitle"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    return (out or "").strip()


@_safe
def now_playing() -> str:
    title = _spotify_title()
    if not title:
        return "Spotify masaüstü uygulaması açık değil (ya da penceresi yok)."
    if title.lower().startswith("spotify"):
        return f"Spotify açık ama şu an çalmıyor (duraklatılmış). Başlık: {title}"
    return f"Şu an çalan: {title}"


def _spotify_remote(action):
    """Şarkı geç/geri/durdur-devam'ı Spotify hesabı üzerinden, çalan cihaz neyse (TV, telefon, PC) orada yapar.
    Hesap bağlı değilse, çalan cihaz yoksa ya da API hata verirse None: medya tuşuna düşülür."""
    if action not in ("next", "previous", "playpause"):
        return None
    try:
        import spotify
        if not spotify.TOKEN_FILE.exists():
            return None
        player = spotify._api("GET", "/me/player") or {}
        device = player.get("device") or {}
        if not device.get("id"):
            return None
        name = device.get("name") or "Spotify"
        before = (player.get("item") or {}).get("name") or ""
        if action == "playpause":
            spotify._api("PUT", "/me/player/pause" if player.get("is_playing") else "/me/player/play",
                         device_id=device["id"])
            return f"{name}: {'duraklatıldı' if player.get('is_playing') else 'devam ediyor'}"
        spotify._api("POST", f"/me/player/{action}", device_id=device["id"])
        after = before
        for _ in range(8):  # değişikliği doğrula: "geçtim" demeden önce şarkı gerçekten değişti mi
            time.sleep(0.4)
            after = ((spotify._api("GET", "/me/player/currently-playing") or {}).get("item") or {}).get("name") or ""
            if after and after != before:
                break
        if after == before:
            return f"Hata: {name} cihazına komut gönderildi ama şarkı değişmedi (hâlâ: {before or '-'})."
        return f"{name} cihazında: Önce: {before or '-'} | Şimdi: {after}"
    except Exception:
        return None


@_safe
def media(action: str) -> str:
    """Medya tuşları; Spotify, YouTube vb. hangi pencerede olursa olsun çalışır."""
    key = MEDIA_KEYS.get(action)
    if not key:
        return f"Geçersiz işlem. Seçenekler: {', '.join(MEDIA_KEYS)}"
    remote = _spotify_remote(action)  # Spotify başka cihazda (TV, telefon) çalıyorsa medya tuşu oraya ulaşmaz
    if remote:
        return remote
    before = _spotify_title()
    _show(f"medya: {action}")
    pyautogui.press(key)
    if action in ("next", "previous", "playpause"):
        time.sleep(1.5)
        after = _spotify_title()
        if before or after:
            return f"Önce: {before or '-'} | Şimdi: {after or '-'}"
    return f"Medya tuşu basıldı: {action}"


@_safe
def set_volume(level: str) -> str:
    """Bilgisayarın ana ses seviyesini 0-100 arası tam bir değere ayarlar ve gerçek seviyeyi geri okur."""
    from pycaw.pycaw import AudioUtilities
    vol = AudioUtilities.GetSpeakers().EndpointVolume
    level = max(0, min(100, int(float(str(level).strip(" %")))))
    _show(f"ses: {level}")
    vol.SetMute(0, None)
    vol.SetMasterVolumeLevelScalar(level / 100, None)
    return f"Ses seviyesi şimdi %{round(vol.GetMasterVolumeLevelScalar() * 100)}"


TOOLS = {f.__name__: f for f in (list_windows, read_window, click, focus_window, type_text, press_keys,
                                 media, now_playing, set_volume)}


def _spec(name, desc, **params):
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": {p: {"type": "string", "description": d} for p, d in params.items()},
        "required": list(params)}}}


TOOL_SPECS = [
    _spec("list_windows", "Açık pencerelerin SADECE başlıklarını listeler. Pencerenin içini (sekmeler, düğmeler) "
                          "görmek için ardından mutlaka read_window çağır"),
    _spec("read_window", "Bir penceredeki düğme/menü/yazı alanlarını numaralı listele", title="Pencere başlığından bir parça"),
    _spec("click", "read_window listesindeki bir öğeye tıkla", target="Öğe numarası veya adı"),
    _spec("focus_window", "Bir pencereyi öne getir", title="Pencere başlığından bir parça"),
    _spec("type_text", "Aktif yazı alanına metin yaz", text="Yazılacak metin"),
    _spec("press_keys", "Klavye kısayolu bas", keys="Örn: ctrl+s, enter, alt+f4, win+d"),
    _spec("media", "Müzik/video kontrolü (Spotify, YouTube...). Şarkı değiştirmek için BUNU kullan, press_keys değil",
          action="next | previous | playpause | volume_up | volume_down | mute"),
    _spec("now_playing", "Spotify'da şu an çalan şarkıyı söyler"),
    _spec("set_volume", "Bilgisayarın ses seviyesini tam bir değere ayarla (ör. 'sesi 70 yap')", level="0-100"),
]
