"""Sunucudaki FRIDAY'in araç işçisi: komut, Python, dosya ve kod araçlarını AYRI bir Linux kullanıcısında çalıştırır.

    python3 sunucu_arac.py            systemd çalıştırır (sunucu/friday-arac.service)

Neden ayrı: ana süreçte Claude giriş anahtarı, hafıza ve telefonun giriş anahtarı durur. Burada çalışan bir komut
(internetten okunan bir sayfa modeli kandırsa bile) onlara ulaşamaz: başka kullanıcı, başka klasör, öbür süreçleri
göremez, sunucudaki sitenin klasörlerine, Docker'a ve iç ağa erişemez (sınırlar friday-arac.service dosyasında).

Protokol (Unix soketi, satır başına bir JSON; bağlantı başına bir araç):
    ana -> işçi   {"ad", "arg"}
    işçi -> ana   {"onay": [tür, metin, her_zaman_mı]}   ana -> işçi {"cevap": true|false}
    işçi -> ana   {"canli": "çıktı parçası"}
    işçi -> ana   {"sonuc": "metin"}
Onay kararı hep ana süreçtedir (ana FRIDAY'in kuralları + telefondaki onay kartı). Bağlantı kapanırsa araç durdurulur.
"""
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
ALAN = Path.home()  # komutların çalışma klasörü; işçinin kendi dosyaları (soket, dizin) bir üstünde
SOKET = os.environ.get("FRIDAY_ARAC_SOKET") or str(ALAN.parent / "soket" / "arac.sock")

# Bu araçlar işçide çalışır; friday'deki asıl kodları kullanılır, yalnız Windows'a bağlı olanların Linux hâli aşağıda.
ISCI = {"run_shell", "run_python", "run_background", "read_file", "move_to_trash", "find_files", "search_code",
        "index_documents", "search_documents", "read_doc", "find_docs", "write_doc", "open_project", "code_symbols",
        "code_search", "code_read", "code_edit", "code_patch", "code_file_op", "code_git", "run_tests", "code_task",
        "organize_folder", "undo_organize", "snapshot_file", "snapshot_restore", "snapshot_list"}
SURE = {"run_python": 60, "run_background": 6 * 3600}  # sn; kalanı 120
CIKTI = 256 * 1024
YEREL = threading.local()  # bu iş parçacığının bağlantısı (onay ve canlı çıktı buradan gider)
F = None


class Koptu(Exception):
    """Ana süreç bağlantıyı kapattı (Durdur'a basıldı ya da süre doldu)."""


def _yolla(nesne):
    try:
        YEREL.b.sendall(json.dumps(nesne, ensure_ascii=False).encode() + b"\n")
    except OSError as e:
        raise Koptu from e


def _koptu_mu():
    try:
        return YEREL.b.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT) == b""
    except BlockingIOError:
        return False
    except OSError:
        return True


def onay(tur, metin, *_, her_zaman=False):
    _yolla({"onay": [str(tur), str(metin), her_zaman]})
    satir = YEREL.f.readline()
    if not satir:
        raise Koptu
    return json.loads(satir).get("cevap") is True


def calistir(args, sure, stdin=None):
    """friday._run'ın Linux hâli: (çıktı, çıkış kodu). Süre dolarsa ya da ana süreç koparsa açtığı bütün süreçler kapanır."""
    p = subprocess.Popen(args, cwd=ALAN, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    parca, boy = [], 0
    if stdin is not None:
        threading.Thread(target=lambda: (p.stdin.write(stdin.encode()), p.stdin.close()), daemon=True).start()
    os.set_blocking(p.stdout.fileno(), False)
    son = time.monotonic() + sure
    try:
        while True:
            veri = p.stdout.read()
            if veri:
                if boy < CIKTI:
                    parca.append(veri)
                    _yolla({"canli": veri[:4000].decode("utf-8", "replace")})
                boy += len(veri)
            elif p.poll() is not None:
                break
            else:
                time.sleep(0.1)
            if time.monotonic() > son:
                raise TimeoutError
            if _koptu_mu():
                raise Koptu
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)  # arkada bırakılan süreç kalmasın
        except ProcessLookupError:
            pass
        p.wait()
        p.stdout.close()
    metin = b"".join(parca).decode("utf-8", "replace")
    return metin + ("\n... (çıktı çok uzun, gerisi atıldı)" if boy > CIKTI else ""), p.returncode


def run_shell(command: str) -> str:
    if not onay("terminal komutu", command):
        return "Kullanıcı reddetti."
    try:
        cikti, kod = calistir(["/bin/bash", "-c", command], 120)
    except TimeoutError:
        return "Komut 120 saniyede bitmedi, durdurdum. Uzun işler için run_background kullan."
    cikti = F.clip(cikti, 6000)
    if not cikti:
        return f"(çıktı yok, çıkış kodu {kod})"
    return cikti if kod == 0 else f"{cikti.rstrip()}\n[çıkış kodu {kod}]"


def run_background(command: str, title: str = "") -> str:
    """Onayı ve sonucu ana süreç yönetir (sunucu.py); burada yalnız uzun süreyle çalışır."""
    try:
        cikti, kod = calistir(["/bin/bash", "-c", command], SURE["run_background"])
    except TimeoutError:
        return "6 saatte bitmedi, durduruldu."
    cikti = cikti.strip()
    return f"çıkış kodu {kod}. {cikti[-400:]}" if cikti else f"çıkış kodu {kod}"


