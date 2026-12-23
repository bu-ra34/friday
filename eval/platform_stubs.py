"""Windows'a ve donanıma bağlı paketler için test sahteleri.

FRIDAY'in testleri gerçek fareye, mikrofona, kameraya veya Windows API'sine dokunmaz; ama `friday.py`
bu paketleri açılışta içe aktarır. Linux CI'da (ya da paketleri kurulmamış bir makinede) testler bu yüzden
hiç başlayamıyordu. `install()` yalnızca GERÇEKTEN kurulu olmayan paketlerin yerine sahte bir modül koyar;
kurulu olanlara dokunmaz, Windows'ta tam kurulumda hiçbir şey değişmez.

Sahte modülün her özelliği bir `MagicMock`'tur: `pyautogui.size()` gibi çağrılar hata vermez, bir şey de
yapmaz. Gerçek davranışı ölçen testler (ör. ses aygıtı) bu sahtelerle anlamlı sonuç vermez; onlar Windows'ta
koşulmalıdır.
"""
import importlib.abc
import importlib.machinery
import importlib.util
import sys
import types
from unittest import mock

# Masaüstü/ses/kamera/Windows paketleri. Alt modüller (pycaw.pycaw, pywinauto.application ...) de sahtelenir.
STUB_ROOTS = (
    "pyautogui", "pyperclip", "pywinauto", "sounddevice", "soundcard", "pycaw", "comtypes",
    "pythoncom", "pywintypes", "win32api", "win32con", "win32gui", "win32process", "win32clipboard",
    "winreg", "winsound", "msvcrt", "pystray", "faster_whisper", "piper", "sherpa_onnx",
)

STUBBED = []  # bu oturumda sahtelenen kök paketler (rapor için)


class _StubModule(types.ModuleType):
    """Her özelliği bir MagicMock olan, alt modül de verebilen sahte paket."""

    def __init__(self, name):
        super().__init__(name)
        self.__path__ = []  # paket gibi davransın: `from x.y import z` çalışsın
        self.__file__ = f"<stub {name}>"

    def __getattr__(self, attr):
        if attr.startswith("__") and attr.endswith("__"):
            raise AttributeError(attr)
        value = mock.MagicMock(name=f"{self.__name__}.{attr}")
        setattr(self, attr, value)
        return value


class _StubFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self, roots):
        self.roots = set(roots)

    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in self.roots:
            return importlib.machinery.ModuleSpec(fullname, self, is_package=True)
        return None

    def create_module(self, spec):
        return _StubModule(spec.name)

    def exec_module(self, module):
        pass


def _missing(name):
    try:
        return importlib.util.find_spec(name) is None
    except (ImportError, ValueError):
        return True


def install():
    """Kurulu olmayan Windows/donanım paketlerini sahteler. İkinci çağrı bir şey yapmaz."""
    if any(isinstance(f, _StubFinder) for f in sys.meta_path):
        return list(STUBBED)
    roots = [r for r in STUB_ROOTS if r not in sys.modules and _missing(r)]
    if roots:
        sys.meta_path.append(_StubFinder(roots))  # sona: gerçek paket varsa her zaman o kazanır
        STUBBED.extend(roots)
    return list(STUBBED)
