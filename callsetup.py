"""WhatsApp aramaları için tek tık kurulum (sürüm 1.6.1): wacall.readiness()'in eksik bildirdiği her şeyi kendisi düzeltir.

Adımlar (her biri tekrar çalıştırılabilir; hazırsa atlanır):
  1. Python kütüphaneleri  -> çalışan yorumlayıcıya pip install
  2. VB-Audio Virtual Cable -> vb-audio.com'dan (https) resmi zip indirilir, VBCABLE_Setup_x64.exe'nin Authenticode imzası
     doğrulanır (imzalayan 'VB-Audio' / 'Vincent Burel'), tek UAC onayıyla sessiz kurulur (-i -h). Kurulum dosyası
     depoya konmaz; geçici klasör sonunda silinir. Aygıtlar görünmezse yeniden başlatma istenir.
  3. WhatsApp Desktop       -> yoksa winget (Microsoft Store), olmazsa Store sayfası; kapalıysa açılır
  4. WhatsApp oturumu       -> açık değilse arayüzde QR yönergesi gösterilir ve oturum açılana dek beklenir
  5. WhatsApp mikrofonu     -> Windows'un uygulama bazlı varsayılan kayıt aygıtı (IAudioPolicyConfigFactory) WhatsApp
     için 'CABLE Output' yapılır; sahibin varsayılan mikrofonu DEĞİŞMEZ. API çalışmazsa tek satırlık Türkçe yönerge.

Dış dünyaya dokunan her şey modül düzeyinde kancadır (DOWNLOAD, VERIFY, RUN_ELEVATED, WINGET, OPEN_STORE, PIP, POLICY,
CABLE_PRESENT, SLEEP); testler bunları sahteleriyle değiştirir.
"""
import ctypes
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import wacall

VBC_PAGE = "https://vb-audio.com/Cable/"
VBC_FALLBACK = "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack46.zip"
VBC_LINK = re.compile(r"https://download\.vb-audio\.com/Download_CABLE/VBCABLE_Driver_Pack(\d+)\.zip")
VBC_HOSTS = {"vb-audio.com", "www.vb-audio.com", "download.vb-audio.com"}
VBC_EXE = "VBCABLE_Setup_x64.exe"
VBC_MAX = 60 * 1024 * 1024
SIGNERS = ("vb-audio", "vincent burel")
STORE_ID = "9NKSQGP7F2NH"
STORE_URI = "ms-windows-store://pdp/?ProductId=" + STORE_ID
QR_TEXT = "Telefonunuzda WhatsApp > Bağlı cihazlar > Cihaz bağla ile ekrandaki QR'ı okutun"
MIC_MANUAL = ("Ayarlar > Sistem > Ses > Ses karıştırıcısı'nda WhatsApp'ın giriş aygıtını 'CABLE Output (VB-Audio "
              "Virtual Cable)' yapın (varsayılan mikrofonunuz değişmez).")
REBOOT_TEXT = ("Sanal ses kablosu kuruldu ama aygıtlar henüz görünmüyor: bilgisayarı yeniden başlatın, sonra "
               "'aramaları kur'u bir kez daha çalıştırın.")
# (modül, pip paketi); soundcard yerine pyaudiowpatch da kabul (ikisi de WASAPI loopback verir)
REQUIRED = (("sounddevice", "sounddevice"), ("numpy", "numpy"), ("soundcard", "soundcard"),
            ("pywinauto", "pywinauto"), ("psutil", "psutil"))
CABLE_WAIT = 45       # sn: sürücü kurulduktan sonra aygıtların görünmesi
INSTALL_WAIT = 600    # sn: Store'dan elle kurulum beklemesi
START_WAIT = 20       # sn: WhatsApp penceresinin açılması
LOGIN_WAIT = 300      # sn: QR okutulmasını bekleme
POLL = 3.0
RENDER, CAPTURE = 0, 1
EP_RENDER = "{e6327cad-dcec-4949-ae8a-991e976a79d2}"
EP_CAPTURE = "{2eef81be-33fa-4800-9670-1cd474972c3f}"
MMDEV = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio"
P_NAME = "{a45c254e-df1c-4efd-8020-67d146a850e0},2"
_NOWIN = 0x08000000 if os.name == "nt" else 0


