"""Tek tuş güncelleme (bilgisayar): FRIDAY klasörünü GitHub'daki son sürüme getirir, hiçbir şeyi kaybetmeden.

Akış: plan() önizler (ne değişecek, hangi dosyaları kendin değiştirmişsin), apply() kurar, undo() geri alır.
Yalnız sahibin bilgisayardaki arayüzünden başlar (ui.py: 127.0.0.1, telefon/uzak istek ve model aracı değil).

Güvenlik ve veri:
- İndirilen paket doğrulanır: GitHub'ın o sürüm için verdiği dosya ağacındaki her dosyanın git özeti (blob SHA-1)
  pakettekiyle tek tek karşılaştırılır; eksik, fazla ya da farklı tek dosya varsa hiçbir şeye dokunulmaz.
- Kendi değiştirdiğin dosyalar korunur: dosya, kurulu sürümün (v<VERSION>) GitHub'daki hâliyle aynıysa güncellenir;
  farklıysa (senin değişikliğin) olduğu gibi kalır, yeni hâli yedek klasörüne "yeni/" altına konur ve listelenir.
  Yalnız satır sonu farkı (CRLF/LF, git autocrlf) değişiklik sayılmaz.
- Depoda olmayan hiçbir dosyaya dokunulmaz: ayarlar, bellek (memory.db), .env, kisilik.md, modeller, kendi dosyaların.
- Önce yedek ve kayıt: değişecek her dosya backups/guncelleme-<zaman>/ altına kopyalanır, kayıt (manifest.json)
  dosyalara dokunmadan önce yazılır. Bir adım hata verirse o ana kadar yapılanlar yedekten geri konur; eski sürüm
  çalışır kalır. undo() son güncellemeyi geri alır (sonradan değiştirdiğin dosyalara dokunmaz).
- Güncellemeden sonra FRIDAY yeniden başlatılmalı; requirements.txt değiştiyse pip komutu söylenir.
"""
import hashlib
import io
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import zipfile
from pathlib import Path

import updater
from version import VERSION

HOME = Path(__file__).resolve().parent
BACKUPS = "backups"
MAX_ZIP = 200 * 2**20
TIMEOUT = 60
# Ağaçta olsa da asla yazılmayan yollar (kullanıcı verisi / git iç dosyaları)
PROTECTED_PREFIX = (".git/", f"{BACKUPS}/", "models/", "llama/", "logs/", "voices/", "people/")
PROTECTED_NAMES = {"memory.db", "friday.db", ".env", "kisilik.md", "modes.json", "SOUL.md", "channels.json",
                   "mcp_servers.json", "efatura.json", "hud.json", "perf_mode.json", "bridge_secret.txt"}

_lock = threading.Lock()


class UpdateError(Exception):
    """Kullanıcıya gösterilecek açıklamayla güncelleme hatası (hiçbir dosya değişmedi ya da geri alındı)."""


