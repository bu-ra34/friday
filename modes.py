"""Çalışma modları: tek cümleyle çalışma ortamını hazırlar. "kodlama modu", "odak modu 25 dakika", "oyun modu",
"toplantı modu", "mola modu"; "modu kapat" önceki ses seviyesine döner.

Her mod şunları yapabilir: uygulama açmak, web adresi açmak, ses seviyesini ayarlamak, Spotify'da müzik başlatmak ya
da müziği durdurmak ve süre verilirse bitince hatırlatmak (pomodoro). Varsayılanlar aşağıda; modes.json ile
değiştirilir ya da yeni mod eklenir (aynı alanlar). Fikir: masaüstü asistanlarındaki "mod/sahne" özelliği (ör. MIT
lisanslı AbuZar-Ansarii/Ultron'un ruh hâli tetikleyicileri); kod alınmadı.

Eylemler friday.py'nin bağladığı fonksiyonlarla yapılır (ACTIONS): testte sahteleri verilir, hiçbir şey gerçekten
açılmaz. Bir adım başarısız olursa diğerleri yine yapılır ve sonuçta ne olup ne olmadığı yazılır."""
import json
import re
from pathlib import Path

MODES_FILE = Path(__file__).parent / "modes.json"
DEFAULTS = {
    "kodlama": {"label": "Kodlama", "triggers": ["kodlama", "kod yazma", "yazılım", "geliştirme"],
                "apps": ["Visual Studio Code", "Terminal"], "volume": 30, "music": "lofi beats"},
    "odak": {"label": "Odak", "triggers": ["odak", "odaklanma", "çalışma", "ders", "konsantrasyon"],
             "apps": [], "volume": 20, "music": "deep focus", "minutes": 25},
    "oyun": {"label": "Oyun", "triggers": ["oyun", "gaming"], "apps": ["Steam", "Discord"], "volume": 70,
             "music": ""},
    "toplantı": {"label": "Toplantı", "triggers": ["toplantı", "görüşme", "meeting"], "apps": [], "volume": 60,
                 "music": "dur"},
    "mola": {"label": "Mola", "triggers": ["mola", "dinlenme"], "apps": [], "volume": 40, "music": "chill",
             "minutes": 5},
}
# friday.py bağlar: open_app(ad)->metin, open_url(adres)->metin, get_volume()->int|None, set_volume(seviye)->metin,
# play_music(sorgu)->metin, pause_music()->metin, remind(dakika, metin)->metin
ACTIONS = {}
STATE = {"active": None, "prev_volume": None}

# Cümlenin TAMAMI: "<mod> modu", "<mod> modunu aç", "<mod> moduna geç", "<mod> modu 25 dakika". Başka sözcük
# ("nedir", "kapansın", "istemiyorum", "iptal") varsa komut değildir, model yorumlar.
_ON = re.compile(r"^\W*(?:friday[\s,]+)?(?P<name>[\wçğıöşü]+(?:\s[\wçğıöşü]+)?)\s+mod(?:u|una|unu)"
                 r"(?:\s+(?:aç|açar\s+mısın|başlat|geç|gir|aktif\s+et|etkinleştir))?"
                 r"(?:\s+(?P<min>\d{1,3})\s*(?:dk|dakika))?(?:\s+lütfen)?\W*$", re.I)
_OFF = re.compile(r"^\W*(?:(?:[\wçğıöşü]+\s+)?modu(?:nu)?\s*(?:kapat|bitir|sonlandır|çık)\w*|moddan\s+çık\w*|"
                  r"normal\s+moda\s+(?:dön|geç)\w*)\W*$", re.I)


def load():
    """Varsayılanlar + modes.json (aynı adlı mod üzerine yazılır; bozuk dosya yok sayılır)."""
    modes = {k: dict(v) for k, v in DEFAULTS.items()}
    try:
        user = json.loads(MODES_FILE.read_text(encoding="utf-8-sig"))  # Not Defteri'nin BOM'u da okunur
        if isinstance(user, dict):
            for k, v in user.items():
                if isinstance(v, dict):
                    modes[str(k).lower()] = {**modes.get(str(k).lower(), {}), **v}
    except (OSError, ValueError):
        pass
    return modes


def find(name):
    """Mod adı ya da tetik kelimesi -> (anahtar, mod) ya da None."""
    key = str(name or "").strip().lower()
    if not key:
        return None
    modes = load()
    if key in modes:
        return key, modes[key]
    for k, m in modes.items():
        if any(key == t.lower() or key.endswith(" " + t.lower()) for t in m.get("triggers", [])):
            return k, m
    return None


