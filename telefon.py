"""Telefonu Bağla: telefonu FRIDAY'e tek tıkla bağlar (telefon_bagla.bat çift tıklanınca çalışır).

Adımlar: Tailscale var mı (yoksa sorup winget ile kurar) -> giriş yapılmış mı (yoksa `tailscale up`, tarayıcıda
giriş sayfası açılır) -> bilgisayarın Tailscale adı (Self.DNSName) -> `tailscale serve --bg` ile HTTPS'i
FRIDAY arayüzüne (127.0.0.1:8770) yönlendirir -> FRIDAY_REMOTE_HOSTS / FRIDAY_PWA_HOSTS'u kullanıcı ortamına ve
servis_env.json'a yazar -> kalıcı anahtarı (ui_remote_token.txt) hazırlar -> eşleştirme QR sayfasını açar.

Anahtar ekrana/loga yazılmaz; yalnız geçici klasördeki eşleştirme sayfasında (repo dışı) bulunur.
Kullanım: python telefon.py [--port 8770]          kurulum (etkileşimli)
          python telefon.py --kontrol (--check)  hiçbir şeyi değiştirmeden teşhis: ✓ / ✗ + çözüm
Bilgisayardaki FRIDAY açıkken bağlantıyı remote_health.py dakikada bir denetler ve kendiliğinden onarır.
"""
import argparse
import html
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
ENV_FILE = BASE / "servis_env.json"
ENV_KEYS = ("FRIDAY_REMOTE_HOSTS", "FRIDAY_PWA_HOSTS")
PAIR_FILE = Path(tempfile.gettempdir()) / "friday_telefon" / "eslestir.html"  # anahtar içerir: repo dışında
DEFAULT_PORT = 8770
SERVICE_TASK = "FRIDAY Arka Plan"
LOGIN_WAIT_SEC = 300
POLL_SEC = 2
LINK_RE = re.compile(r"https://login\.tailscale\.com/\S+")
_NOWIN = 0x08000000 if os.name == "nt" else 0


def say(msg=""):
    print(msg, flush=True)


def ask(question, default=True):
    """Evet/hayır sorusu; boş cevap = varsayılan."""
    try:
        ans = input(f"{question} [{'E/h' if default else 'e/H'}] ").strip().lower()
    except EOFError:
        return default
    return default if not ans else ans[0] in ("e", "y")


def _run(args, timeout=20):
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, stdin=subprocess.DEVNULL, creationflags=_NOWIN)


def tailscale_exe():
    from hud import _tailscale_exe
    return _tailscale_exe()


def status(exe):
    """`tailscale status --json` (durdurulmuşken de JSON basar); okunamazsa {}."""
    try:
        out = _run([exe, "status", "--json"], timeout=10).stdout
        data = json.loads(out) if out.strip() else {}
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def dns_name(st):
    return str((st.get("Self") or {}).get("DNSName") or "").rstrip(".").lower()


def is_up(st):
    return st.get("BackendState") == "Running" and bool(dns_name(st))


def install_tailscale(ask_fn=ask):
    say("Tailscale bulunamadı. Telefonun FRIDAY'e her yerden güvenle ulaşması için Tailscale gerekiyor (ücretsiz).")
    if not ask_fn("Tailscale şimdi kurulsun mu?"):
        return None
    if not shutil.which("winget"):
        say("winget bulunamadı. Açılan sayfadan Tailscale'i kurup bu pencereyi yeniden çalıştırın.")
        webbrowser.open("https://tailscale.com/download/windows")
        return None
    say("Kuruluyor (Windows izin isterse 'Evet' deyin)...")
    subprocess.run(["winget", "install", "-e", "--id", "Tailscale.Tailscale"])
    for _ in range(30):  # kurulumdan sonra tailscale.exe ve servisi birkaç saniyede gelir
        exe = tailscale_exe()
        if exe:
            return exe
        time.sleep(1)
    say("Tailscale kurulamadı ya da bulunamadı. https://tailscale.com/download/windows adresinden elle kurun.")
    return None