def blob_sha(data: bytes) -> str:
    """git'in dosya özeti: sha1("blob <boyut>\\0" + içerik)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _local_shas(path: Path):
    """Yerel dosyanın özetleri: olduğu gibi ve CRLF->LF (Windows'ta git autocrlf yerel kopyayı CRLF yapar)."""
    data = path.read_bytes()
    out = {blob_sha(data)}
    if b"\r\n" in data:
        out.add(blob_sha(data.replace(b"\r\n", b"\n")))
    return out


def _safe_rel(rel: str) -> bool:
    p = Path(rel)
    return bool(rel) and not p.is_absolute() and ".." not in p.parts and not rel.startswith(("/", "\\")) \
        and ":" not in rel


def _protected(rel: str) -> bool:
    return rel.startswith(PROTECTED_PREFIX) or rel in PROTECTED_NAMES or rel.endswith((".db", ".gguf"))


# --- GitHub ----------------------------------------------------------------------------------------------------
def _api_json(url):
    with updater._open_with_fallback(url, "application/vnd.github+json") as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_tree(tag):
    """{yol: blob_sha} (yalnız dosyalar) ya da sürüm yoksa None. Kesik (truncated) ağaç kabul edilmez."""
    try:
        data = _api_json(f"https://api.github.com/repos/{updater.REPO}/git/trees/{tag}?recursive=1")
    except urllib.error.HTTPError as e:
        if e.code in (404, 422):
            return None
        raise
    if data.get("truncated"):
        raise UpdateError("GitHub dosya listesini eksik verdi; güncelleme yapılmadı.")
    out = {}
    for item in data.get("tree") or []:
        if item.get("type") == "blob":
            if item.get("mode") == "120000":  # sembolik bağ: Windows'ta yazılmaz
                continue
            out[item["path"]] = item["sha"]
    return out


def fetch_zip(tag):
    """Sürümün kaynak paketi (bayt)."""
    url = f"https://api.github.com/repos/{updater.REPO}/zipball/{tag}"
    req = updater._open_with_fallback(url, "application/vnd.github+json")
    with req as r:
        data = r.read(MAX_ZIP + 1)
    if len(data) > MAX_ZIP:
        raise UpdateError("İndirilen paket beklenenden büyük; güncelleme yapılmadı.")
    return data


def verified_files(zip_bytes, tree):
    """Paketi açar ve ağaçla karşılaştırır: {yol: içerik}. Tek uyumsuzlukta UpdateError (hiçbir şey yazılmaz)."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile:
        raise UpdateError("İndirilen paket bozuk; güncelleme yapılmadı.") from None
    files = {}
    for info in zf.infolist():
        if info.is_dir():
            continue
        name = info.filename.replace("\\", "/")
        rel = name.split("/", 1)[1] if "/" in name else ""  # GitHub paketi "<depo>-<commit>/" klasörüyle başlar
        if not rel:
            continue
        if not _safe_rel(rel):
            raise UpdateError("Pakette güvensiz bir dosya yolu var; güncelleme yapılmadı.")
        files[rel] = zf.read(info)
    missing = sorted(set(tree) - set(files))
    extra = sorted(set(files) - set(tree))
    bad = sorted(r for r in set(tree) & set(files) if blob_sha(files[r]) != tree[r])
    if missing or extra or bad:
        sample = ", ".join((missing + extra + bad)[:3])
        raise UpdateError(f"İndirilen paket GitHub'daki sürümle birebir aynı değil ({sample}); güncelleme yapılmadı.")
    return files


# --- plan / kur / geri al --------------------------------------------------------------------------------------
def disk_version(home=HOME):
    """Klasördeki version.py'nin söylediği sürüm. Güncellemeden sonra FRIDAY yeniden açılana kadar çalışan sürüm
    (VERSION) eskidir; kararlar diskteki sürüme göre verilir (ikinci kez "güncelle" boş güncelleme yapmasın)."""
    try:
        m = re.search(r"""VERSION\s*=\s*["']([^"']+)["']""", (home / "version.py").read_text(encoding="utf-8-sig"))
    except OSError:
        m = None
    return m.group(1) if m else VERSION


def status(home=None):
    """Arayüz için: {"disk", "installed" (kuruldu, yeniden başlatma bekliyor; yoksa None), "can_undo"}."""
    home = home or HOME
    disk = disk_version(home)
    folder, m = last_backup(home)
    return {"disk": disk, "installed": disk if updater.newer(disk, VERSION) else None,
            "can_undo": bool(folder) and updater.parse_version(m.get("to")) == updater.parse_version(disk)}


def _target(home=HOME):
    """(son sürüm, diskteki sürüm). Diskteki sürüm zaten sonuncuysa UpdateError."""
    i = updater.info()
    if not i.get("latest"):
        updater.check()
        i = updater.info()
    if not i.get("latest"):
        raise UpdateError("Son sürüm öğrenilemedi (internet bağlantısını kontrol edin).")
    disk = disk_version(home)
    if not updater.newer(i["latest"], disk):
        if updater.newer(disk, VERSION):
            raise UpdateError(f"v{disk} zaten kuruldu; geçerli olması için FRIDAY'i kapatıp yeniden açın.")
        raise UpdateError(f"FRIDAY zaten güncel (v{disk}).")
    return i["latest"], disk


def make_plan(target_tree, base_tree, home=HOME):
    """Yollara göre ne yapılacağı. base_tree None ise (kurulu sürüm GitHub'da yok) yalnız aynı/eksik dosyalar
    güvenle bilinir; farklı her dosya senin değişikliğin sayılır ve korunur."""
    base_tree = base_tree or {}
    plan = {"replace": [], "add": [], "remove": [], "keep": [], "same": 0}
    for rel, sha in sorted(target_tree.items()):
        if not _safe_rel(rel) or _protected(rel):
            continue
        p = home / rel
        if p.is_symlink() or (p.exists() and not p.is_file()):
            plan["keep"].append(rel)
            continue
        if not p.exists():
            plan["add"].append(rel)
            continue
        local = _local_shas(p)
        if sha in local:
            plan["same"] += 1
        elif base_tree.get(rel) in local:
            plan["replace"].append(rel)
        else:
            plan["keep"].append(rel)
    for rel, sha in sorted(base_tree.items()):  # yeni sürümde kaldırılmış, sen de değiştirmemişsin
        if rel in target_tree or not _safe_rel(rel) or _protected(rel):
            continue
        p = home / rel
        if p.is_file() and not p.is_symlink() and sha in _local_shas(p):
            plan["remove"].append(rel)
    return plan


def plan(home=HOME):
    """Önizleme: {"ok", "current", "latest", "replace", "add", "remove", "keep", "same", "base_known"}."""
    latest, disk = _target(home)
    tree = fetch_tree(f"v{latest}")
    if tree is None:
        raise UpdateError(f"v{latest} sürümünün dosyaları GitHub'da bulunamadı.")
    base = fetch_tree(f"v{disk}")
    p = make_plan(tree, base, home)
    return {"ok": True, "current": disk, "latest": latest, "base_known": base is not None,
            **{k: (v if isinstance(v, int) else len(v)) for k, v in p.items()}, "keep_files": p["keep"][:50],
            "busy": busy_files(p["replace"] + p["remove"], home)[:20]}


def _writable(path: Path):
    """Dosya şu an değiştirilebilir mi: salt okunur değil ve başka bir program kilitlemiyor (Windows'ta açık
    dosya yazmaya açılamaz). İçeriğe ve tarihe dokunmaz."""
    if not os.access(path, os.W_OK):
        return False
    try:
        with open(path, "r+b"):
            return True
    except OSError:
        return False


def busy_files(rels, home=HOME):
    return [rel for rel in rels if (home / rel).exists() and not _writable(home / rel)]


def _names(rels, n=5):
    return ", ".join(rels[:n]) + (f" ve {len(rels) - n} dosya daha" if len(rels) > n else "")


def _write_atomic(path: Path, data: bytes):
    """Geçici dosyaya yazıp yerine koyar; olmazsa geçici dosya da kalmaz (hedef ya eski ya yeni, yarım değil)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".friday-yeni")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _write_manifest(folder: Path, manifest):
    tmp = folder / "manifest.json.tmp"
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, folder / "manifest.json")