def parse(text):
    """Kısa komut: ("aç", anahtar, dakika) / ("kapat", None, None) / None. Uzun ya da belirsiz cümle modele kalır."""
    t = (text or "").strip()
    if not t or len(t.split()) > 7:
        return None
    if _OFF.match(t):
        return ("kapat", None, None)
    m = _ON.match(t)
    if not m:
        return None
    hit = find((m.group("name") or "").strip())
    if not hit:
        return None
    return ("aç", hit[0], int(m.group("min")) if m.group("min") else None)


def _do(name, *args):
    fn = ACTIONS.get(name)
    if fn is None:
        return None
    try:
        return str(fn(*args) or "")
    except Exception as e:  # noqa: BLE001  bir adım düşerse diğerleri sürer
        return f"Hata: {type(e).__name__}"


def work_mode(name: str, minutes: str = "") -> str:
    """Modu açar (ya da name='kapat' ile kapatır). Dönüş: yapılanların kısa özeti."""
    if str(name).strip().lower() in ("kapat", "bitir", "normal", "kapalı"):
        return stop_mode()
    hit = find(name)
    if not hit:
        return f"Bilinmeyen mod: {name}. Modlar: {', '.join(load())}"
    key, mode = hit
    done, failed = [], []
    if STATE["active"] is None:  # ilk mod: kapatınca dönülecek ses seviyesi
        STATE["prev_volume"] = ACTIONS.get("get_volume", lambda: None)()
    for app in mode.get("apps") or []:
        r = _do("open_app", app)
        (failed if r is None or r.startswith("Hata") or "bulunamadı" in r else done).append(app)
    for url in mode.get("urls") or []:
        r = _do("open_url", url)
        (failed if r is None or r.startswith("Hata") else done).append(url)
    if mode.get("volume") not in (None, ""):
        r = _do("set_volume", str(mode["volume"]))
        (failed if r is None or r.startswith("Hata") else done).append(f"ses %{mode['volume']}")
    music = str(mode.get("music") or "").strip()
    if music.lower() in ("dur", "durdur", "kapat"):
        r = _do("pause_music")
        (failed if r is None or r.startswith("Hata") else done).append("müzik durdu")
    elif music:
        r = _do("play_music", music)
        (failed if r is None or r.startswith("Hata") or "bulunamadı" in r.lower() else done).append(f"müzik: {music}")
    mins = minutes or mode.get("minutes")
    try:
        mins = int(str(mins).strip()) if mins not in (None, "") else None
    except ValueError:
        mins = None
    if mins and 0 < mins <= 600:
        r = _do("remind", str(mins), f"{mode.get('label', key)} süresi bitti ({mins} dakika). Kısa bir mola iyi gelir.")
        (failed if r is None or r.startswith("Hata") else done).append(f"{mins} dk sonra hatırlatma")
    STATE["active"] = key
    out = f"{mode.get('label', key)} modu açık"
    out += (": " + ", ".join(done)) if done else ""
    if failed:
        out += ". Yapılamayan: " + ", ".join(failed)
    return out + "."


def stop_mode() -> str:
    if STATE["active"] is None:
        return "Açık bir mod yok."
    label = load().get(STATE["active"], {}).get("label", STATE["active"])
    parts = []
    prev = STATE["prev_volume"]
    if prev is not None:
        r = _do("set_volume", str(prev))
        if r is not None and not r.startswith("Hata"):
            parts.append(f"ses %{prev} seviyesine döndü")
    STATE["active"], STATE["prev_volume"] = None, None
    return f"{label} modu kapandı" + ((": " + ", ".join(parts)) if parts else "") + "."


def quick(text):
    """Kısa mod komutunu modelsiz çalıştırır; komut değilse None."""
    p = parse(text)
    if not p:
        return None
    kind, key, mins = p
    return stop_mode() if kind == "kapat" else work_mode(key, str(mins or ""))


TOOLS = {"work_mode": work_mode}
TOOL_SPECS = [{"type": "function", "function": {
    "name": "work_mode",
    "description": "Çalışma modunu açar ya da kapatır: uygulamaları açar, sesi ayarlar, müzik başlatır/durdurur, süre "
                   "verilirse bitince hatırlatır. Modlar: kodlama, odak, oyun, toplantı, mola (modes.json ile yenileri). "
                   "Kapatmak için name='kapat' (önceki ses seviyesine döner).",
    "parameters": {"type": "object", "properties": {
        "name": {"type": "string", "description": "Mod adı (kodlama, odak, oyun, toplantı, mola) ya da 'kapat'"},
        "minutes": {"type": "string", "description": "İsteğe bağlı süre (dakika), bitince hatırlatılır"}},
        "required": ["name"]}}}]
SECTION = "modes"
HINTS = [r"\bmod(u|una|unu|undan)?\b", r"\bpomodoro\b", r"\bodaklan"]