def run_with_link(args, done, timeout):
    """Komutu çalıştırır; çıktısında Tailscale giriş/izin bağlantısı çıkarsa tarayıcıda açar. done() doğru olana,
    komut bitip done() doğru olana ya da süre dolana kadar bekler. done() sonucunu döndürür."""
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                text=True, encoding="utf-8", errors="replace", creationflags=_NOWIN)
    except OSError as e:
        say(f"Çalıştırılamadı: {e}")
        return done()
    opened = []

    def reader():
        for line in proc.stdout:
            m = LINK_RE.search(line)
            if m and not opened:
                opened.append(m.group(0))
                say("Tarayıcıda Tailscale sayfası açılıyor; oradaki adımı tamamlayın (giriş / onay).")
                webbrowser.open(m.group(0))
    threading.Thread(target=reader, daemon=True).start()
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if done():
                return True
            if proc.poll() is not None and not opened:
                break  # komut bitti, açılacak sayfa yok: beklemeye gerek yok
            time.sleep(POLL_SEC)
        return done()
    finally:
        if proc.poll() is None:
            proc.terminate()


def login(exe):
    say("Tailscale'e giriş yapılmamış. Tarayıcıda giriş sayfası açılacak; telefonda da AYNI hesabı kullanın.")
    ok = run_with_link([exe, "up"], lambda: is_up(status(exe)), LOGIN_WAIT_SEC)
    if not ok:
        say("Giriş tamamlanmadı. Saat yanındaki Tailscale simgesine sağ tıklayıp 'Log in' seçin, sonra tekrar deneyin.")
    return ok


def serve_target(port):
    return f"http://127.0.0.1:{port}"


def serve_proxy(exe, host):
    """https://<host> kökünün yönlendiği adres ("" = yönlendirme yok); `serve status` okunamazsa None."""
    try:
        data = json.loads(_run([exe, "serve", "status", "--json"], timeout=10).stdout or "{}")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    web = (data.get("Web") or {}) if isinstance(data, dict) else {}
    handlers = (web.get(f"{host}:443") or {}).get("Handlers") or {}
    return str((handlers.get("/") or {}).get("Proxy") or "")


def serve_ok(exe, host, port):
    """HTTPS (443) kökü zaten FRIDAY arayüzüne mi yönleniyor?"""
    return serve_proxy(exe, host) == serve_target(port)