def install(files, target_tree, base_tree, latest, home=HOME, from_version=None):
    """Doğrulanmış dosyaları kurar. Hata olursa yapılanları geri koyar ve UpdateError fırlatır."""
    p = make_plan(target_tree, base_tree, home)
    if not (p["replace"] or p["add"] or p["remove"]):
        raise UpdateError("Değiştirilecek dosya yok: klasördeki dosyalar zaten bu sürümde ya da sende değişmiş.")
    busy = busy_files(p["replace"] + p["remove"], home)
    if busy:  # başlamadan: yarıda kalma ihtimalini baştan azaltır
        raise UpdateError(f"Şu dosyalar açık ya da salt okunur: {_names(busy)}. Onları kapatıp (ya da salt okunur "
                          "işaretini kaldırıp) tekrar deneyin; dosyalara dokunulmadı.")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    folder = home / BACKUPS / f"guncelleme-{stamp}"
    n = 1
    while folder.exists():
        n += 1
        folder = home / BACKUPS / f"guncelleme-{stamp}-{n}"
    (folder / "eski").mkdir(parents=True)
    manifest = {"from": from_version or VERSION, "to": latest, "ts": time.time(), "state": "basladi",
                "replaced": [], "added": [], "removed": [], "kept": p["keep"],
                "written": {rel: target_tree[rel] for rel in p["replace"] + p["add"]}}  # geri almada "elle değişti mi"
    # senin değiştirdiğin dosyaların yeni hâli: karşılaştırıp istersen elle alırsın
    for rel in p["keep"]:
        if rel in files:
            dst = folder / "yeni" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(files[rel])
    try:
        _write_manifest(folder, manifest)  # kayıt yazılamıyorsa hiçbir dosyaya dokunulmaz
    except OSError as e:
        shutil.rmtree(folder, ignore_errors=True)
        raise UpdateError(f"Yedek klasörü yazılamadı ({type(e).__name__}); güncelleme yapılmadı.") from None
    current = None  # şu an yazılan (o adım başarısızsa dosya değişmemiştir: kayıttan düşülür)
    try:
        for rel in p["replace"] + p["remove"]:  # önce bütün yedekler
            dst = folder / "eski" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(home / rel, dst)
        for key, rels in (("replaced", p["replace"]), ("added", p["add"]), ("removed", p["remove"])):
            for rel in rels:
                current = (key, rel)
                manifest[key].append(rel)
                _write_manifest(folder, manifest)
                if key == "removed":
                    (home / rel).unlink()
                else:
                    _write_atomic(home / rel, files[rel])
                current = None
        manifest["state"] = "tamam"
        _write_manifest(folder, manifest)
    except BaseException as e:
        if current is not None and current[1] in manifest[current[0]]:
            manifest[current[0]].remove(current[1])  # yazılamayan dosya eski hâliyle duruyor
        back, _skip, failed = _rollback(folder, manifest, home, force=True)
        if isinstance(e, KeyboardInterrupt):
            raise
        why = f" ({current[1]} yazılamadı: açık ya da salt okunur)" if current else f" ({type(e).__name__})"
        if failed:
            raise UpdateError(f"Güncelleme yarıda kaldı{why}. {back} dosya eski hâline getirildi ama {len(failed)} "
                              f"dosya geri konamadı: {_names(failed)}. O dosyaları kapatıp Geri al'a basın.") from None
        raise UpdateError(f"Güncelleme yarıda kaldı{why}; bütün dosyalar eski hâline getirildi.") from None
    return folder, manifest


