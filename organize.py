"""Klasör düzenleme: "İndirilenler'i düzenle" -> dosyaları türüne göre alt klasörlere (Resimler, Belgeler, Videolar,
Müzik, Arşivler, Kurulumlar, Kod, Diğer) toplar. Önce ne yapılacağını gösterir (önizleme); taşıma için apply='evet'
ve sahibin onayı gerekir. Her düzenleme geri alınabilir: klasöre .friday_duzen_geri.json yazılır, undo_organize
dosyaları eski yerlerine koyar.

Güvenlik: yalnız kullanıcının ev klasörünün altındaki bir klasörde, yalnız en üst seviyedeki dosyalarda çalışır;
alt klasörlere, gizli dosyalara, inmekte olan dosyalara (.crdownload, .part, .tmp) ve son 2 dakikada değişenlere
dokunmaz; aynı ad varsa "ad (2).uzantı" olur, hiçbir şey silinmez ya da üzerine yazılmaz. Fikir: komut satırı
asistanlarındaki "file organize" (ör. MIT lisanslı sukeesh/Jarvis); kod alınmadı."""
import json
import os
import re
import time
from pathlib import Path

CONFIRM = None  # friday.py bağlar: CONFIRM(tür, metin) -> bool
UNDO_FILE = ".friday_duzen_geri.json"
RECENT_SEC = 120
MAX_FILES = 2000
CATEGORIES = {
    "Resimler": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".svg", ".tif", ".tiff", ".ico", ".raw"},
    "Belgeler": {".pdf", ".doc", ".docx", ".odt", ".rtf", ".txt", ".md", ".xls", ".xlsx", ".ods", ".csv", ".ppt",
                 ".pptx", ".odp", ".epub", ".xml", ".udf"},
    "Videolar": {".mp4", ".mkv", ".avi", ".mov", ".webm", ".wmv", ".flv", ".m4v"},
    "Müzik": {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac", ".wma", ".opus"},
    "Arşivler": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso"},
    "Kurulumlar": {".exe", ".msi", ".msix", ".appx", ".apk", ".bat", ".cmd", ".ps1"},
    "Kod": {".py", ".js", ".ts", ".html", ".css", ".json", ".java", ".c", ".cpp", ".cs", ".go", ".rs", ".php",
            ".ipynb", ".sql", ".sh", ".yml", ".yaml"},
}
SKIP_EXT = {".crdownload", ".part", ".partial", ".tmp", ".download", ".opdownload", ".lnk", ".ini"}
ALIASES = {"indirilenler": "Downloads", "indirilen": "Downloads", "downloads": "Downloads", "masaüstü": "Desktop",
           "masaustu": "Desktop", "desktop": "Desktop", "belgeler": "Documents", "belgelerim": "Documents",
           "documents": "Documents", "resimler": "Pictures", "resimlerim": "Pictures", "pictures": "Pictures",
           "videolar": "Videos", "videolarım": "Videos", "videos": "Videos", "müzik": "Music", "muzik": "Music",
           "müziklerim": "Music", "music": "Music"}
ONEDRIVE_NAMES = {"Desktop": ("Desktop", "Masaüstü"), "Documents": ("Documents", "Belgeler"),
                  "Pictures": ("Pictures", "Resimler")}
# Proje/program klasörü işaretleri: bunlar varsa dosyalar düzenlenmez (kod ve veriler birbirinden ayrılmasın)
PROJECT_MARKERS = (".git", ".hg", "package.json", "pyproject.toml", "requirements.txt", "setup.py", "Cargo.toml",
                   "go.mod", "friday.py", "memory.db", ".sln", "CMakeLists.txt", "pom.xml", "build.gradle")
_SUFFIX = re.compile(r"(?:\s+klas[öo]r(?:[üu]n[üu]|[üu]|[üu]nde)?)?(?:['’]?(?:y?[ıiuü]|n[ıiuü]|da|de|nda|nde|m|ım|im|um|üm))?$")
HOME = Path.home()


def _fold(text):
    return str(text or "").lower().replace("\u0307", "")  # "İ".lower() -> "i̇": noktayı at


def _known(sub):
    """Bilinen kullanıcı klasörü: önce ev klasöründeki, yoksa OneDrive'a taşınmış hâli."""
    direct = HOME / sub
    if direct.is_dir():
        return direct
    for od in sorted(HOME.glob("OneDrive*")):
        for name in ONEDRIVE_NAMES.get(sub, (sub,)):
            if (od / name).is_dir():
                return od / name
    return direct


def _alias_path(raw):
    """'indirilenler', "İndirilenler'i", 'masaüstü klasörü', 'indirilenler/Faturalar' -> yol; takma ad değilse None.
    Takma ad yalnız ilk parçanın TAMAMIYSA geçerli ('downloads_yedek' takma ad değildir)."""
    head, sep, rest = raw.replace("\\", "/").partition("/")
    key, sub = _fold(head).strip(), None
    for _ in range(3):  # "masaüstü" olduğu gibi; "masaüstümü" -> "masaüstüm" -> "masaüstü"
        sub = ALIASES.get(key)
        if sub is not None:
            break
        key = _SUFFIX.sub("", key).strip()
    if sub is None:
        return None
    base = _known(sub)
    return base / rest if sep and rest.strip() else base


