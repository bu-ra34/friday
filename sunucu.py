"""FRIDAY sunucu modu: hep açık küçük bir Linux sunucuda (ör. Oracle Ampere A1) çalışan, bilgisayar kapalıyken telefondan
yazılan, cevabı Claude'dan (sahibin kendi Claude Code girişi, claudebrain.py) veren FRIDAY.

    python3 sunucu.py                 sunucuyu başlatır (yalnız 127.0.0.1; dışarıya Tailscale açar)
    python3 sunucu.py baglanti        telefonda açılacak adresi yazar
    python3 sunucu.py kod             yeni cihaz için 10 dakikalık, tek kullanımlık giriş kodu üretir
    python3 sunucu.py cihazlar        girişli cihazlar
    python3 sunucu.py sil <no|hepsi>  cihazın girişini kaldırır (açık bağlantısı da kesilir)
    python3 sunucu.py kontrol         kurulum denetimi

Bilgisayardaki FRIDAY'den farkları:
- Yerel model aranmaz; ekran, kamera, ses, pencere, terminal, Python ve dosya araçları HİÇ yüklenmez (ARACLAR listesi
  dışındaki her araç silinir). Sunucuda Claude girişi durduğu için buraya komut çalıştıran bir araç eklenmemeli.
- Giriş iki adımlı: adresteki uzun anahtar (?t=) + cihaz başına bir kez girilen kod. Kodsuz cihaza sayfa bile verilmez.
- Yalnız Python standart kütüphanesi; pip paketi gerekmez.

Windows'taki FRIDAY bu dosyayı hiç yüklemez.
"""
import contextlib
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import socket
import sys
import threading
import time
import types
import urllib.parse
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
VERI = Path(os.environ.get("FRIDAY_SUNUCU_VERI") or Path.home() / ".friday-sunucu")
CEREZ = "__Host-friday"
CEREZ_OMRU = 180 * 86400
KOD_SURE = 600   # sn
KOD_HAK = 5      # yanlış deneme; dolunca kod ölür, yenisi sunucudan üretilir
CIHAZ_EN_COK = 10

ARACLAR = {"remember", "recall", "who_what", "web_search", "read_url", "search_history",
           "goal_add", "goal_log", "goal_status", "my_capabilities"}
ISLEMLER = {"chat_list", "chat_new", "chat_resume", "chat_rename", "chat_delete", "effort_get", "effort_set",
            "claude_status"}
GET_YOLLARI = {"/api/events", "/api/memory", "/api/hud/weather", "/api/hud/fx", "/api/hud/news", "/api/hud/layout",
               "/api/hud/commands"}
POST_YOLLARI = {"/api/send", "/api/stop", "/api/confirm", "/api/feedback", "/api/memory/update", "/api/memory/delete",
                "/api/action", "/api/hud/layout"}
YOK = "Bu özellik sunucudaki FRIDAY'de yok; bilgisayardaki FRIDAY'de var."

SISTEM = """You are FRIDAY, the user's personal assistant. The user is your creator.
The current date and time is given in brackets at the end of each user message ("[Şu an: ...]"); the user did not
type it, never mention or repeat it unless asked. Your training data is older than this; use web_search for anything recent.
LANGUAGE RULE: Always reply ONLY in Turkish.

ABOUT THIS COPY OF YOU:
- You are the server copy of FRIDAY. The user reaches you from their phone while their own computer is off.
- You run on a small always-on Linux server, NOT on the user's computer. You cannot see or control that computer, its
  files, screen, camera, music or programs, and you have no mail, calendar, reminder, alarm or phone tools here. If asked,
  say in one sentence that this needs the FRIDAY on their computer, then offer what you can do here.
- You have a separate memory from the FRIDAY on the computer: you only know the facts listed below and what was said here.
- When asked what you can do, call `my_capabilities`.

STYLE:
- Be short and direct: the user reads on a phone. No emojis. No long bullet lists unless asked.
- Do not end every reply with a question like "Ne yapmak istersiniz?". Just answer and stop.
- Be honest and critical when evaluating anything, including yourself.
- After an action, confirm in ONE short sentence with evidence from the tool result. If it failed, say so and why.

PREFERENCES: Known facts about how the user wants to be addressed or treated are absolute rules.

TOOL RULES:
- When the user tells you something lasting about themselves (name, job, preferences, projects, habits), call `remember`
  with a short Turkish sentence. Never re-save something already in the known facts below.
- When the user asks a question about themselves, answer directly from the known facts.
- For past conversations call `recall` first; answer only from what it returns.
- For current or unknown information: `web_search`, then `read_url` on the 1-2 best results, then answer only from what
  you read and name the sources.
- NEVER invent tool results.

Known facts about the user:
{facts}"""