def _rollback(folder: Path, manifest, home=HOME, force=False):
    """manifest'teki değişiklikleri geri alır. force=False (kullanıcının geri alması): güncellemeden sonra elle
    değiştirilmiş dosyalara dokunmaz. Kilitli/salt okunur dosyada durmaz, sonrakilere devam eder; geri
    konamayanlar kayıtta kalır (Geri al'a tekrar basınca yalnız onlar denenir).
    Dönüş: (geri konan sayısı, dokunulmayanlar, geri konamayanlar)."""
    back, skipped, failed = 0, [], []
    eski = folder / "eski"
    written = manifest.get("written") or {}
    left = {"added": [], "replaced": [], "removed": []}

    def untouched(rel):  # güncellemenin yazdığı hâliyle mi duruyor (sonradan elle değiştirilmemiş)
        if force or rel not in written:
            return True
        p = home / rel
        return p.is_file() and written[rel] in _local_shas(p)
    for rel in reversed(manifest.get("added", [])):
        if not _safe_rel(rel):
            continue
        p = home / rel
        if not p.exists():
            continue
        if not untouched(rel):
            skipped.append(rel)
            continue
        try:
            p.unlink()
        except OSError:
            failed.append(rel)
            left["added"].append(rel)
            continue
        back += 1
        parent = p.parent  # güncellemenin açtığı, artık boş kalan klasörler (ör. .github/workflows)
        while parent != home and home in parent.parents:
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
    for key in ("replaced", "removed"):
        for rel in manifest.get(key, []):
            src = eski / rel
            if not _safe_rel(rel) or not src.is_file():
                continue
            if (home / rel).exists() and (not untouched(rel) if key == "replaced" else not force):
                skipped.append(rel)  # sonradan elle değişmiş / aynı adla yeni dosya konmuş: üzerine yazılmaz
                continue
            try:
                _write_atomic(home / rel, src.read_bytes())
            except OSError:
                failed.append(rel)
                left[key].append(rel)
                continue
            back += 1
    if failed:
        manifest.update(left, state="yarim")  # yalnız geri konamayanlar kalır: tekrar Geri al onları dener
    else:
        manifest["state"] = "geri_alindi"
    try:
        _write_manifest(folder, manifest)
    except OSError:
        pass
    return back, skipped, failed


