"""Telefon <-> PC köprüsü, telefon tarafı: PHONE_PORT (8781) sunucusu + pc_do aracı + hafıza eşitleme.
Protokol ve güvenlik: bridgeproto.py. ~/friday/bridge_secret.txt yoksa köprü kapalıdır (PC'de `python bridge.py
--init`, sonra `deploy.py --bridge`). PC adresi UDP yayınından; yayın engelliyse FRIDAY_PC_HOST=192.168.x.y."""
import os
import threading
import time
from pathlib import Path

import bridgeproto as proto
import core
from core import tool

HERE = Path(__file__).resolve().parent
SECRET_PATH = Path(os.environ.get("FRIDAY_BRIDGE_SECRET", HERE / proto.SECRET_FILE))
SYNC_MINUTES = 10
STATE = {"server": None, "peer": None, "secret": None}


def _phone():
    import phone  # Termux:API; testlerde sahte modül
    return phone


# --- PC -> telefon işleri (izin listesi; phone.py fonksiyonları) ------------------------------------------------
def _ring(arg=""):
    p = _phone()
    p._run(["termux-vibrate", "-d", "1500", "-f"])
    return p.notify("FRIDAY", arg or "Telefon burada!")


def _alarm(arg):
    if "|" in arg:
        times, label = arg.split("|", 1)
        return _phone().set_alarm(times.strip(), label.strip())
    return _phone().set_alarm(arg)


def _volume(arg=""):
    s = str(arg or "").strip()
    if s == "":
        return _phone().volume()
    if "|" in s:
        stream, level = s.split("|", 1)
        return _phone().volume(level.strip(), stream.strip())
    if s.lower() in _phone().STREAMS:
        return _phone().volume("", s)
    return _phone().volume(s, "music")


def _vibrate(arg=""):
    try:
        ms = int(str(arg or "").strip() or 400)
    except ValueError:
        ms = 400
    ms = max(50, min(5000, ms))
    ok, out = _phone()._run(["termux-vibrate", "-d", str(ms), "-f"])
    return "Titretildi." if ok else f"Titretilemedi: {str(out)[:200]}"


def _tts(arg=""):
    text = str(arg or "").strip()
    if not text:
        return "Metin boş."
    _phone().speak(text)
    return "Seslendiriliyor."


ACTIONS = {
    "notify": lambda a: _phone().notify("FRIDAY (PC)", a),
    "alarm": _alarm,
    "timer": lambda a: _phone().set_timer(minutes=a or "0"),
    "volume": _volume,
    "open_app": lambda a: _phone().open_app(a),
    "brightness": lambda a: _phone().brightness(a or "auto"),
    "wifi": lambda a="": _phone().wifi(),
    "tts": _tts,
    "vibrate": _vibrate,
    "open_url": lambda a: _phone().open_url(a),
    "ring": _ring,
    "flashlight": lambda a: _phone().flashlight(a.strip().lower() not in ("off", "kapat", "false", "0")),
    "battery": lambda a: _phone().battery(),
    "clipboard": lambda a: _phone().set_clipboard(a),
    "get_clipboard": lambda a="": _phone().get_clipboard(),
    "status": lambda a="": _phone().phone_status(),
}


# --- Ortak hafıza (telefon şeması: facts(fact, created), episodes(summary, ts)) ----------------------------------
def _db():
    d = core.db()
    d.execute("CREATE TABLE IF NOT EXISTS episodes (id INTEGER PRIMARY KEY, summary TEXT, ts TEXT)")
    return d


def local_memory():
    with core._db_lock:
        d = _db()
        facts = [{"id": i, "text": t, "ts": ts or ""} for i, t, ts in d.execute("SELECT id, fact, created FROM facts")]
        eps = [{"id": i, "text": t, "ts": ts or ""} for i, t, ts in
               d.execute("SELECT id, summary, ts FROM episodes ORDER BY ts DESC LIMIT 200")]
    return facts, eps


def apply_memory(payload):
    facts, eps = local_memory()
    fi, fu = proto.merge(facts, payload.get("facts", []))
    ei, eu = proto.merge(eps, payload.get("episodes", []))
    with core._db_lock:
        d = _db()
        d.executemany("INSERT INTO facts (fact, created) VALUES (?, ?)", fi)
        d.executemany("UPDATE facts SET fact=?, created=? WHERE id=?", [(t, ts, i) for i, t, ts in fu])
        d.executemany("INSERT INTO episodes (summary, ts) VALUES (?, ?)", ei)
        d.executemany("UPDATE episodes SET summary=?, ts=? WHERE id=?", [(t, ts, i) for i, t, ts in eu])
        d.commit()
    return len(fi) + len(ei), len(fu) + len(eu)


def export_memory():
    facts, eps = local_memory()
    strip = lambda rows: [{"text": r["text"], "ts": r["ts"]} for r in rows]  # noqa: E731
    return {"facts": strip(facts), "episodes": strip(eps)}


def on_sync(payload):
    apply_memory(payload)
    return export_memory()


def sync_now():
    peer, secret = STATE["peer"], STATE["secret"]
    if not (peer and peer.addr() and secret):
        return "Bilgisayar bulunamadı."
    host, port = peer.addr()
    added, updated = apply_memory(proto.call(host, port, secret, "/sync", export_memory()))
    return f"Eşitlendi: {added} yeni, {updated} güncellendi."


def _sync_quiet(*_):
    try:
        sync_now()
    except Exception:
        pass


def start(port=proto.PHONE_PORT, host="0.0.0.0"):
    """Gizli anahtar varsa sunucu + yayın + periyodik eşitleme; yoksa None."""
    if STATE["server"]:
        return STATE["server"]
    secret = proto.load_secret(SECRET_PATH)
    if not secret:
        return None
    peer = proto.Peer("pc", proto.PC_PORT, os.environ.get("FRIDAY_PC_HOST", ""), on_new=_sync_quiet)
    srv = proto.serve(secret, ACTIONS, port, host, on_sync=on_sync, name="phone")
    srv.on_peer = lambda ip: peer.update(ip)
    STATE.update(server=srv, peer=peer, secret=secret)
    proto.start_beacon(secret, "phone", port, peer)

    def loop():
        while True:
            time.sleep(SYNC_MINUTES * 60)
            _sync_quiet()
    threading.Thread(target=loop, name="bridge-sync", daemon=True).start()
    return srv


# --- Araç: telefon -> PC -------------------------------------------------------------------------------------
@tool("pc_do", {"pc"}, "Bilgisayarda iş yap (aynı Wi-Fi)",
      {"action": {"type": "string", "description": "ask | spotify | lock | notify | open_url | status | sync"},
       "arg": {"type": "string", "description": "ask: FRIDAY'e mesaj; spotify: play/pause/next; notify: metin; link"}},
      ["action"])
def pc_do(action, arg=""):
    action = str(action).strip().lower()
    try:
        if action == "sync":
            return sync_now()
        peer, secret = STATE["peer"], STATE["secret"]
        if not (peer and peer.addr() and secret):
            return "Bilgisayar köprüsü bağlı değil (PC'de FRIDAY açık ve aynı Wi-Fi'da mı?)."
        host, port = peer.addr()
        r = proto.call(host, port, secret, "/do", {"action": action, "arg": str(arg)}, timeout=180)
    except RuntimeError as e:
        return f"Bilgisayara ulaşılamadı: {e}"
    if "error" in r:
        return f"PC reddetti: {r['error']}. İzinli: {', '.join(r.get('allowed', []))}"
    return r.get("result", "")
