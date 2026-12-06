"""Telefon bağlantısı sağlık izleyicisi (Tailscale). FRIDAY arayüzü açılınca, uzaktan erişim ayarlıysa
(FRIDAY_REMOTE_HOSTS dolu) uibridge.start_ui başlatır; dakikada bir denetler:

  - Tailscale başka bir Windows hesabına kilitli mi ("already in use": --duzelt önerilir)
  - Tailscale kurulu mu, Windows hizmeti çalışıyor mu (durmuşsa başlatmayı dener)
  - BackendState "Running" mi: "Stopped" ise `tailscale up` (yeniden giriş İSTEMEZ); giriş gerekiyorsa
    (NeedsLogin) yalnız uyarır: telefon_bagla.bat
  - Self.DNSName değişti mi (bilgisayar yeniden adlandırıldı / başka tailnet): yeni adres FRIDAY_REMOTE_HOSTS'a ve
    servis_env.json'a eklenir (sunucu hemen kabul eder), telefonun yeniden eşleşmesi gerektiği söylenir
  - anahtar (KeyExpiry) 14 gün içinde doluyor / dolmuş mu: "Disable key expiry" talimatı
  - `tailscale serve` yönlendirmesi kaybolduysa etkileşimsiz yeniden kurar

Uyarılar arayüze "notice" olayı ve Windows bildirimi olarak YALNIZ durum değişince gider (aynı sorun her dakika
tekrar söylenmez); sorun geçince bir kez "yeniden çalışıyor" denir. snapshot() Telefon sekmesindeki durum satırını
besler (uibridge "remote_health" işlemi). FRIDAY_REMOTE_MONITOR=0 kapatır.
"""
import os
import threading
import time

import telefon

INTERVAL = 60       # sn: iki denetim arası
START_DELAY = 15    # sn: açılışta Tailscale'in kendine gelmesi için
SERVICE_WAIT = 5    # sn: hizmet başlatıldıktan sonra
KEY_WARN_DAYS = telefon.KEY_WARN_DAYS
TITLE = "FRIDAY telefon bağlantısı"
OK_AGAIN = "Telefon bağlantısı yeniden çalışıyor."
BAT = "FRIDAY klasöründeki telefon_bagla.bat dosyasını çalıştırın"

_lock = threading.Lock()       # _health / _notified
_tick_lock = threading.Lock()  # döngü ile "Yenile" aynı anda denetlemesin
_stop = threading.Event()
_thread = None
_health = {"configured": False}
_notified = set()  # son denetimde bildirilmiş sorun kodları


def _issue(code, text, notify=True):
    return {"code": code, "text": text, "notify": notify}


def _accept_host(host):
    """Yeni Tailscale adını FRIDAY'in kabul ettiği adreslere ekler: bu süreç (ui.remote_hosts canlı okur),
    servis_env.json ve kullanıcı ortamı (sonraki açılışlar)."""
    for k in telefon.ENV_KEYS:
        os.environ[k] = telefon.merge_hosts(os.environ.get(k), host)
    try:
        telefon.write_env_file(host)
    except OSError:
        pass
    try:
        telefon.write_user_env(host)
    except OSError:
        pass


