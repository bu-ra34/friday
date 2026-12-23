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
import shutil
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
           "videolar": "Videos", "müzik": "Music", "muzik": "Music"}
HOME = Path.home()


def _resolve(folder):
    """Kullanıcının söylediği klasör -> güvenli mutlak yol ya da (None, sebep)."""
    raw = str(folder or "").strip().strip("\"'")
    low = raw.lower().replace("\u0307", "")  # "İ".lower() -> "i̇": noktayı at
    for alias, sub in ALIASES.items():
        if low.startswith(alias):  # "indirilenler", "masaüstümü", "belgeler klasörü"
            raw = str(HOME / sub)
            break
    if not raw:
        return None, "Klasör belirtilmedi."
    p = Path(os.path.expandvars(os.path.expanduser(raw)))
    if not p.is_absolute():
        p = HOME / p
    try:
        p = p.resolve()
        home = HOME.resolve()
    except OSError:
        return None, f"Klasör okunamadı: {raw}"
    if p == home or home not in p.parents:
        return None, "Yalnız ev klasörünüzün içindeki bir klasör düzenlenebilir (ör. İndirilenler, Masaüstü)."
    if not p.is_dir():
        return None, f"Klasör bulunamadı: {p}"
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


def organize_folder(folder: str, apply: str = "") -> str:
    """Önizleme (apply boş) ya da düzenleme (apply='evet', sahip onayıyla)."""
    p, moves, skipped = plan(folder)
    if p is None:
        return moves  # sebep
    if not moves:
        return f"{p.name}: düzenlenecek dosya yok" + (f" ({len(skipped)} dosya inmekte ya da yeni, dokunulmadı)." if skipped else ".")
    head = f"{p.name} klasöründe {len(moves)} dosya türüne göre alt klasörlere taşınacak ({_summary(moves)})."
    if str(apply).strip().lower() not in ("evet", "true", "1", "yes", "uygula"):
        sample = "; ".join(f"{s.name} -> {d.parent.name}/" for s, d in moves[:6])
        return (head + f" Örnek: {sample}" + (" ..." if len(moves) > 6 else "") +
                (f" {len(skipped)} dosyaya dokunulmayacak (inmekte ya da yeni)." if skipped else "") +
                " Onaylarsan apply='evet' ile tekrar çağır; istenirse undo_organize geri alır.")
    if CONFIRM is not None and not CONFIRM("klasör düzenleme", head):
        return "Kullanıcı reddetti: klasör düzenlenmedi."
    done, failed = [], []
    for src, dst in moves:
        try:
            dst.parent.mkdir(exist_ok=True)
            if dst.exists():  # bu arada aynı ad oluştuysa üzerine yazma
                failed.append(src.name)
                continue
            shutil.move(str(src), str(dst))
            done.append({"from": str(src), "to": str(dst)})
        except OSError:
            failed.append(src.name)
    log = p / UNDO_FILE
    history = []
    try:
        history = json.loads(log.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    history.append({"ts": time.time(), "moves": done})
    try:
        log.write_text(json.dumps(history[-10:], ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass
    out = f"{p.name} düzenlendi: {len(done)} dosya taşındı ({_summary([(Path(m['from']), Path(m['to'])) for m in done])})."
    if failed:
        out += f" Taşınamayan {len(failed)} dosya yerinde kaldı: {', '.join(failed[:5])}."
    return out + " Geri almak için: undo_organize."


def undo_organize(folder: str) -> str:
    """Son düzenlemeyi geri alır (dosyalar eski yerine; o arada yeri dolmuşsa dokunulmaz)."""
    p, err = _resolve(folder)
    if err:
        return err
    log = p / UNDO_FILE
    try:
        history = json.loads(log.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return f"{p.name} için geri alınacak düzenleme bulunamadı."
    if not history:
        return f"{p.name} için geri alınacak düzenleme bulunamadı."
    last = history.pop()
    back, left = 0, []
    for m in reversed(last.get("moves", [])):
        src, dst = Path(m["to"]), Path(m["from"])
        try:
            if p not in dst.parents or p not in src.parents:
                left.append(src.name)  # kayıt kurcalanmış: klasör dışına dokunma
                continue
            if src.exists() and not dst.exists():
                shutil.move(str(src), str(dst))
                back += 1
            else:
                left.append(src.name)
        except OSError:
            left.append(src.name)
    for sub in {Path(m["to"]).parent for m in last.get("moves", [])}:
        try:
            if sub.is_dir() and p in sub.parents and not any(sub.iterdir()):
                sub.rmdir()  # yalnız boş kalan kategori klasörü
        except OSError:
            pass
    try:
        if history:
            log.write_text(json.dumps(history, ensure_ascii=False, indent=1), encoding="utf-8")
        else:
            log.unlink()
    except OSError:
        pass
    return f"{p.name}: {back} dosya eski yerine döndü." + (f" Dönmeyen {len(left)} dosya: {', '.join(left[:5])}." if left else "")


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