def _resolve(folder):
    """Kullanıcının söylediği klasör -> güvenli mutlak yol ya da (None, sebep)."""
    raw = str(folder or "").strip().strip("\"'")
    if not raw:
        return None, "Klasör belirtilmedi."
    p = _alias_path(raw) or Path(os.path.expandvars(os.path.expanduser(raw)))
    if not p.is_absolute():
        p = HOME / p
    try:
        p = p.resolve()
        home = HOME.resolve()
        own = Path(__file__).resolve().parent
    except OSError:
        return None, f"Klasör okunamadı: {raw}"
    if p == home or home not in p.parents:
        return None, "Yalnız ev klasörünüzün içindeki bir klasör düzenlenebilir (ör. İndirilenler, Masaüstü)."
    if not p.is_dir():
        return None, f"Klasör bulunamadı: {p}"
    if p == own or own in p.parents or p in own.parents:
        return None, "FRIDAY'in kendi klasörü düzenlenmez."
    if any((p / m).exists() for m in PROJECT_MARKERS):
        return None, f"{p} bir proje/program klasörü gibi görünüyor (kod ve veriler birbirinden ayrılmasın diye düzenlenmez)."
    return p, None


def _category(path):
    ext = path.suffix.lower()
    for name, exts in CATEGORIES.items():
        if ext in exts:
            return name
    return "Diğer"


def plan(folder):
    """(yol, [(kaynak, hedef)], atlananlar) ya da (None, sebep, [])."""
    p, err = _resolve(folder)
    if err:
        return None, err, []
    moves, skipped, now = [], [], time.time()
    taken = set()
    try:
        entries = sorted(p.iterdir(), key=lambda x: x.name.lower())
    except OSError as e:
        return None, f"Klasör okunamadı: {type(e).__name__}", []
    for f in entries[:MAX_FILES]:
        try:
            if not f.is_file() or f.is_symlink() or f.name.startswith(".") or f.name == UNDO_FILE:
                continue
            if f.suffix.lower() in SKIP_EXT:
                skipped.append(f.name)
                continue
            if now - f.stat().st_mtime < RECENT_SEC:
                skipped.append(f.name)
                continue
        except OSError:
            continue
        dest_dir = p / _category(f)
        target = dest_dir / f.name
        n = 2
        while target.exists() or str(target).lower() in taken:
            target = dest_dir / f"{f.stem} ({n}){f.suffix}"
            n += 1
        taken.add(str(target).lower())
        moves.append((f, target))
    return p, moves, skipped