def check(hosts, port=telefon.DEFAULT_PORT, repair=True, now=None):
    """Tek denetim. hosts: FRIDAY'in şu an kabul ettiği uzak adresler. repair=False hiçbir şeyi değiştirmez.
    Döner: {"host", "issues": [{"code","text","notify"}], "fixed": [metin], "renamed": (eski, yeni) | None}"""
    res = {"host": "", "issues": [], "fixed": [], "renamed": None}
    exe = telefon.tailscale_exe()
    if not exe:
        res["issues"].append(_issue("missing", "Tailscale bu bilgisayarda bulunamadı; telefon FRIDAY'e ulaşamaz. "
                                    + BAT + "."))
        return res
    owner = telefon.in_use_by(exe)
    if owner:  # Windows: Tailscale önce giren başka bir hesaba kilitli (oturum kapanmadan bu hesap kullanamaz)
        res["issues"].append(_issue("in_use", f"Tailscale şu an başka bir Windows hesabına ('{owner}') kilitli; "
                                    "telefon FRIDAY'e ulaşamaz. FRIDAY klasöründe 'telefon_bagla.bat --duzelt' "
                                    "çalıştırın (bir yönetici onayı; diğer hesabın oturumu kapatılır, yeniden "
                                    "başlatmalarda bir daha olmaz)."))
        return res
    st = telefon.status(exe)
    if not st:  # hizmet kapalıyken `status --json` hiçbir şey basmaz
        if repair and telefon.service_state() == "STOPPED" and telefon.start_service():
            time.sleep(SERVICE_WAIT)
            st = telefon.status(exe)
            if st:
                res["fixed"].append("Tailscale hizmeti durmuştu, yeniden başlatıldı.")
        if not st:
            res["issues"].append(_issue("service", "Tailscale hizmeti çalışmıyor; telefon FRIDAY'e ulaşamaz. Başlat "
                                        "menüsünden Tailscale'i açın ya da bilgisayarı yeniden başlatın."))
            return res
    state = st.get("BackendState")
    if state == "Stopped" and repair:  # oturum açık, bağlantı kapatılmış: giriş istemeden aç
        ok, out = telefon.tailscale_up(exe)
        st2 = telefon.status(exe)
        if telefon.is_up(st2):
            st, state = st2, "Running"
            res["fixed"].append("Tailscale bağlantısı kapalıydı, yeniden açıldı.")
    days = telefon.key_days_left(st, now)
    if state in ("NoState", "Starting"):
        res["issues"].append(_issue("starting", "Tailscale bağlanıyor…", notify=False))
        return res
    if state == "NeedsLogin":
        why = "Tailscale anahtarının süresi doldu" if days is not None and days <= 0 else "Tailscale oturumu kapandı"
        res["issues"].append(_issue("login", f"{why}; telefon FRIDAY'e bağlanamıyor. {BAT} ve yeniden giriş yapın."
                                    + (" " + telefon.KEY_TIP if days is not None and days <= 0 else "")))
        return res
    if state == "NeedsMachineAuth":
        res["issues"].append(_issue("machine_auth", "Bu bilgisayar Tailscale'de yönetici onayı bekliyor: "
                                    f"{telefon.ADMIN_URL} sayfasında onaylayın."))
        return res
    host = telefon.dns_name(st)
    if state != "Running" or not host:
        res["issues"].append(_issue("down", "Tailscale bağlı değil; telefon FRIDAY'e ulaşamaz. Saat yanındaki "
                                    "Tailscale simgesine tıklayıp 'Connect' seçin."))
        return res
    res["host"] = host
    if days is not None and days <= KEY_WARN_DAYS:
        res["issues"].append(_issue("key", f"Tailscale anahtarının süresi {max(1, int(days + 0.999))} gün içinde "
                                    "doluyor; dolunca telefon bağlantısı kopar. " + telefon.KEY_TIP))
    hosts = {h.lower() for h in hosts or ()}
    if hosts and host not in hosts:
        if repair:
            _accept_host(host)
        res["renamed"] = (", ".join(sorted(hosts)), host)
    proxy = telefon.serve_proxy(exe, host)
    target = telefon.serve_target(port)
    if proxy == "" and repair and telefon.repair_serve(exe, host, port):
        res["fixed"].append(f"Telefon yönlendirmesi (https://{host}) kaybolmuştu, yeniden kuruldu.")
    elif proxy is None:
        res["issues"].append(_issue("serve_unknown", "Tailscale yönlendirme durumu okunamadı.", notify=False))
    elif proxy != target:
        res["issues"].append(_issue("serve", f"https://{host} FRIDAY'e yönlenmiyor ("
                                    + (proxy or "yönlendirme yok") + f"); telefon bağlanamaz. {BAT}."))
    return res