def repair_serve(exe, host, port):
    """Etkileşimsiz `tailscale serve --bg` (sağlık izleyicisi): tarayıcı açmaz, soru sormaz, en çok 30 sn bekler.
    Tailscale onay sayfası isterse (HTTPS kapalı) başarısız döner; kullanıcı telefon_bagla.bat'ı çalıştırmalı."""
    try:
        _run([exe, "serve", "--bg", serve_target(port)], timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return serve_ok(exe, host, port)


def tailscale_up(exe):
    """Oturum açıkken kapatılmış bağlantıyı (BackendState "Stopped") yeniden açar; yeniden giriş İSTEMEZ.
    (ok, çıktı) döndürür. Giriş gerekiyorsa çağrılmamalı (tarayıcı bağlantısı bekleyip takılırdı)."""
    try:
        r = _run([exe, "up", "--timeout=20s"], timeout=35)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    return r.returncode == 0, (r.stdout or "") + (getattr(r, "stderr", "") or "")


SERVICE_NAME = "Tailscale"
_SC_STATE = re.compile(r"\b\d+\s+(RUNNING|STOPPED|START_PENDING|STOP_PENDING|PAUSED)\b")


def service_state():
    """Windows "Tailscale" hizmetinin durumu: "RUNNING" / "STOPPED" / ..., hizmet yoksa "MISSING", okunamazsa None."""
    if os.name != "nt":
        return None
    try:
        r = _run(["sc", "query", SERVICE_NAME], timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode == 1060:  # ERROR_SERVICE_DOES_NOT_EXIST
        return "MISSING"
    m = _SC_STATE.search(r.stdout or "")
    return m.group(1) if m else None


def start_service():
    """Durmuş Tailscale hizmetini başlatmayı dener (genelde yönetici izni ister; yoksa False)."""
    if os.name != "nt":
        return False
    try:
        return _run(["sc", "start", SERVICE_NAME], timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


_IN_USE = re.compile(r"already in use by ([^\s,]+)", re.I)


def in_use_by(exe):
    """Tailscale başka bir Windows hesabına kilitliyse o hesabın adı (ör. 'PC\ali'), değilse ''.
    Windows'ta Tailscale ilk giren hesaba bağlanır; diğer hesaplardan 'already in use by' hatası alınır."""
    try:
        r = _run([exe, "status"], timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    m = _IN_USE.search((r.stdout or "") + (getattr(r, "stderr", "") or ""))
    return m.group(1) if m else ""


def set_unattended(exe):
    """Oturum kapansa / başka hesap girse de Tailscale çalışmaya devam etsin (Windows 'Unattended mode')."""
    try:
        return _run([exe, "set", "--unattended=true"], timeout=15).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


_FIX_PS = r"""$ErrorActionPreference = 'SilentlyContinue'
$u = '__USER__'
if ($u) {
  foreach ($l in (quser $u 2>$null | Select-Object -Skip 1)) {
    $id = ($l.Trim() -split '\s+') | Where-Object { $_ -match '^\d+$' } | Select-Object -First 1
    if ($id) { logoff $id }
  }
}
New-Item -Path 'HKLM:\SOFTWARE\Policies\Tailscale' -Force | Out-Null
Set-ItemProperty -Path 'HKLM:\SOFTWARE\Policies\Tailscale' -Name 'UnattendedMode' -Value 'always' -Type String
Start-Sleep 3
Restart-Service Tailscale -Force
"""


def fix_multi_user(owner, wait=12):
    """Tek yönetici onayıyla (UAC): Tailscale'i kilitleyen diğer hesabın oturumunu kapatır, 'Unattended' ilkesini
    açar (yeniden başlatmalarda da hesaba kilitlenmesin) ve hizmeti yeniden başlatır. Başarıda True."""
    if os.name != "nt":
        return False
    user = re.sub(r"[^\w.\- ]", "", str(owner or "").split("\\")[-1]).strip()
    if user.lower() == os.environ.get("USERNAME", "").lower():
        user = ""  # kendi oturumumuzu asla kapatma
    path = Path(tempfile.gettempdir()) / "friday_tailscale_fix.ps1"
    path.write_text(_FIX_PS.replace("__USER__", user), encoding="utf-8-sig")
    cmd = ("$p = Start-Process powershell -Verb RunAs -Wait -PassThru -ArgumentList "
           f"'-NoProfile -ExecutionPolicy Bypass -File \"{path}\"'; exit $p.ExitCode")
    try:
        r = _run(["powershell", "-NoProfile", "-Command", cmd], timeout=180)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if r.returncode != 0:  # UAC reddedildi
        return False
    exe = tailscale_exe()
    for _ in range(max(1, wait)):
        time.sleep(1)
        if exe and not in_use_by(exe) and status(exe):
            return True
    return False


ADMIN_URL = "https://login.tailscale.com/admin/machines"
KEY_TIP = (f"Kalıcı çözüm: {ADMIN_URL} sayfasında bu bilgisayarın satırındaki ⋯ menüsünden "
           "'Disable key expiry' seçin (telefon için de aynısını yapın).")


def key_days_left(st, now=None):
    """Bu cihazın Tailscale anahtarının dolmasına kalan gün (kesirli; geçmişse <= 0). Süre kapalıysa None."""
    me = st.get("Self") or {}
    if me.get("Expired"):
        return 0.0
    raw = str(me.get("KeyExpiry") or "")
    if not raw or raw.startswith("0001-"):
        return None
    try:
        exp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return (exp - now).total_seconds() / 86400


_HEX = re.compile(r"0x([0-9a-fA-F]{8})")


def sleep_ac_seconds():
    """Prizdeyken uykuya geçme süresi (sn; 0 = hiç uyumaz). Okunamazsa None. powercfg çıktısı dile göre değişir:
    son iki onaltılık değer sırasıyla AC ve DC ayarıdır."""
    if os.name != "nt":
        return None
    try:
        out = _run(["powercfg", "/query", "SCHEME_CURRENT", "SUB_SLEEP", "STANDBYIDLE"], timeout=10).stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return None
    vals = _HEX.findall(out)
    return int(vals[-2], 16) if len(vals) >= 5 else None


def disable_sleep_ac():
    """Yalnız kullanıcı kurulumda "evet" derse: prizdeyken uykuyu kapatır."""
    try:
        return _run(["powercfg", "/change", "standby-timeout-ac", "0"], timeout=15).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def ensure_serve(exe, host, port):
    if serve_ok(exe, host, port):
        return True
    say(f"HTTPS yönlendirmesi açılıyor: https://{host} -> FRIDAY ({serve_target(port)})")
    return run_with_link([exe, "serve", "--bg", serve_target(port)], lambda: serve_ok(exe, host, port), 180)


def merge_hosts(old, host):
    items = [h.strip() for h in str(old or "").split(",") if h.strip()]
    if host.lower() not in {h.lower() for h in items}:
        items.append(host)
    return ",".join(items)


def write_env_file(host, env_file=None):
    """servis_env.json'a (arka plan servisi okur) adresi ekler; diğer anahtarlar korunur. Değiştiyse True."""
    env_file = Path(env_file or ENV_FILE)
    try:
        data = json.loads(env_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    new = {**data, **{k: merge_hosts(data.get(k), host) for k in ENV_KEYS}}
    if new == data:
        return False
    env_file.write_text(json.dumps(new, ensure_ascii=False, indent=2), encoding="utf-8")
    return True


def write_user_env(host):
    """Kullanıcı ortam değişkenlerine yazar (tepsideki FRIDAY bunları okur). Değiştiyse True."""
    if os.name != "nt":
        return False
    import ctypes
    import winreg
    changed = False
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0,
                        winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
        for name in ENV_KEYS:
            try:
                old = str(winreg.QueryValueEx(k, name)[0])
            except OSError:
                old = ""
            new = merge_hosts(old, host)
            if new != old:
                winreg.SetValueEx(k, name, 0, winreg.REG_SZ, new)
                changed = True
    if changed:  # yeni açılan programlar (Gezgin'den başlatılan FRIDAY) değişikliği görsün
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, None)
    return changed


def ensure_token(host):
    """ui._session_token ile aynı kalıcı anahtar (ui_remote_token.txt): FRIDAY yeniden açılınca bunu kullanır."""
    for k in ENV_KEYS:
        os.environ[k] = merge_hosts(os.environ.get(k), host)
    import ui
    return ui._session_token()


def pair_url(host, token):
    return f"https://{host}/?t={token}"  # ui.remote_url ile aynı biçim


def ensure_qrcode():
    try:
        import qrcode  # noqa: F401
        return True
    except ImportError:
        pass
    say("QR kod paketi (qrcode) kuruluyor...")
    try:
        r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "qrcode"], timeout=180)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def qr_svg(text):
    """Metnin QR kodu (SVG, internetsiz). qrcode paketi yoksa None."""
    try:
        import qrcode
        from qrcode.constants import ERROR_CORRECT_M
    except ImportError:
        return None
    q = qrcode.QRCode(error_correction=ERROR_CORRECT_M, border=4)
    q.add_data(text)
    q.make(fit=True)
    m = q.get_matrix()
    n = len(m)
    d = "".join(f"M{x} {y}h1v1h-1z" for y, row in enumerate(m) for x, v in enumerate(row) if v)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" shape-rendering="crispEdges">'
            f'<rect width="{n}" height="{n}" fill="#fff"/><path d="{d}" fill="#000"/></svg>')


def pair_html(url):
    svg = qr_svg(url) or ('<p class="warn">QR kod oluşturulamadı (qrcode paketi yok). '
                          'Aşağıdaki bağlantıyı kopyalayıp telefona gönderin.</p>')
    u = html.escape(url, quote=True)
    return f"""<!doctype html>
<html lang="tr"><head><meta charset="utf-8"><meta name="referrer" content="no-referrer">
<title>FRIDAY - Telefonu Bağla</title>
<style>
body{{font-family:Segoe UI,sans-serif;background:#0f1115;color:#e8e8e8;margin:0;padding:24px;text-align:center}}
h1{{margin:4px 0 16px}} .qr{{background:#fff;display:inline-block;padding:12px;border-radius:12px}}
.qr svg{{width:min(70vmin,420px);height:auto;display:block}}
.link{{display:flex;gap:8px;justify-content:center;margin:18px auto;max-width:720px}}
input{{flex:1;padding:10px;border-radius:8px;border:1px solid #444;background:#1a1d24;color:#e8e8e8;font-size:14px}}
button{{padding:10px 18px;border:0;border-radius:8px;background:#2f7cf6;color:#fff;font-size:15px;cursor:pointer}}
ol{{text-align:left;max-width:560px;margin:16px auto;font-size:17px;line-height:1.7}} .warn{{color:#f0b429}}
small{{color:#999}}
</style></head><body>
<h1>Telefonu FRIDAY'e Bağla</h1>
<div class="qr">{svg}</div>
<div class="link"><input id="u" readonly value="{u}"><button id="c" type="button">Kopyala</button></div>
<ol>
<li>Telefona <b>Tailscale</b> uygulamasını kur ve bilgisayardaki <b>aynı hesapla</b> giriş yap.</li>
<li><b>FRIDAY</b> uygulamasını kur (FRIDAY.apk).</li>
<li>FRIDAY'i aç ve <b>"QR tara"</b>ya bas, bu kodu okut.</li>
</ol>
<small>Bu sayfa gizli bağlantı anahtarını içerir; kimseyle paylaşmayın. Bağlandıktan sonra kapatabilirsiniz.</small>
<script>
document.getElementById('c').onclick = async () => {{
  const i = document.getElementById('u'), b = document.getElementById('c');
  try {{ await navigator.clipboard.writeText(i.value); }} catch (e) {{ i.select(); document.execCommand('copy'); }}
  b.textContent = 'Kopyalandı';
  setTimeout(() => {{ b.textContent = 'Kopyala'; }}, 2000);
}};
</script>
</body></html>
"""


def write_pair_page(url, path=None):
    path = Path(path or PAIR_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(pair_html(url), encoding="utf-8")
    return path


def friday_running(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def service_installed():
    if os.name != "nt":
        return False
    try:
        return _run(["schtasks", "/query", "/tn", SERVICE_TASK], timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def start_friday():
    bat = BASE / "start_friday.bat"
    if bat.is_file():
        subprocess.Popen(["cmd", "/c", str(bat)], cwd=str(BASE), creationflags=_NOWIN)
        return True
    return False


def read_user_env():
    """Kullanıcı ortamındaki (kayıt defteri) FRIDAY_REMOTE_HOSTS / FRIDAY_PWA_HOSTS değerleri."""
    if os.name != "nt":
        return []
    import winreg
    out = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            for name in ENV_KEYS:
                try:
                    out.append(str(winreg.QueryValueEx(k, name)[0]))
                except OSError:
                    pass
    except OSError:
        pass
    return out


def configured_hosts(env_file=None):
    """FRIDAY'in kabul edeceği uzak adresler: bu sürecin ortamı + servis_env.json + kullanıcı ortamı."""
    vals = [os.environ.get(k, "") for k in ENV_KEYS] + read_user_env()
    try:
        data = json.loads(Path(env_file or ENV_FILE).read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            vals += [str(data.get(k) or "") for k in ENV_KEYS]
    except (OSError, ValueError):
        pass
    return {h.strip().lower() for v in vals for h in str(v).split(",") if h.strip()}


KEY_WARN_DAYS = 14
ANSWERS = (200, 501)  # 501: HEAD bilmeyen eski FRIDAY de cevap vermiş sayılır


def probe(url, timeout=5.0):
    """HEAD <url>: (HTTP kodu, None) ya da bağlanılamazsa (None, kısa hata). Sistem vekil sunucusu kullanılmaz."""
    import urllib.error
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(urllib.request.Request(url, method="HEAD"), timeout=timeout) as r:
            return r.status, None
    except urllib.error.HTTPError as e:
        return e.code, None
    except (urllib.error.URLError, OSError, ValueError) as e:
        return None, str(getattr(e, "reason", e))[:120]


def check(port=DEFAULT_PORT, now=None):
    """telefon_bagla.bat --kontrol: etkileşimsiz teşhis. Her adım ✓ / ✗ (+ çözüm) ya da ! (uyarı). Sorun yoksa 0."""
    say("=== FRIDAY: Telefon bağlantısı kontrolü ===\n")
    bad = 0

    def line(ok, text, hint="", warn=False):
        nonlocal bad
        say(f"  {'✓' if ok else ('!' if warn else '✗')} {text}")
        if not ok:
            bad += 0 if warn else 1
            if hint:
                say(f"      → {hint}")

    exe = tailscale_exe()
    line(bool(exe), "Tailscale kurulu", "telefon_bagla.bat'ı çalıştırıp kurun (ya da https://tailscale.com/download/windows).")
    svc = service_state() if exe else None
    if svc is not None:
        line(svc == "RUNNING", f"Tailscale hizmeti çalışıyor (durum: {svc})",
             "Başlat menüsünden Tailscale'i açın ya da bilgisayarı yeniden başlatın.")
    owner = in_use_by(exe) if exe else ""
    if owner:
        line(False, f"Tailscale bu Windows hesabından kullanılabiliyor (şu an '{owner}' hesabına kilitli)",
             "telefon_bagla.bat --duzelt (bir yönetici onayı; diğer hesabın oturumu kapatılır).")
    st = status(exe) if exe else {}
    state = str(st.get("BackendState") or "okunamadı")
    host = dns_name(st)
    hint = {"NeedsLogin": "Oturum kapalı: telefon_bagla.bat'ı çalıştırıp yeniden giriş yapın.",
            "NeedsMachineAuth": f"Bu bilgisayar onay bekliyor: {ADMIN_URL} sayfasında onaylayın.",
            "Stopped": "Saat yanındaki Tailscale simgesine tıklayıp 'Connect' seçin."}.get(
        state, "Tailscale'i açın; düzelmezse telefon_bagla.bat'ı çalıştırın.")
    line(is_up(st), f"Tailscale bağlı (durum: {state})" + (f", adres: {host}" if host else ""), hint)
    days = key_days_left(st, now) if st else None
    if st:
        if days is None:
            line(True, "Tailscale anahtar süresi kapalı (bağlantı kendiliğinden düşmez)")
        else:
            line(days > KEY_WARN_DAYS, "Tailscale anahtarının süresi doldu" if days <= 0
                 else f"Tailscale anahtarı {int(days)} gün daha geçerli", KEY_TIP)
    if host:
        line(host in configured_hosts(), f"FRIDAY_REMOTE_HOSTS bu adresi içeriyor ({host})",
             "Adres değişmiş olabilir: telefon_bagla.bat'ı çalıştırın ve telefonu yeniden eşleştirin.")
        proxy = serve_proxy(exe, host)
        line(proxy == serve_target(port), f"HTTPS yönlendirmesi: https://{host} → "
             + (proxy or ("okunamadı" if proxy is None else "yok")),
             "telefon_bagla.bat'ı çalıştırın (Tailscale panelinde MagicDNS ve HTTPS Certificates açık olmalı).")
    code, err = probe(f"http://127.0.0.1:{port}/", 3)
    line(code in ANSWERS, f"FRIDAY bu bilgisayarda cevap veriyor (127.0.0.1:{port})"
         + ("" if code in ANSWERS else f": {err or code}"),
         "FRIDAY kapalı: masaüstündeki FRIDAY'i ya da start_friday.bat'ı açın.")
    if host:
        code, err = probe(f"https://{host}/", 8)
        rhint = {403: "FRIDAY bu adresi henüz tanımıyor: FRIDAY'i kapatıp yeniden açın.",
                 502: "Yönlendirme var ama FRIDAY cevap vermiyor: FRIDAY'i başlatın.",
                 503: "Yönlendirme var ama FRIDAY cevap vermiyor: FRIDAY'i başlatın.",
                 504: "Yönlendirme var ama FRIDAY cevap vermiyor: FRIDAY'i başlatın."}.get(
            code, "Tailscale bağlantısını ve HTTPS sertifikasını kontrol edin; telefon_bagla.bat'ı çalıştırın.")
        line(code in ANSWERS, f"FRIDAY Tailscale adresinden cevap veriyor (https://{host})"
             + ("" if code in ANSWERS else f": {err or ('HTTP ' + str(code))}"), rhint)
    secs = sleep_ac_seconds()
    if secs is not None:
        line(secs == 0, "Bilgisayar prizdeyken uykuya geçmiyor" if secs == 0 else
             f"Bilgisayar prizdeyken {max(1, secs // 60)} dk sonra uykuya geçiyor: uyuyan bilgisayara telefon ulaşamaz",
             "Ayarlar > Sistem > Güç ve pil > Ekran ve uyku > prizdeyken uyku: 'Hiçbir zaman'.", warn=True)
    say("")
    say("Her şey yolunda: telefon FRIDAY'e bağlanabilir." if not bad else
        f"{bad} sorun bulundu; yukarıdaki → önerilerini uygulayın.")
    if days is not None:
        say("İpucu (anahtar süresi): " + KEY_TIP)
    say(PHONE_TIP)
    return 0 if not bad else 1


PHONE_TIP = ("Telefonda: Ayarlar > Ağ ve internet > VPN > Tailscale ⚙ > 'Her zaman açık VPN' (Always-on VPN) açılırsa "
             "Tailscale kendiliğinden kapanmaz.")


def connect(port=DEFAULT_PORT, ask_fn=ask, open_page=True):
    say("=== FRIDAY: Telefonu Bağla ===\n")
    exe = tailscale_exe() or install_tailscale(ask_fn)
    if not exe:
        return 1
    say("[1/5] Tailscale bulundu.")
    owner = in_use_by(exe)
    if owner:
        say(f"Tailscale şu an başka bir Windows hesabına ('{owner}') kilitli; bu hesaptan kullanılamıyor.")
        if not ask_fn(f"'{owner}' oturumu kapatılıp Tailscale bu hesaba bağlansın mı? (bir yönetici onayı istenir)"):
            return 1
        if not fix_multi_user(owner):
            say("Düzeltilemedi (yönetici onayı verilmedi ya da Tailscale yanıt vermedi). Diğer hesaptan çıkış yapıp "
                "bu pencereyi yeniden çalıştırın.")
            return 1
    st = status(exe)
    if not is_up(st):
        if not login(exe):
            return 1
        st = status(exe)
    host = dns_name(st)
    set_unattended(exe)  # oturum kapansa / başka hesap girse de bağlantı kopmasın
    say(f"[2/5] Tailscale bağlı. Bilgisayarın adresi: {host}")

    if not ensure_serve(exe, host, port):
        say("HTTPS yönlendirmesi açılamadı. Tailscale yönetim panelinde (login.tailscale.com > DNS) "
            "'MagicDNS' ve 'HTTPS Certificates' açık olmalı. Açıp bu pencereyi yeniden çalıştırın.")
        return 1
    say(f"[3/5] https://{host} artık FRIDAY'e yönleniyor.")

    changed = write_env_file(host)
    try:
        changed = write_user_env(host) or changed
    except OSError as e:
        say(f"Uyarı: kullanıcı ortam değişkeni yazılamadı ({e}).")
    token = ensure_token(host)
    say("[4/5] FRIDAY uzaktan erişim ayarı kaydedildi" + (" (yeni)." if changed else " (zaten vardı)."))

    url = pair_url(host, token)
    ensure_qrcode()
    page = write_pair_page(url)
    if open_page:
        webbrowser.open(page.as_uri())
    say("[5/5] Eşleştirme sayfası açıldı: telefondaki FRIDAY uygulamasıyla QR kodu okutun.\n")

    if friday_running(port):
        if changed:
            say("ÖNEMLİ: FRIDAY şu an açık. Yeni ayarın geçerli olması için FRIDAY'i kapatıp yeniden açın "
                "(saat yanındaki FRIDAY simgesi > Çıkış, sonra masaüstündeki FRIDAY).")
    elif ask_fn("FRIDAY şu an kapalı. Şimdi başlatılsın mı?"):
        say("FRIDAY başlatılıyor..." if start_friday() else "start_friday.bat bulunamadı.")
    if changed and service_installed():
        say("Arka plan servisi yeni ayarı bir sonraki başlangıcında kendiliğinden okur.")

    days = key_days_left(st)
    if days is not None:
        say(f"\nİPUCU: Bu bilgisayarın Tailscale anahtarı {max(0, int(days))} gün sonra doluyor; dolunca telefon "
            "bağlantısı kopar. " + KEY_TIP)
    secs = sleep_ac_seconds()
    if secs:
        say(f"\nUYARI: Bilgisayar prizdeyken {max(1, secs // 60)} dk sonra uykuya geçiyor; uyuyan bilgisayara "
            "telefon ulaşamaz.")
        if ask_fn("Bilgisayar prizdeyken hiç uykuya geçmesin mi? (ekran yine kapanır)", False):
            say("Tamam: prizdeyken uyku kapatıldı." if disable_sleep_ac() else
                "Ayar değiştirilemedi: Ayarlar > Sistem > Güç ve pil > Ekran ve uyku'dan elle kapatın.")
    say("\n" + PHONE_TIP)
    say("Bağlantıyı istediğiniz zaman denetlemek için: telefon_bagla.bat --kontrol")
    say("Sorun olursa: docs/TELEFON_KURULUMU.md")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="FRIDAY: telefonu bağla (Tailscale + QR)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="FRIDAY arayüz portu (varsayılan 8770)")
    ap.add_argument("--check", "--kontrol", action="store_true",
                    help="hiçbir şeyi değiştirmeden bağlantıyı denetler (✓ / ✗ + çözüm)")
    ap.add_argument("--fix", "--duzelt", action="store_true",
                    help="Tailscale başka bir Windows hesabına kilitliyse düzeltir (bir yönetici onayı)")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # ✓ / ✗ yönlendirilmiş çıktıda (cp1254) hata vermesin
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    try:
        if args.check:
            return check(args.port)
        if args.fix:
            exe = tailscale_exe()
            owner = in_use_by(exe) if exe else ""
            if not owner:
                say("Tailscale zaten bu hesaptan kullanılabiliyor; düzeltilecek bir şey yok.")
                if exe:
                    set_unattended(exe)
                return 0
            ok = fix_multi_user(owner)
            say("Düzeltildi: Tailscale artık bu hesapta ve yeniden başlatmalarda da açık kalacak." if ok else
                "Düzeltilemedi: yönetici onayı verilmedi ya da Tailscale yanıt vermedi.")
            return 0 if ok else 1
        return connect(args.port)
    except KeyboardInterrupt:
        say("\nİptal edildi.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
