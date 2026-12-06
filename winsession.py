"""Windows oturum durumu: FRIDAY başka bir kullanıcı bilgisayardayken sessiz arka plan moduna geçer.

- `this_session_active()`: bu süreç ekrandaki (konsol) oturumda mı? Kullanıcı değiştirince sahibin oturumu
  "bağlantısı kesik" kalır, açılışta çalışan servis ise oturum 0'dadır: ikisinde de False.
- `owner_logged_in(user)`: sahibin (açık ya da arka planda bekleyen) bir oturumu var mı? Servis buna bakıp sahip
  oturum açınca kendini kapatır, tepsideki normal FRIDAY devralır.
- `in_owner_area(path)`: arka plan modunda dosya işlemleri yalnız sahibin kullanıcı klasöründe yapılır.
Windows dışında ya da API okunamazsa güvenli varsayılan: etkin say (eski davranış).
"""
import ctypes
import os
from ctypes import wintypes
from pathlib import Path

WTSActive, WTSDisconnected = 0, 4
WTSUserName, WTSConnectState = 5, 8
WTS_CURRENT_SERVER = None


def _wts():
    return ctypes.windll.wtsapi32, ctypes.windll.kernel32


def session_id(pid=None) -> int | None:
    try:
        _, k32 = _wts()
        sid = wintypes.DWORD()
        if not k32.ProcessIdToSessionId(pid or os.getpid(), ctypes.byref(sid)):
            return None
        return sid.value
    except (AttributeError, OSError):
        return None


def active_console_session() -> int | None:
    try:
        _, k32 = _wts()
        v = k32.WTSGetActiveConsoleSessionId()
        return None if v == 0xFFFFFFFF else v
    except (AttributeError, OSError):
        return None


def this_session_active() -> bool:
    """Bu süreç ekrandaki oturumda mı (sahip bilgisayarın başında olabilir)? Okunamazsa True."""
    mine, console = session_id(), active_console_session()
    if mine is None or console is None:
        return True
    return mine == console


def _query(wts, sid, info):
    buf, n = ctypes.c_void_p(), wintypes.DWORD()
    if not wts.WTSQuerySessionInformationW(WTS_CURRENT_SERVER, sid, info, ctypes.byref(buf), ctypes.byref(n)):
        return None
    try:
        if info == WTSConnectState:
            return ctypes.cast(buf, ctypes.POINTER(ctypes.c_int)).contents.value
        return ctypes.wstring_at(buf)
    finally:
        wts.WTSFreeMemory(buf)


class _SessionInfo(ctypes.Structure):
    _fields_ = [("SessionId", wintypes.DWORD), ("pWinStationName", wintypes.LPWSTR), ("State", ctypes.c_int)]


def sessions() -> list[tuple[int, str, int]]:
    """(oturum no, kullanıcı adı, durum) listesi; kullanıcısız oturumlar (0, giriş ekranı) atlanır."""
    try:
        wts, _ = _wts()
        ptr, count = ctypes.POINTER(_SessionInfo)(), wintypes.DWORD()
        if not wts.WTSEnumerateSessionsW(WTS_CURRENT_SERVER, 0, 1, ctypes.byref(ptr), ctypes.byref(count)):
            return []
        try:
            out = []
            for i in range(count.value):
                sid = ptr[i].SessionId
                user = _query(wts, sid, WTSUserName) or ""
                if user:
                    out.append((sid, user, ptr[i].State))
            return out
        finally:
            wts.WTSFreeMemory(ptr)
    except (AttributeError, OSError):
        return []


def owner_logged_in(user: str | None = None) -> bool:
    """Sahibin ekranda ya da kullanıcı değiştirilmiş (bekleyen) bir oturumu var mı?"""
    user = (user or os.environ.get("USERNAME", "")).lower()
    return any(u.lower() == user and st in (WTSActive, WTSDisconnected) for _, u, st in sessions())


def owner_home() -> Path:
    return Path(os.environ.get("USERPROFILE") or Path.home()).resolve()


def in_owner_area(path) -> bool:
    """Yol sahibin kullanıcı klasörünün (ya da FRIDAY klasörünün) içinde mi?"""
    try:
        p = Path(os.path.expandvars(os.path.expanduser(str(path)))).resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    roots = (owner_home(), Path(__file__).resolve().parent)
    return any(p == r or r in p.parents for r in roots)