class SetupError(Exception):
    """Açık Türkçe hata."""


class PolicyError(Exception):
    """Uygulama bazlı ses aygıtı API'si kullanılamadı."""


# --- Ortak yardımcılar -----------------------------------------------------------------------------------------------
def _ps(script, env=None, timeout=120):
    """PowerShell betiği; değişken veriler yalnız ortam değişkeniyle geçer (komut satırına gömülmez)."""
    e = dict(os.environ)
    e.update(env or {})
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-Command", "[Console]::OutputEncoding = [Text.Encoding]::UTF8; " + script], capture_output=True, text=True, env=e, timeout=timeout,
                       creationflags=_NOWIN, encoding="utf-8", errors="replace")
    return (r.stdout or "").strip()


def _safe_url(url):
    u = urllib.parse.urlparse(url)
    return u.scheme == "https" and (u.hostname or "").lower() in VBC_HOSTS


def _fetch(url, limit):
    if not _safe_url(url):
        raise SetupError(f"Güvenli olmayan adres reddedildi: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (FRIDAY setup)"})
    with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 — yalnız https + izinli sunucu
        if not _safe_url(r.geturl()):
            raise SetupError("İndirme beklenmeyen bir adrese yönlendirildi; durduruldu.")
        data = b""
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                return data
            data += chunk
            if len(data) > limit:
                raise SetupError("İndirilen dosya beklenenden büyük; durduruldu.")


def cable_zip_url():
    """vb-audio.com/Cable sayfasındaki en yeni sürücü paketi; okunamazsa bilinen sürüm (Pack46)."""
    try:
        html = _fetch(VBC_PAGE, 4 << 20).decode("utf-8", "replace")
        found = sorted({(int(n), m.group(0)) for m in VBC_LINK.finditer(html) for n in [m.group(1)]})
        if found:
            return found[-1][1]
    except Exception:
        pass
    return VBC_FALLBACK


def _download(url, dest):
    Path(dest).write_bytes(_fetch(url, VBC_MAX))
    return dest


def _verify(path):
    """(geçerli_mi, imzalayan). Get-AuthenticodeSignature: durum 'Valid' ve imzalayan VB-Audio / Vincent Burel."""
    out = _ps("$s = Get-AuthenticodeSignature -LiteralPath $env:FRIDAY_SIGCHECK; $sub = ''; "
              "if ($s.SignerCertificate) { $sub = $s.SignerCertificate.Subject }; "
              "@{status = [string]$s.Status; signer = $sub} | ConvertTo-Json -Compress",
              env={"FRIDAY_SIGCHECK": str(path)}, timeout=60)
    try:
        d = json.loads(out.splitlines()[-1])
    except Exception:
        return False, ""
    signer = str(d.get("signer") or "")
    cn = re.search(r"CN=([^,]+)", signer)
    name = (cn.group(1) if cn else signer).lower()
    # Sertifikada ad 'BUREL VINCENT' (soyad önce) da olabilir.
    ok = str(d.get("status")) == "Valid" and ("vb-audio" in name or ("burel" in name and "vincent" in name))
    return ok, signer


def _run_elevated(path, args=("-i", "-h")):
    """Tek UAC onayıyla yönetici olarak çalıştır ve bekle. 'EXIT:n' | 'CANCELLED' (UAC reddedildi) | 'ERROR:...'."""
    arglist = ",".join("'" + a.replace("'", "''") + "'" for a in args)
    script = ("try { $p = Start-Process -FilePath $env:FRIDAY_SETUP_EXE -WorkingDirectory "
              "(Split-Path -Parent $env:FRIDAY_SETUP_EXE) -ArgumentList " + arglist + " -Verb RunAs -Wait "
              "-PassThru -ErrorAction Stop; 'EXIT:' + $p.ExitCode } catch { $e = $_.Exception; $c = $false; "
              "while ($e) { if ($e.NativeErrorCode -eq 1223 -or $e.HResult -eq -2147023673) { $c = $true }; "
              "$e = $e.InnerException }; if ($c) { 'CANCELLED' } else { ('ERROR:' + $_.Exception.Message) -replace '\\s+', ' ' } }")
    out = _ps(script, env={"FRIDAY_SETUP_EXE": str(path)}, timeout=900)
    return (out.splitlines() or ["ERROR:çıktı yok"])[-1].strip()