def _summary(moves):
    counts = {}
    for _src, dst in moves:
        counts[dst.parent.name] = counts.get(dst.parent.name, 0) + 1
    return ", ".join(f"{k}: {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1]))


def _write_log(log, history):
    """Geri alma kaydını atomik yazar (yarım dosya kalmaz). Yazılamazsa OSError."""
    tmp = log.with_name(log.name + ".tmp")
    tmp.write_text(json.dumps(history[-10:], ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, log)


def _read_log(log):
    try:
        data = json.loads(log.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def organize_folder(folder: str, apply: str = "") -> str:
    """Önizleme (apply boş) ya da düzenleme (apply='evet', sahip onayıyla)."""
    p, moves, skipped = plan(folder)
    if p is None:
        return moves  # sebep
    if not moves:
        return f"{p}: düzenlenecek dosya yok" + (f" ({len(skipped)} dosya inmekte ya da yeni, dokunulmadı)." if skipped else ".")
    head = f"{p} klasöründe {len(moves)} dosya türüne göre alt klasörlere taşınacak ({_summary(moves)})."
    if str(apply).strip().lower() not in ("evet", "true", "1", "yes", "uygula"):
        sample = "; ".join(f"{s.name} -> {d.parent.name}/" for s, d in moves[:6])
        return (head + f" Örnek: {sample}" + (" ..." if len(moves) > 6 else "") +
                (f" {len(skipped)} dosyaya dokunulmayacak (inmekte ya da yeni)." if skipped else "") +
                " Onaylarsan apply='evet' ile tekrar çağır; istenirse undo_organize geri alır.")
    if CONFIRM is None or not CONFIRM("klasör düzenleme", head):
        return "Kullanıcı reddetti: klasör düzenlenmedi."
    log = p / UNDO_FILE
    history = _read_log(log)
    entry = {"ts": time.time(), "moves": []}
    history.append(entry)
    try:  # kayıt yazılamıyorsa hiç başlama: geri alınamayacak düzenleme yapılmaz
        _write_log(log, history)
    except OSError as e:
        history.pop()
        return f"Klasör düzenlenmedi: geri alma kaydı yazılamadı ({type(e).__name__})."
    done, failed = 0, []
    for src, dst in moves:
        try:
            dst.parent.mkdir(exist_ok=True)
            if dst.exists():  # bu arada aynı ad oluştuysa üzerine yazma
                failed.append(src.name)
                continue
            # önce kayda yaz, sonra taşı: yarıda kesilse de taşınanlar geri alınabilir
            entry["moves"].append({"from": str(src), "to": str(dst)})
            _write_log(log, history)
            os.rename(src, dst)  # aynı disk: kopyalayıp silmeye düşmez (açık dosyada kopya bırakmaz)
            done += 1
        except OSError:
            if entry["moves"] and entry["moves"][-1]["from"] == str(src):
                entry["moves"].pop()
                try:
                    _write_log(log, history)
                except OSError:
                    pass
            failed.append(src.name)
    out = f"{p} düzenlendi: {done} dosya taşındı ({_summary([(Path(m['from']), Path(m['to'])) for m in entry['moves']])})."
    if failed:
        out += f" Taşınamayan {len(failed)} dosya yerinde kaldı (açık ya da kilitli olabilir): {', '.join(failed[:5])}."
    return out + " Geri almak için: undo_organize."


def undo_organize(folder: str) -> str:
    """Son düzenlemeyi geri alır (dosyalar eski yerine). Dönemeyenler kayıtta kalır, sonra yeniden denenebilir."""
    p, err = _resolve(folder)
    if err:
        return err
    log = p / UNDO_FILE
    history = _read_log(log)
    if not history:
        return f"{p.name} için geri alınacak düzenleme bulunamadı."
    last = history[-1]
    if CONFIRM is None or not CONFIRM("klasör düzenlemeyi geri alma", f"{p} klasöründe son düzenleme geri alınacak "
                                                                       f"({len(last.get('moves', []))} dosya)."):
        return "Kullanıcı reddetti: geri alınmadı."
    back, left, keep = 0, [], []
    for m in reversed(last.get("moves", [])):
        try:
            src, dst = Path(m["to"]).resolve(), Path(m["from"]).resolve()
        except (OSError, KeyError, TypeError):
            continue
        if p not in dst.parents or p not in src.parents:
            left.append(src.name)  # kayıt kurcalanmış: klasör dışına dokunma (kayıttan da düşer)
            continue
        try:
            if src.exists() and not dst.exists():
                os.rename(src, dst)
                back += 1
            elif dst.exists() and not src.exists():
                back += 1  # zaten yerinde (önceki yarım geri alma)
            else:
                left.append(src.name)
                keep.append(m)
        except OSError:
            left.append(src.name)
            keep.append(m)
    for sub in {Path(m["to"]).parent for m in last.get("moves", []) if isinstance(m, dict) and "to" in m}:
        try:
            if sub.is_dir() and p in sub.resolve().parents and not any(sub.iterdir()):
                sub.rmdir()  # yalnız boş kalan kategori klasörü
        except OSError:
            pass
    if keep:
        last["moves"] = list(reversed(keep))
    else:
        history.pop()
    try:
        if history:
            _write_log(log, history)
        else:
            log.unlink()
    except OSError:
        pass
    out = f"{p.name}: {back} dosya eski yerine döndü."
    if left:
        out += f" Dönmeyen {len(left)} dosya: {', '.join(left[:5])}."
        if keep:
            out += " Dosya kapatılınca undo_organize ile tekrar denenebilir."
    return out


TOOLS = {"organize_folder": organize_folder, "undo_organize": undo_organize}
TOOL_SPECS = [
    {"type": "function", "function": {
        "name": "organize_folder",
        "description": "Bir klasördeki dosyaları türüne göre alt klasörlere (Resimler, Belgeler, Videolar, Müzik, "
                       "Arşivler, Kurulumlar, Kod, Diğer) toplar. Önce apply boş çağır ve kullanıcıya önizlemeyi söyle; "
                       "kullanıcı kabul ederse apply='evet' ile tekrar çağır. Hiçbir dosya silinmez; geri alınabilir.",
        "parameters": {"type": "object", "properties": {
            "folder": {"type": "string", "description": "Klasör: 'indirilenler', 'masaüstü', 'belgeler' ya da tam yol"},
            "apply": {"type": "string", "description": "Boş = önizleme, 'evet' = taşı"}},
            "required": ["folder"]}}},
    {"type": "function", "function": {
        "name": "undo_organize",
        "description": "organize_folder ile yapılan son düzenlemeyi geri alır (dosyalar eski yerine döner).",
        "parameters": {"type": "object", "properties": {
            "folder": {"type": "string", "description": "Düzenlenen klasör"}}, "required": ["folder"]}}},
]
SECTION = "files"
HINTS = [r"\bdüzenle\w*|\bduzenle\w*|\btoparla\w*|\bderle\w*|\bdağınık|\bdaginik|\bgeri\s*al\w*"]