YETENEKLER = ("Sunucudaki FRIDAY (bilgisayar kapalıyken de açık):\n- sohbet, soru cevap, yazı yazma, çeviri, kod açıklama\n"
              "- internette arama ve sayfa okuma\n- söylediklerini hatırlama, eski sohbetlerde arama, hedef takibi\n"
              "- saat, döviz, hava, namaz vakti\nBurada olmayanlar: bilgisayarı ve dosyaları yönetme, ekran, kamera, müzik, "
              "mail, takvim, hatırlatma, telefon işlemleri. Bunlar bilgisayardaki FRIDAY'de.")

F = None   # friday modülü (yukle)
ui = None  # ui modülü (yukle)


# --- dosyalar -----------------------------------------------------------------------------------------------------
def _yaz(ad, veri):
    """0600 ile, yarım kalmadan yazar."""
    VERI.mkdir(parents=True, exist_ok=True, mode=0o700)
    gecici = VERI / f".{ad}.{os.getpid()}.{threading.get_ident()}"
    with os.fdopen(os.open(gecici, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(veri, f, ensure_ascii=False)
    os.replace(gecici, VERI / ad)


def _oku(ad, yoksa):
    try:
        return json.loads((VERI / ad).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return yoksa


@contextlib.contextmanager
def _kilit():
    """Komut satırı ile çalışan sunucu aynı dosyaları değiştirir: süreçler arası kilit."""
    import fcntl
    VERI.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(os.open(VERI / ".kilit", os.O_RDWR | os.O_CREAT, 0o600), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _ozet(metin):
    return hashlib.sha256(str(metin).encode("utf-8")).hexdigest()


# --- giriş: anahtar (ui.py) + cihaz ------------------------------------------------------------------------------
def kod_uret():
    kod = f"{secrets.randbelow(10 ** 8):08d}"
    with _kilit():
        _yaz("kod.json", {"ozet": _ozet(kod), "bitis": time.time() + KOD_SURE, "hak": KOD_HAK})
    return kod


def kod_kullan(kod):
    """Doğruysa kodu tüketir ve True döner. Yanlış denemede hak düşer; hak ya da süre bitince kod silinir."""
    with _kilit():
        k = _oku("kod.json", None)
        if not k or time.time() > k["bitis"] or k["hak"] <= 0:
            return False
        dogru = hmac.compare_digest(_ozet("".join(c for c in str(kod) if c.isdigit())), k["ozet"])
        if dogru or k["hak"] <= 1:
            (VERI / "kod.json").unlink(missing_ok=True)
        else:
            _yaz("kod.json", {**k, "hak": k["hak"] - 1})
        return dogru


def cihaz_ekle(ad):
    """Yeni cihaz: çereze konacak gizli değer döner, diskte yalnız özeti durur."""
    gizli = secrets.token_urlsafe(32)
    with _kilit():
        liste = _oku("cihazlar.json", [])
        no = max((c["no"] for c in liste), default=0) + 1
        liste.append({"no": no, "ozet": _ozet(gizli), "ad": ad[:80], "eklendi": time.strftime("%d.%m.%Y %H:%M")})
        _yaz("cihazlar.json", liste[-CIHAZ_EN_COK:])
    return gizli


def cihaz_sil(hangi):
    with _kilit():
        liste = _oku("cihazlar.json", [])
        kalan = [] if hangi == "hepsi" else [c for c in liste if str(c["no"]) != str(hangi)]
        _yaz("cihazlar.json", kalan)
        _yaz("silme.json", secrets.token_hex(8))  # çalışan sunucu açık akışları kessin (_cihaz_izle)
    return len(liste) - len(kalan)


def cihaz_mi(gizli):
    if not gizli:
        return False
    o = _ozet(gizli)
    return any(hmac.compare_digest(o, c["ozet"]) for c in _oku("cihazlar.json", []))


GIRIS = """<!doctype html><html lang="tr"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>FRIDAY</title><style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0b0d10;color:#e8e6e1;font:17px/1.5 system-ui,sans-serif}
form{width:min(20rem,86vw)}h1{letter-spacing:.2em;font-size:1.4rem;color:#e9b949;margin:0 0 .5rem}label{display:block;margin-bottom:.8rem}
input,button{box-sizing:border-box;width:100%;font:inherit;padding:.8rem;border-radius:.7rem;border:1px solid #4a4f57}
input{background:#15181d;color:inherit;font-size:1.5rem;letter-spacing:.25em;text-align:center}
button{margin-top:.8rem;background:#e9b949;color:#14110a;font-weight:700;border:0}p{min-height:3em;color:#ffb4a8}</style>
<form><h1>FRIDAY</h1><label for="k">Sunucuda üretilen 8 haneli kodu gir. Bu cihazda bir kez sorulur.</label>
<input id="k" inputmode="numeric" autocomplete="one-time-code" maxlength="9" required autofocus><button>Giriş yap</button><p role="alert"></p></form>
<script>document.forms[0].onsubmit=async e=>{e.preventDefault();const p=document.querySelector('p');p.textContent='';
try{const r=await fetch('/api/cihaz',{method:'POST',headers:{'X-Friday-Token':new URLSearchParams(location.search).get('t')||'','Content-Type':'application/json'},body:JSON.stringify({kod:document.getElementById('k').value})});
if(r.ok)location.reload();else p.textContent=(await r.json()).error}catch(_){p.textContent='Sunucuya ulaşılamadı.'}}</script></html>"""


def _kapi_sinifi():
    """ui._Handler'ın önüne giriş kapısını koyan işleyici: önce cihaz çerezi, sonra ui.py'nin kendi denetimleri
    (Host, Origin, anahtar). Listede olmayan uçlar 404: PC'ye özel hiçbir uç dışarıdan görünmez."""

    class Kapi(ui._Handler):
        def _cihaz(self):
            for parca in (self.headers.get("Cookie") or "").split(";"):
                ad, _, deger = parca.strip().partition("=")
                if ad == CEREZ:
                    return cihaz_mi(deger)
            return False

        def do_GET(self):
            if not self._host_ok():
                return self._deny()
            yol = urllib.parse.urlsplit(self.path).path
            if yol in ("/", "/index.html"):
                sayfa = _sayfa() if self._cihaz() else GIRIS.encode("utf-8")
                return self._send(200, sayfa, "text/html; charset=utf-8")
            if not self._cihaz():
                return self._deny()
            if yol in GET_YOLLARI or yol.startswith("/api/media/"):
                return super().do_GET()
            return self._json(404, {"ok": False, "error": YOK})

        def do_POST(self):
            yol = urllib.parse.urlsplit(self.path).path
            if yol == "/api/cihaz":
                return self._cihaz_ekle()
            if not self._cihaz():
                self.close_connection = True
                return self._deny()
            if yol not in POST_YOLLARI:
                self.close_connection = True  # gövde okunmadı
                return self._json(404, {"ok": False, "error": YOK})
            return super().do_POST()

        def _cihaz_ekle(self):
            self.close_connection = True
            if not (self._host_ok() and self._origin_ok() and self._token_ok(self.headers.get("X-Friday-Token", ""))):
                return self._deny()
            try:
                n = int(self.headers.get("Content-Length") or 0)
                kod = json.loads(self.rfile.read(n) if 0 < n <= 200 else b"")["kod"]
            except (ValueError, KeyError, TypeError):
                return self._json(400, {"ok": False, "error": "Geçersiz istek."})
            if not kod_kullan(kod):
                return self._json(403, {"ok": False, "error": "Kod yanlış ya da süresi doldu. Beş yanlış denemeden sonra "
                                                              "sunucuda yeni kod üretmen gerekir."})
            gizli = cihaz_ekle(self.headers.get("User-Agent") or "bilinmeyen cihaz")
            govde = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Set-Cookie", f"{CEREZ}={gizli}; Path=/; Max-Age={CEREZ_OMRU}; Secure; HttpOnly; SameSite=Lax")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(govde)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(govde)

    return Kapi


def _sayfa():
    """FRIDAY'in kendi sayfası + sunucu eki (telefonun mikrofonu ve sesi, bu modda olmayan düğmelerin gizlenmesi)."""
    sayfa = ui.PAGE.read_text(encoding="utf-8")
    ek = (BASE / "ui" / "sunucu_ek.html").read_text(encoding="utf-8")
    return sayfa.replace("</head>", ek + "</head>", 1).encode("utf-8")


def _cihaz_izle(aralik=2):
    """Cihaz silinince açık olay akışları da kesilir (yeniden bağlanan silinmiş cihaz kapıda kalır)."""
    son = _oku("silme.json", None)
    while True:
        time.sleep(aralik)
        simdi = _oku("silme.json", None)
        if simdi != son:
            son = simdi
            with ui._lock:
                for q in list(ui._clients):
                    ui._drop(q)


# --- internet: sunucunun iç ağına ve bulut bilgi adresine (169.254.169.254) istek gitmesin --------------------------
class _Yonlendirme(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _dis_adres(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _dis_adres(url):
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError("yalnız http/https adresleri okunur")
    for bilgi in socket.getaddrinfo(p.hostname, p.port or 443, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(bilgi[4][0].split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global or ip.is_multicast:
            raise ValueError("iç ağ adresleri okunmaz")


def http_get(url, data=None):
    """friday.http_get'in sunucu hâli: yalnız dış adresler, en çok 3 MB."""
    _dis_adres(url)
    istek = urllib.request.Request(url, data, {"User-Agent": "Mozilla/5.0 (X11; Linux aarch64)"})
    with urllib.request.build_opener(_Yonlendirme).open(istek, timeout=20) as r:
        govde = r.read(3 * 1024 * 1024)
        if r.headers.get("Content-Encoding") == "gzip" or govde[:2] == b"\x1f\x8b":
            import zlib
            govde = zlib.decompressobj(31).decompress(govde, 6 * 1024 * 1024)
        return govde.decode(r.headers.get_content_charset() or "utf-8", errors="replace")


# --- friday modülünü bu moda uyarlama -------------------------------------------------------------------------------
class _Yok(types.ModuleType):
    """Sunucuda kurulmayan masaüstü paketinin yer tutucusu: içe aktarılır, kullanılırsa açık bir hata verir."""

    def __getattr__(self, ad):
        if ad.startswith("__"):
            raise AttributeError(ad)

        def yok(*_, **__):
            raise RuntimeError(YOK)
        return yok


def yukle():
    """friday'i Linux'ta, masaüstü paketleri olmadan yükler ve sunucu moduna uyarlar (bir kez)."""
    global F, ui
    if F is not None:
        return F
    VERI.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.umask(0o077)
    os.environ.update(FRIDAY_BACKEND="ollama", FRIDAY_DB=str(VERI / "memory.db"), FRIDAY_ROUTE="0")  # llama.cpp aranmaz
    os.environ.setdefault("TZ", "Europe/Istanbul")
    time.tzset()
    for ad in ("pyautogui", "pyperclip", "ground"):
        sys.modules.setdefault(ad, _Yok(ad))
    sys.path.insert(0, str(BASE))
    import friday
    import hud
    import persona
    import quick
    import ui as _ui
    F, ui = friday, _ui
    cb = F.claudebrain

    # dosyalar kod klasörüne değil veri klasörüne
    F.BASE, F.PERF_FILE, cb.WORK, ui.TOKEN_FILE = VERI, VERI / "ayar.json", VERI / "claude", VERI / "anahtar.txt"
    hud.LAYOUT_FILE, hud.CONFIG_FILE, persona.FILE = VERI / "hud_layout.json", VERI / "hud.json", VERI / "kisilik.md"

    # araçlar: izin listesi (yeni bir araç eklenince burada kendiliğinden açılmaz)
    F.TOOLS["my_capabilities"] = lambda topic="": YETENEKLER
    for ad in set(F.TOOLS) - ARACLAR:
        del F.TOOLS[ad]
    F.ALL_TOOL_SPECS[:] = [s for s in F.ALL_TOOL_SPECS if s["function"]["name"] in ARACLAR]
    F.TOOL_SPECS[:] = F.ALL_TOOL_SPECS
    F.skills = None  # beceriler PC araçlarını anlatıyor
    F.CTX = 65536
    F.http_get = http_get
    F.browser_text = lambda url: ""

    # beyin: her model adımı Claude
    ana = cb._prefs
    cb._prefs = lambda: {**ana(), "enabled": True}
    cb.route = lambda: "claude"
    cb.MSG.update({k: v.replace(cb.SWITCH, "") for k, v in cb.MSG.items()})
    cb.MSG["limit"] = "Claude kullanım sınırınız doldu{reset}."
    cb.MSG["login"] = "sunucudaki Claude Code'da oturum açık değil. Kurulum tarifindeki Claude girişi adımını tekrarlayın."
    cb.MSG["missing"] = "sunucuda Claude Code bulunamadı."

    def chat_once(model, messages, tools=None, think=None, on_text=None, slot=None, on_think=None):
        return cb.chat(messages, tools, on_text=on_text, on_think=on_think or (F.ON_THINK if on_text else None),
                       cancelled=F.CANCEL.is_set, effort="low")
    F.chat_once = chat_once

    def build_system(voice_mode=False, user_text=""):
        with F.DB_LOCK:
            satirlar = F.DB.execute("SELECT text FROM facts").fetchall()
        return SISTEM.replace("{facts}", "\n".join(f"- {t}" for (t,) in satirlar) or "(henüz yok)") + persona.block()
    F.build_system = build_system

    def quick_command(user):
        n = F.datetime.now()
        if F.TIME_Q.search(user):
            return f"Efendim, saat {n:%H:%M}."
        if F.DATE_Q.search(user):
            return f"Efendim, bugün {n:%d.%m.%Y} {F.GUNLER[n.weekday()]}."
        return None if quick._SYS_Q.search(user) else quick.answer(user)
    F.quick_command = quick_command
    F.restore_own_window = lambda: None
    return F


def ui_islem(ad, args=None):
    if ad not in ISLEMLER:
        return {"ok": False, "error": YOK, "status": 404}
    return F.ui_action(ad, args)


def baslat(ports=None):
    """Arayüz sunucusu + oturum. Dönüş: Session (testler kullanır)."""
    yukle()
    if not ui.remote_hosts():
        raise SystemExit("FRIDAY_REMOTE_HOSTS boş: sunucunun Tailscale adı gerekli (sunucu/kur.sh yazar).")
    ui._Handler = _kapi_sinifi()
    F.backup_db()
    F.history._db().close()
    ui.start(ports)
    F.UI_EMIT, F.UI_MEDIA, F.UI_SET_HISTORY = ui.emit, ui.add_media, ui.set_history
    F.UI_SET_CHAT = lambda cid, title: ui.emit({"type": "chat", "id": cid, "title": title})
    s = F.Session([{"role": "system", "content": F.build_system()}])
    F.LIVE["session"] = s
    ui.handlers.update(send=lambda metin, brain=None: s.ui_send(metin, "claude"), stop=s.ui_stop, confirm=s.ui_confirm,
                       action=ui_islem)
    threading.Thread(target=s.ui_loop, name="friday-ui-turns", daemon=True).start()
    threading.Thread(target=_cihaz_izle, name="friday-cihaz", daemon=True).start()
    ui.emit({"type": "state", "state": "idle"})
    return s


def kontrol():
    """Kurulum denetimi: (tamam mı, satırlar)."""
    yukle()
    satir = []

    def bak(ok, metin):
        satir.append((bool(ok), metin))
    bak(ui.remote_hosts(), "Sunucunun adı ayarlı: " + (", ".join(sorted(ui.remote_hosts())) or "yok"))
    try:
        F.claudebrain.check(fresh=True)
        bak(True, "Claude Code kurulu ve abonelikle giriş yapılmış")
    except F.claudebrain.ClaudeError as e:
        bak(False, f"Claude: {e}")
    try:
        with socket.create_connection(("127.0.0.1", ui.PORTS[0]), 2):
            bak(True, f"FRIDAY çalışıyor (127.0.0.1:{ui.PORTS[0]})")
    except OSError:
        bak(False, "FRIDAY çalışmıyor")
    bak(_oku("cihazlar.json", []), "Girişli cihaz var")
    return all(ok for ok, _ in satir), satir


def main(argv):
    komut = argv[1] if len(argv) > 1 else "baslat"
    if komut == "baslat":
        baslat(ports=[8770])  # Tailscale bu porta yönlendirir: doluysa başka porta kaçma, hata ver
        print("FRIDAY sunucu modunda hazır (127.0.0.1:8770).", flush=True)
        threading.Event().wait()
    elif komut == "kod":
        k = kod_uret()
        print(f"Giriş kodu: {k[:4]} {k[4:]}  (10 dakika geçerli, bir cihaz için)")
    elif komut == "baglanti":
        yukle()
        ui._token = ui._session_token()
        print(ui.remote_url() or "FRIDAY_REMOTE_HOSTS boş.")
    elif komut == "cihazlar":
        for c in _oku("cihazlar.json", []):
            print(f"{c['no']}. {c['eklendi']}  {c['ad']}")
    elif komut == "sil" and len(argv) > 2:
        print(f"{cihaz_sil(argv[2])} cihazın girişi kaldırıldı.")
    elif komut == "kontrol":
        tamam, satirlar = kontrol()
        print("\n".join(("✓ " if ok else "✗ ") + m for ok, m in satirlar))
        return 0 if tamam else 1
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
