"""FRIDAY başlatıcı (exe). start_friday.bat ile aynı işi yapar: Python 3.11+ bulur, tray.py'yi (olmazsa
friday.py --pencere) pencere açmadan başlatır. Model, bellek ve gizli dosyaları İÇERMEZ; FRIDAY klasörünü bulur."""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # exe'de build_exe.ps1 --paths ile pakete girer
from version import VERSION  # noqa: E402  tek kaynak: version.py

NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW


def find_home():
    """FRIDAY klasörü: FRIDAY_HOME > exe'nin yanı/üstü > ~/friday."""
    cands = []
    if os.environ.get("FRIDAY_HOME"):
        cands.append(Path(os.environ["FRIDAY_HOME"]))
    here = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
    cands += [here, here.parent, here.parent.parent, Path.home() / "friday"]
    for c in cands:
        if (c / "friday.py").is_file():
            return c
    return None


def find_python(windowed):
    """(komut listesi) 3.11+ Python; windowed=True ise pythonw/pyw tercih edilir."""
    names = [["pythonw"], ["pyw", "-3"], ["python"], ["py", "-3"]] if windowed else [["python"], ["py", "-3"]]
    probe = "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
    for cmd in names:
        try:
            if subprocess.run(cmd + ["-c", probe], capture_output=True, timeout=20,
                              creationflags=NO_WINDOW).returncode == 0:
                return cmd
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def plan(home):
    py = find_python(True)
    if not py:
        return None, "Python 3.11+ bulunamadi (https://www.python.org/downloads/)."
    script = ["tray.py"] if (home / "tray.py").is_file() else ["friday.py", "--pencere"]
    return py + script, ""


def message(text, title="FRIDAY"):
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, text, title, 0x10)
    except Exception:
        print(text, file=sys.stderr)


def main(argv):
    if "--version" in argv:
        print(f"FRIDAY launcher {VERSION}")
        return 0
    if "--help" in argv or "-h" in argv:
        print("FRIDAY baslatici\n  FRIDAY.exe            uygulamayi baslatir\n  --dry-run             ne calisacagini yazar\n"
              "  --version             surum\nFRIDAY klasoru: FRIDAY_HOME ortam degiskeni veya exe'nin yani/ustu.")
        return 0
    home = find_home()
    if home is None:
        msg = "FRIDAY klasoru bulunamadi (friday.py yok). FRIDAY_HOME ortam degiskenini ayarlayin ya da exe'yi FRIDAY klasorune koyun."
        if "--dry-run" in argv:
            print(msg)
        else:
            message(msg)
        return 2
    cmd, err = plan(home)
    if cmd is None:
        if "--dry-run" in argv:
            print(err)
        else:
            message(err)
        return 3
    if "--dry-run" in argv:
        print(f"cwd={home}\ncmd={' '.join(cmd)}")
        return 0
    subprocess.Popen(cmd, cwd=str(home), creationflags=NO_WINDOW | 0x00000008)  # DETACHED_PROCESS
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