def _winget():
    try:
        r = subprocess.run(["winget", "install", STORE_ID, "--source", "msstore", "--accept-package-agreements",
                            "--accept-source-agreements", "--silent"], capture_output=True, timeout=900,
                           creationflags=_NOWIN)
        return r.returncode == 0
    except Exception:
        return False


def _open_store():
    try:
        os.startfile(STORE_URI)  # noqa: S606
    except Exception:
        try:
            os.startfile("https://apps.microsoft.com/detail/" + STORE_ID)  # noqa: S606
        except Exception:
            pass


def _pip(packages):
    if getattr(sys, "frozen", False):
        return False, "paketlenmiş sürümde pip yok"
    try:
        r = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", *packages],
                           capture_output=True, text=True, timeout=1200, creationflags=_NOWIN,
                           encoding="utf-8", errors="replace")
    except Exception as e:
        return False, str(e)[:200]
    importlib.invalidate_caches()
    tail = ((r.stderr or r.stdout or "").strip().splitlines() or [""])[-1]
    return r.returncode == 0, tail[:200]


def _start_app():
    wacall.OPEN_URI("whatsapp:")


# --- Ses aygıtları (HKLM MMDevices, yalnız okuma) --------------------------------------------------------------------
def _endpoints(flow):
    """[(guid, ad, etkin_mi)] — flow: 'Render' | 'Capture'."""
    out = []
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, MMDEV + "\\" + flow)
        i = 0
        while True:
            try:
                guid = winreg.EnumKey(k, i)
            except OSError:
                break
            i += 1
            try:
                sk = winreg.OpenKey(k, guid)
                state = int(winreg.QueryValueEx(sk, "DeviceState")[0])
                name = str(winreg.QueryValueEx(winreg.OpenKey(sk, "Properties"), P_NAME)[0])
            except (OSError, ValueError):
                continue
            out.append((guid.lower(), name, state == 1))
    except OSError:
        pass
    return out


def _find(flow, name):
    for guid, n, active in _endpoints(flow):
        if active and name.lower() in n.lower():
            return guid
    return None


def cable_present():
    return bool(_find("Render", wacall.CABLE_PLAY) and _find("Capture", wacall.CABLE_REC))


def cable_capture_guid():
    return _find("Capture", wacall.CABLE_REC)


def device_id(guid, flow):
    """IAudioPolicyConfigFactory'nin beklediği tam aygıt kimliği."""
    ep = "{0.0.%d.00000000}.%s" % (flow, guid)
    return "\\\\?\\SWD#MMDEVAPI#" + ep + "#" + (EP_CAPTURE if flow == CAPTURE else EP_RENDER)


def _refresh_sounddevice():
    """sounddevice aygıt listesini süreç başında önbelleğe alır; yeni sürücüden sonra tazele."""
    try:
        import sounddevice as sd
        sd._terminate()
        sd._initialize()
    except Exception:
        pass