def apply(expected=None, home=HOME):
    """Son sürümü kurar. expected: arayüzün kullanıcıya gösterdiği sürüm (arada değiştiyse kurulmaz)."""
    if not _lock.acquire(blocking=False):
        raise UpdateError("Bir güncelleme zaten sürüyor.")
    try:
        latest, disk = _target(home)
        if expected and updater.parse_version(expected) != updater.parse_version(latest):
            raise UpdateError(f"Son sürüm değişti (v{latest}); önizlemeyi yenileyip tekrar deneyin.")
        tree = fetch_tree(f"v{latest}")
        if tree is None:
            raise UpdateError(f"v{latest} sürümünün dosyaları GitHub'da bulunamadı.")
        base = fetch_tree(f"v{disk}")
        files = verified_files(fetch_zip(f"v{latest}"), tree)
        folder, manifest = install(files, tree, base, latest, home, from_version=disk)
        req_changed = "requirements.txt" in manifest["replaced"] + manifest["added"]
        return {"ok": True, "from": disk, "to": latest, "replaced": len(manifest["replaced"]),
                "added": len(manifest["added"]), "removed": len(manifest["removed"]), "kept": manifest["kept"][:50],
                "backup": str(folder), "restart": True,
                "pip": "python -m pip install -r requirements.txt" if req_changed else None}
    finally:
        _lock.release()


def last_backup(home=HOME):
    """Geri alınabilecek son güncelleme: (klasör, kayıt) ya da (None, None). Yarım kalmış geri alma da sayılır."""
    root = home / BACKUPS
    cands = sorted((p for p in root.glob("guncelleme-*") if (p / "manifest.json").is_file()), key=lambda p: p.name)
    for folder in reversed(cands):
        try:
            m = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if m.get("state") in ("tamam", "yarim"):
            return folder, m
    return None, None


def undo(home=HOME):
    """Son güncellemeyi geri alır (internetsiz). Açık dosya yüzünden yarım kalırsa yalnız kalanlar yeniden denenir."""
    if not _lock.acquire(blocking=False):
        raise UpdateError("Bir güncelleme sürüyor; bitince tekrar deneyin.")
    try:
        folder, m = last_backup(home)
        if folder is None:
            raise UpdateError("Geri alınacak güncelleme bulunamadı.")
        back, skipped, failed = _rollback(folder, m, home)
        if failed:
            raise UpdateError(f"Geri alma yarım kaldı: {back} dosya eski hâline döndü, {len(failed)} dosya açık ya da "
                              f"salt okunur olduğu için dönemedi ({_names(failed)}). O dosyaları kapatıp Geri al'a "
                              "tekrar basın; yalnız kalanlar denenir.")
        return {"ok": True, "to": m.get("from"), "restored": back, "skipped": skipped[:50], "restart": True}
    finally:
        _lock.release()


def safe(fn, *a, **k):
    """ui.py için: hata metnini {"ok": False, "error"} olarak döndürür (iz bırakmaz)."""
    try:
        return fn(*a, **k)
    except UpdateError as e:
        return {"ok": False, "error": str(e)}
    except (OSError, ValueError) as e:  # buraya gelen hata dosya yazmadan önceki adımlardandır (indirme, okuma)
        return {"ok": False, "error": f"Güncelleme yapılamadı ({type(e).__name__})."}


if __name__ == "__main__":  # komut satırından: python selfupdate.py [--uygula | --geri-al]
    import sys
    if "--uygula" in sys.argv:
        print(json.dumps(safe(apply), ensure_ascii=False, indent=1))
    elif "--geri-al" in sys.argv:
        print(json.dumps(safe(undo), ensure_ascii=False, indent=1))
    else:
        print(json.dumps(safe(plan), ensure_ascii=False, indent=1))