def move_to_trash(path: str) -> str:
    """Kalıcı silmez: çalışma alanındaki .cop klasörüne taşır."""
    p = Path(path).expanduser()
    p = p if p.is_absolute() else ALAN / p
    if not p.exists():
        return f"Bulunamadı: {p}"
    cop = ALAN / ".cop" / time.strftime("%Y%m%d-%H%M%S")
    cop.mkdir(parents=True, exist_ok=True)
    try:
        p.rename(cop / p.name)
    except OSError as e:
        return f"Silinemedi: {e}"
    return f"Çöp klasörüne taşındı (geri alınabilir): {cop / p.name}"


GELEN = "gelen"  # telefondan gönderilen dosyalar
GELEN_OMUR = 7 * 86400
GELEN_METIN = 24_000  # mesajla birlikte giden metin (karakter)


def gelen_dosya(ad: str, b64: str) -> str:
    """Sohbete eklenen dosya (model çağıramaz, ana süreç yollar): çalışma alanına yazar, metnini döndürür. İlk satır: yol."""
    import base64
    klasor = ALAN / GELEN
    klasor.mkdir(exist_ok=True)
    for eski in klasor.iterdir():
        if time.time() - eski.lstat().st_mtime > GELEN_OMUR:
            eski.unlink(missing_ok=True)
    temiz = "".join(c if c.isalnum() or c in "._- " else "_" for c in Path(ad).name).strip(" .")[-80:] or "dosya"
    yol = klasor / f"{time.strftime('%d%H%M%S')}-{temiz}"
    yol.write_bytes(base64.b64decode(b64))
    sinir, F.docs.CAP = F.docs.CAP, GELEN_METIN
    try:
        return f"{GELEN}/{yol.name}\n{F.TOOLS['read_doc'](str(yol))}"
    finally:
        F.docs.CAP = sinir


def yukle():
    global F
    if F is not None:
        return F
    sys.path.insert(0, str(BASE))  # python3 -I klasörü eklemez
    import sunucu
    os.umask(0o077)
    ALAN.mkdir(parents=True, exist_ok=True)
    os.environ.update(FRIDAY_BACKEND="ollama", FRIDAY_ROUTE="0", FRIDAY_DB=str(ALAN.parent / "arac.db"))
    subprocess.CREATE_NO_WINDOW = 0  # yalnız Windows'ta var; araç modülleri kullanıyor
    for ad in ("pyautogui", "pyperclip", "ground"):
        sys.modules.setdefault(ad, sunucu._Yok(ad))
    import friday
    F = friday
    os.chdir(ALAN)  # göreli yollar çalışma alanından
    F.confirm = onay  # araç modüllerinin CONFIRM kancaları da friday.confirm'i çağrı anında okur
    F.confirm_always = lambda tur, metin, why="": onay(tur, metin, her_zaman=True)
    F._run = calistir
    F.automation.SNAPSHOTS_DIR = ALAN.parent / "yedek"  # kod klasörü salt okunur
    F.TOOLS.update(run_shell=run_shell, run_background=run_background, move_to_trash=move_to_trash)
    return F


def istek(b):
    """Bir bağlantı = bir araç çağrısı."""
    with b, b.makefile("r", encoding="utf-8") as f:
        YEREL.b, YEREL.f = b, f
        try:
            i = json.loads(f.readline(20 * 1024 * 1024))
            ad, arg = i["ad"], i["arg"]
            if ad == "gelen_dosya":
                sonuc = gelen_dosya(str(arg["ad"]), str(arg["b64"]))
            elif ad not in ISCI or not isinstance(arg, dict):
                sonuc = f"Bilinmeyen araç: {ad}"
            else:
                try:
                    sonuc = str(F.TOOLS[ad](**arg))
                except (Koptu, KeyboardInterrupt):
                    raise
                except Exception as e:  # tek aracın hatası işçiyi düşürmesin
                    sonuc = f"Araç hatası: {e}"
            _yolla({"sonuc": sonuc})
        except (Koptu, OSError, ValueError, KeyError, TypeError):
            pass


def main():
    yukle()
    izinli = int(os.environ["FRIDAY_ANA_UID"])
    yol = Path(SOKET)
    yol.parent.mkdir(exist_ok=True)
    yol.parent.chmod(0o711)  # ana FRIDAY (başka kullanıcı) sokete ulaşabilsin
    yol.unlink(missing_ok=True)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(str(yol))
    os.chmod(yol, 0o666)  # kimin bağlanabileceğini aşağıdaki kullanıcı denetimi belirler
    s.listen(8)
    print("FRIDAY araç işçisi hazır.", flush=True)
    while True:
        b, _ = s.accept()
        uid = struct.unpack("3i", b.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
        if uid != izinli:  # yalnız ana FRIDAY; çalıştırılan bir komut kendi kendine araç çağıramaz
            b.close()
            continue
        threading.Thread(target=istek, args=(b,), daemon=True).start()


if __name__ == "__main__":
    main()