def rename_text(old, new):
    return (f"Bilgisayarın Tailscale adresi değişti ({old} → {new}). FRIDAY yeni adresi kabul ediyor; telefonu "
            "yeniden eşleştirin: Komut Merkezi > Telefon > QR Kodu Göster, telefonda FRIDAY ekranına uzun basıp "
            "'Yeniden eşleştir'.")


def tick(hosts, emit=None, notify=None, port=telefon.DEFAULT_PORT, now=None):
    """Bir denetim + bildirim. Yalnız yeni çıkan sorunlar, onarımlar ve "düzeldi" söylenir. Güncel durumu döndürür."""
    with _tick_lock:
        res = check(hosts, port, now=now)
        codes = {i["code"] for i in res["issues"] if i["notify"]}
        with _lock:
            prev = set(_notified)
            _notified.clear()
            _notified.update(codes)
            renamed = res["renamed"] or _health.get("renamed")
            _health.clear()
            _health.update(configured=True, ok=not res["issues"], host=res["host"], checked=time.time(),
                           issues=[i["text"] for i in res["issues"]], fixed=list(res["fixed"]), renamed=renamed,
                           summary=_summary(res, renamed))
            snap = dict(_health)
    alerts = [i["text"] for i in res["issues"] if i["code"] in codes - prev]
    if res["renamed"]:
        alerts.append(rename_text(*res["renamed"]))
    infos = list(res["fixed"])
    if prev and not codes and not infos:
        infos.append(OK_AGAIN)
    for text in alerts + infos:
        if emit:
            try:
                emit({"type": "notice", "text": text})
            except Exception:  # noqa: BLE001
                pass
    for text in alerts:  # pencere kapalıyken de (tepsi modu) görülsün
        if notify:
            try:
                notify(text)
            except Exception:  # noqa: BLE001
                pass
    return snap


def _summary(res, renamed):
    if res["issues"]:
        return res["issues"][0]["text"]
    s = f"Telefon bağlantısı hazır: https://{res['host']}"
    if renamed and renamed[1] == res["host"]:
        s += " (adres değişti: telefonu yeniden eşleştirin)"
    return s


def snapshot():
    with _lock:
        return dict(_health) if _health.get("configured") else {
            "configured": False, "ok": None,
            "summary": "Uzaktan erişim kapalı: telefon_bagla.bat ile kurun."}


def current_host():
    """Son denetimde görülen Tailscale adı (ui.remote_url QR'da eski adı değil bunu göstersin)."""
    with _lock:
        return _health.get("host") or ""


def start(emit=None, notify=None, hosts_fn=None, port=telefon.DEFAULT_PORT, interval=INTERVAL):
    """Uzaktan erişim ayarlıysa arka planda dakikada bir denetler; değilse hiçbir şey yapmaz (None)."""
    global _thread
    if os.environ.get("FRIDAY_REMOTE_MONITOR") == "0":
        return None
    if hosts_fn is None:
        import ui
        hosts_fn = ui.remote_hosts
    if not hosts_fn():
        return None
    if _thread is not None and _thread.is_alive():
        return _thread
    _stop.clear()
    with _lock:
        _health.clear()
        _health.update(configured=True, ok=None, host="", issues=[], summary="Telefon bağlantısı denetleniyor…")
        _notified.clear()

    def loop():
        if _stop.wait(START_DELAY):
            return
        while True:
            try:
                tick(hosts_fn(), emit, notify, port)
            except Exception:  # noqa: BLE001  izleyici asla FRIDAY'i düşürmesin
                pass
            if _stop.wait(interval):
                return
    _thread = threading.Thread(target=loop, name="friday-remote-health", daemon=True)
    _thread.start()
    return _thread


def refresh(port=telefon.DEFAULT_PORT, emit=None, notify=None):
    """Telefon sekmesindeki "Yenile": izleyici çalışıyorsa hemen bir denetim yapar."""
    if not snapshot().get("configured"):
        return snapshot()
    import ui
    return tick(ui.remote_hosts(), emit or ui.emit, notify, port)


def stop():
    global _thread
    _stop.set()
    _thread = None