# --- Uygulama bazlı varsayılan ses aygıtı (IAudioPolicyConfigFactory, ctypes) ----------------------------------------
class _AudioPolicy:
    """Windows'un 'Ses karıştırıcısı > uygulama başına giriş/çıkış aygıtı' ayarı. EarTrumpet'in kullandığı belgesiz
    WinRT arabirimi: Set (vtable 25), Get (26). ClearAll (27) ASLA çağrılmaz."""
    CLASS = "Windows.Media.Internal.AudioPolicyConfig"
    IIDS = ("ab3d4648-e242-459f-b02f-541c70306324",   # Windows 10 21H2+ / 11
            "2a59116d-6c4f-45e0-a74f-707e3fef9258")   # daha eski Windows 10
    SET, GET = 25, 26
    ROLES = (0, 1, 2)  # eConsole, eMultimedia, eCommunications

    @staticmethod
    def _in_mta(fn):
        """Her çağrı yeni bir iş parçacığında (MTA) — çağıranın COM apartmanından bağımsız."""
        box = {}

        def run():
            try:
                box["r"] = fn()
            except BaseException as e:  # noqa: BLE001
                box["e"] = e
        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(15)
        if "e" in box:
            raise box["e"]
        if "r" not in box:
            raise PolicyError("ses ilkesi API'si yanıt vermedi")
        return box["r"]

    def _call(self, body):
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("b", ctypes.c_ubyte * 16)]

        def work():
            import uuid
            cb = ctypes.WinDLL("combase")
            cb.RoInitialize.argtypes = [ctypes.c_int]
            cb.WindowsCreateString.argtypes = [wintypes.LPCWSTR, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
            cb.WindowsDeleteString.argtypes = [ctypes.c_void_p]
            cb.WindowsGetStringRawBuffer.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            cb.WindowsGetStringRawBuffer.restype = ctypes.c_void_p
            cb.RoGetActivationFactory.argtypes = [ctypes.c_void_p, ctypes.POINTER(GUID),
                                                  ctypes.POINTER(ctypes.c_void_p)]
            cb.RoInitialize(1)  # MTA; RPC_E_CHANGED_MODE önemsiz

            def hs(text):
                h = ctypes.c_void_p()
                if cb.WindowsCreateString(text, len(text), ctypes.byref(h)) != 0:
                    raise PolicyError("HSTRING oluşturulamadı")
                return h

            def hs_text(h):
                if not h:
                    return ""
                n = ctypes.c_uint32()
                p = cb.WindowsGetStringRawBuffer(h, ctypes.byref(n))
                return ctypes.wstring_at(p, n.value) if p else ""

            cls = hs(self.CLASS)
            fac = ctypes.c_void_p()
            try:
                for iid in self.IIDS:
                    g = GUID()
                    ctypes.memmove(g.b, uuid.UUID(iid).bytes_le, 16)
                    if cb.RoGetActivationFactory(cls, ctypes.byref(g), ctypes.byref(fac)) == 0 and fac.value:
                        break
                    fac = ctypes.c_void_p()
            finally:
                cb.WindowsDeleteString(cls)
            if not fac.value:
                raise PolicyError("AudioPolicyConfig etkinleştirilemedi")
            vtbl = ctypes.cast(fac, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents

            def method(idx, *argtypes):
                proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)
                return lambda *a: proto(vtbl[idx])(fac, *a)
            try:
                return body(method, hs, hs_text, cb)
            finally:
                method(2)()  # IUnknown::Release

        return self._in_mta(work)

    def get(self, pid, flow, role=1):
        """Uygulamanın kalıcı varsayılan aygıt kimliği ('' = sistem varsayılanı)."""
        def body(method, hs, hs_text, cb):
            out = ctypes.c_void_p()
            hr = method(self.GET, ctypes.c_uint32, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
                int(pid), int(flow), int(role), ctypes.byref(out))
            if hr != 0:
                raise PolicyError(f"Get 0x{hr & 0xffffffff:08x}")
            try:
                return hs_text(out)
            finally:
                if out.value:
                    cb.WindowsDeleteString(out)
        return self._call(body)

    def set(self, pid, flow, dev_id, roles=ROLES):
        def body(method, hs, hs_text, cb):
            h = hs(dev_id)
            try:
                for role in roles:
                    hr = method(self.SET, ctypes.c_uint32, ctypes.c_int, ctypes.c_int, ctypes.c_void_p)(
                        int(pid), int(flow), int(role), h)
                    if hr != 0:
                        raise PolicyError(f"Set 0x{hr & 0xffffffff:08x}")
            finally:
                cb.WindowsDeleteString(h)
            return True
        return self._call(body)


# --- Kancalar (testler değiştirir) -----------------------------------------------------------------------------------
DOWNLOAD = _download            # fn(url, hedef_yol) -> yol
ZIP_URL = cable_zip_url         # fn() -> url
VERIFY = _verify                # fn(exe) -> (ok, imzalayan)
RUN_ELEVATED = _run_elevated    # fn(exe) -> 'EXIT:n' | 'CANCELLED' | 'ERROR:...'
WINGET = _winget                # fn() -> bool
OPEN_STORE = _open_store        # fn()
START_APP = _start_app          # fn()
PIP = _pip                      # fn([paket]) -> (ok, mesaj)
POLICY = _AudioPolicy()         # .get(pid, flow, role) / .set(pid, flow, aygıt_kimliği)
CABLE_PRESENT = cable_present   # fn() -> bool
CABLE_GUID = cable_capture_guid  # fn() -> guid | None
SLEEP = time.sleep


def _poll(pred, sec, step=POLL):
    end = time.monotonic() + sec
    while True:
        if pred():
            return True
        if time.monotonic() >= end:
            return False
        SLEEP(step)


# --- WhatsApp'ın ses aygıtları (wacall kullanır) ---------------------------------------------------------------------
def _guid_in(dev):
    m = re.search(r"\.(\{[0-9a-f\-]{36}\})", str(dev or "").lower())
    return m.group(1) if m else None


def app_mic_state(pids=None):
    """WhatsApp süreçlerinin uygulama bazlı mikrofonu CABLE Output mu? True / False / None (bilinmiyor)."""
    pids = list(pids if pids is not None else wacall._pids())
    guid = CABLE_GUID()
    if not pids or not guid:
        return None
    seen = []
    for pid in pids:  # sesi olmayan süreç (E_INVALIDARG) bilinmiyor sayılır
        try:
            seen.append(_guid_in(POLICY.get(pid, CAPTURE, 1)) == guid)
        except Exception:
            continue
    return any(seen) if seen else None


def whatsapp_speaker_guid():
    """WhatsApp'ın uygulama bazlı hoparlörü (guid) ya da None (= sistem varsayılanı). Loopback bunu dinler."""
    for pid in sorted(wacall._pids()):
        try:
            g = _guid_in(POLICY.get(pid, RENDER, 1))
        except Exception:
            return None
        if g:
            return g
    return None


# --- Adımlar ---------------------------------------------------------------------------------------------------------
STEP_NAMES = {
    "deps": "Python ses ve otomasyon kütüphaneleri",
    "cable": "Sanal ses kablosu (VB-Audio Virtual Cable)",
    "app": "WhatsApp Desktop kurulu ve açık",
    "login": "WhatsApp Desktop'ta oturum açık",
    "mic": "WhatsApp mikrofonu = CABLE Output",
}
MARK = {"ok": "✓", "fixed": "✓", "manual": "!", "failed": "✗", "skipped": "–"}


def _missing_modules():
    miss = []
    for mod, pkg in REQUIRED:
        if mod == "soundcard" and wacall._has("pyaudiowpatch"):
            continue
        if not wacall._has(mod):
            miss.append(pkg)
    return miss


def step_deps(say):
    miss = _missing_modules()
    if not miss:
        return "ok", "hepsi kurulu"
    say("Python kütüphaneleri kuruluyor: " + ", ".join(miss) + " …")
    ok, msg = PIP(miss)
    importlib.invalidate_caches()
    left = _missing_modules()
    if left:
        return "failed", ("kurulamadı: " + ", ".join(left) + (f" ({msg})" if msg else "") +
                          ". Elle: python -m pip install " + " ".join(left))
    return "fixed", "kuruldu: " + ", ".join(miss)


def step_cable(say, result):
    if CABLE_PRESENT():
        return "ok", "'CABLE Input' ve 'CABLE Output' mevcut"
    tmp = Path(tempfile.mkdtemp(prefix="friday_vbcable_"))
    try:
        url = ZIP_URL()
        say("VB-Audio Virtual Cable indiriliyor (vb-audio.com) …")
        zpath = DOWNLOAD(url, str(tmp / "vbcable.zip"))
        exe = _extract(zpath, tmp / "x")
        say("İndirilen kurulum dosyasının dijital imzası doğrulanıyor …")
        ok, signer = VERIFY(str(exe))
        if not ok:
            return "failed", ("kurulum dosyasının imzası doğrulanamadı" + (f" (imzalayan: {signer})" if signer else "")
                              + "; güvenlik için kurulum durduruldu.")
        say("Sürücü kuruluyor: Windows'un yönetici onayı (UAC) penceresinde 'Evet'e basın …")
        res = str(RUN_ELEVATED(str(exe)))
        if res == "CANCELLED":
            return "failed", ("yönetici onayı (UAC) verilmedi, kurulum yapılmadı. Tekrar denemek için 'WhatsApp "
                              "aramalarını kur'a yeniden basın.")
        if not res.startswith("EXIT:"):
            return "failed", "kurulum başlatılamadı: " + res.replace("ERROR:", "", 1).strip()[:160]
        say("Ses aygıtlarının görünmesi bekleniyor …")
        if _poll(CABLE_PRESENT, CABLE_WAIT):
            _refresh_sounddevice()
            return "fixed", "kuruldu"
        result["reboot"] = True
        return "manual", REBOOT_TEXT
    except SetupError as e:
        return "failed", str(e)
    except Exception as e:
        return "failed", f"indirme/kurulum hatası: {str(e)[:160]}. Elle: {VBC_PAGE}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _extract(zpath, dest):
    """Zip'i güvenle aç (mutlak yol / '..' reddedilir), VBCABLE_Setup_x64.exe'yi bul."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    exe = None
    with zipfile.ZipFile(zpath) as z:
        for info in z.infolist():
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or ":" in name or ".." in name.split("/"):
                raise SetupError("Zip içinde güvensiz dosya yolu; durduruldu.")
            target = (dest / name).resolve()
            if root not in target.parents and target != root:
                raise SetupError("Zip içinde güvensiz dosya yolu; durduruldu.")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            if Path(name).name.lower() == VBC_EXE.lower():
                exe = target
    if exe is None:
        raise SetupError(f"İndirilen pakette {VBC_EXE} bulunamadı.")
    return exe


def step_app(say):
    fixed = []
    if not wacall._installed():
        say("WhatsApp Desktop kuruluyor (Microsoft Store, winget) …")
        if not (WINGET() and _poll(wacall._installed, 30)):
            OPEN_STORE()
            say("Microsoft Store'da WhatsApp sayfası açıldı: 'Yükle'ye basın; kurulum bitince devam edeceğim …")
            if not _poll(wacall._installed, INSTALL_WAIT):
                return "failed", "WhatsApp Desktop kurulamadı. Microsoft Store'dan 'WhatsApp'ı kurup tekrar deneyin."
        fixed.append("kuruldu")
    if not wacall._running():
        say("WhatsApp Desktop açılıyor …")
        START_APP()
        if not _poll(wacall._running, START_WAIT, 1.0):
            return "failed", "WhatsApp Desktop açılamadı. Başlat menüsünden açıp tekrar deneyin."
        fixed.append("açıldı")
    return ("fixed", ", ".join(fixed)) if fixed else ("ok", "kurulu ve açık")


def step_login(say, qr):
    uia = wacall.UIA
    state = {"v": None}

    def check():
        state["v"] = uia.logged_in()
        return state["v"] is not None
    _poll(check, START_WAIT, 1.0)
    if state["v"] is True:
        return "ok", "oturum açık"
    if state["v"] is None:
        return "manual", "WhatsApp penceresi okunamadı; oturumun açık olduğunu kendiniz kontrol edin."
    say(QR_TEXT)
    qr(QR_TEXT)
    try:
        if _poll(lambda: uia.logged_in() is True, LOGIN_WAIT):
            return "fixed", "QR okutuldu, oturum açıldı"
    finally:
        qr(None)
    return "failed", "QR kodu okutulmadı (süre doldu). " + QR_TEXT + ", sonra kurulumu tekrar çalıştırın."


def step_mic(say):
    guid = CABLE_GUID()
    pids = sorted(wacall._pids())
    if not guid or not pids:
        return "manual", MIC_MANUAL
    if app_mic_state(pids) is True:
        return "ok", "zaten 'CABLE Output'"
    say("WhatsApp'ın mikrofonu 'CABLE Output' yapılıyor (varsayılan mikrofonunuz değişmez) …")
    dev = device_id(guid, CAPTURE)
    done = []
    for pid in pids:  # WhatsApp.Root.exe / WhatsApp.exe: ses oturumu olan süreç kabul eder
        try:
            POLICY.set(pid, CAPTURE, dev)
            done.append(pid)
        except Exception:
            continue
    if not done or app_mic_state(done) is not True:
        return "manual", MIC_MANUAL
    return "fixed", "ayarlandı (yalnız WhatsApp için)"


# --- Ana giriş -------------------------------------------------------------------------------------------------------
def ensure_ready(progress_cb=None, qr_cb=None):
    """Tüm adımları sırayla yürüt. Döner: {"ok", "steps": [{"id","name","state","note"}], "reboot", "text"}."""
    say = progress_cb or (lambda _t: None)
    qr = qr_cb or (lambda _t: None)
    result = {"ok": False, "steps": [], "reboot": False, "text": ""}

    def run(sid, fn, *args):
        say(f"{STEP_NAMES[sid]}: denetleniyor …")
        try:
            state, note = fn(*args)
        except Exception as e:  # beklenmeyen: adım başarısız, kurulum sürer
            state, note = "failed", f"beklenmeyen hata: {str(e)[:160]}"
        result["steps"].append({"id": sid, "name": STEP_NAMES[sid], "state": state, "note": note})
        say(f"{MARK[state]} {STEP_NAMES[sid]} — {note}")
        return state

    def skip(sid, why):
        result["steps"].append({"id": sid, "name": STEP_NAMES[sid], "state": "skipped", "note": why})

    run("deps", step_deps, say)
    cable = run("cable", step_cable, say, result)
    app = run("app", step_app, say)
    if app in ("ok", "fixed"):
        run("login", step_login, say, qr)
        if cable in ("ok", "fixed"):
            run("mic", step_mic, say)
        else:
            skip("mic", "önce sanal ses kablosu kurulmalı")
    else:
        skip("login", "WhatsApp Desktop hazır değil")
        skip("mic", "WhatsApp Desktop hazır değil")
    try:
        wacall.readiness(force=True)  # önbelleği tazele
    except Exception:
        pass
    result["ok"] = all(s["state"] in ("ok", "fixed") for s in result["steps"])
    head = ("WhatsApp aramaları HAZIR." if result["ok"] else
            "WhatsApp aramaları kurulumu bitti; tamamlanmayan adımlar var:" if not result["reboot"] else
            "Neredeyse bitti: bilgisayarı yeniden başlatmanız gerekiyor.")
    lines = [head] + [f"{MARK[s['state']]} {s['name']} — {s['note']}" for s in result["steps"]]
    result["text"] = "\n".join(lines)
    return result


# --- Arka plan işi (arayüz / sesli komut) ----------------------------------------------------------------------------
_job = {"running": False, "log": [], "steps": [], "qr": None, "done": False, "ok": False, "text": "", "reboot": False}
_job_lock = threading.Lock()


def status():
    with _job_lock:
        return json.loads(json.dumps(_job, ensure_ascii=False))


def start(notify=None, wait=False):
    """Kurulumu arka planda başlat (zaten sürüyorsa yeniden başlatmaz). notify(başlık, metin): bitince bildirim."""
    with _job_lock:
        if _job["running"]:
            return False
        _job.update(running=True, log=[], steps=[], qr=None, done=False, ok=False, text="", reboot=False)

    def log(t):
        with _job_lock:
            _job["log"] = (_job["log"] + [str(t)])[-60:]

    def qr(t):
        with _job_lock:
            _job["qr"] = t
        if t and notify:
            try:
                notify("WhatsApp'a giriş", t)
            except Exception:
                pass

    def work():
        try:
            r = ensure_ready(log, qr)
        except Exception as e:  # noqa: BLE001
            r = {"ok": False, "steps": [], "reboot": False, "text": f"Kurulum hatası: {e}"}
        with _job_lock:
            _job.update(running=False, done=True, ok=r["ok"], steps=r["steps"], text=r["text"], qr=None,
                        reboot=r.get("reboot", False))
        if notify:
            try:
                notify("WhatsApp aramaları", r["text"])
            except Exception:
                pass

    if notify is None:
        try:
            import calls
            notify = calls.NOTIFY
        except Exception:
            notify = None
    t = threading.Thread(target=work, daemon=True, name="friday-callsetup")
    t.start()
    if wait:
        t.join()
    return True
