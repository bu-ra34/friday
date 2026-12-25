"""FRIDAY bekçisi: başka bir siteyle aynı sunucuda çalışan FRIDAY'i, site zorlanınca durdurur, düzelince geri açar.

    friday-bekci durum                       FRIDAY açık mı, son ölçüm, son durdurma nedeni
    friday-bekci durdur | baslat             elle kapat (yeniden başlatmada da kapalı kalır) | yeniden bekçiye bırak
    friday-bekci olc [--kaydet AD]           sitenin yanıt süresini ölç (yalnız okur)
    friday-bekci kiyasla ESKİ YENİ           kayıtlı iki ölçümü karşılaştırır; belirgin yavaşlama varsa 1 döner
    friday-bekci izle                        systemd çalıştırır (friday-bekci.service)

Siteye yalnız sağlık adresini okuyarak dokunur. FRIDAY'i yalnız bekçi başlatır: bekçi ölürse FRIDAY de durur (BindsTo).
Yalnız Python standart kütüphanesi. Ayar: /etc/friday/bekci.json (sunucu/site-koru.sh yazar).
"""
import collections
import http.client
import json
import os
import shutil
import socket
import ssl
import statistics
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

AYAR = Path("/etc/friday/bekci.json")
ELLE = Path("/etc/friday/elle-kapali")
CALISMA = Path("/run/friday-bekci")
OLCUM = Path("/var/lib/friday-bekci")
BIRIM = "friday-sunucu.service"
ARALIK = 5  # sn

# Boş bellek bunun altına inerse beklemeden durdur. FRIDAY kapalıyken açmak için ayrıca onun üst sınırı kadar yer gerekir.
DUR_BELLEK, FRIDAY_BELLEK = 400, 800  # MB
DUR_DISK = 3.0       # GB
DUR_BASKI = 10.0     # site tarafındaki programların bellek beklediği süre, son 10 sn'nin %'si (PSI)
ILK_BEKLEME = 60     # sn: açılışta önce site otursun
BEKLEME, EN_COK = 120, 3600  # her durdurmada iki katına çıkar


def esik(sureler):
    """Yavaş sayılacak süre (ms): FRIDAY yokken ölçülenin (en yavaş %5) üç katı, en az 50 ms fazlası."""
    p = yuzde95(sureler)
    return round(max(3 * p, p + 50), 1)


def yuzde95(sureler):
    s = sorted(sureler)
    return s[max(0, -(-len(s) * 95 // 100) - 1)]


class Karar:
    """Ölçümlerden 'dur' / 'baslat' kararı. Saat dışarıdan verilir, yan etkisi yoktur."""

    def __init__(self, esik_ms, simdi, elle=False):
        self.esik, self.acik, self.elle = esik_ms, False, elle
        self.son = collections.deque(maxlen=4)
        self.bekleme, self.saglam, self.acildi = ILK_BEKLEME, None, None
        self.durdurma, self.neden, self.basladi = 0, "sunucu yeni açıldı, sitenin oturması bekleniyor", simdi

    def _sorun(self, o):
        """(hemen mi, neden) ya da None. o: ms (None = yanıt yok), bellek MB, disk GB, baski %."""
        if o["bellek"] < DUR_BELLEK:
            return True, f"boş bellek {o['bellek']:.0f} MB'a indi"
        if o["baski"] > DUR_BASKI:
            return True, f"site bellek bekliyor (%{o['baski']:.0f})"
        if o["disk"] < DUR_DISK:
            return True, f"diskte {o['disk']:.1f} GB kaldı"
        if o["ms"] is None:
            return False, "site yanıt vermedi"
        if o["ms"] > self.esik:
            return False, f"site yavaşladı ({o['ms']:.0f} ms, sınır {self.esik:.0f} ms)"
        return None

    def adim(self, o, simdi, elle=False):
        sorun = self._sorun(o)
        self.son.append(None if sorun is None else ("yok" if o["ms"] is None else "yavas"))
        kotu = sum(x is not None for x in self.son)
        if sorun and (sorun[0] or kotu >= 2):  # tek bir yavaş istek her sitede olur, sayılmaz
            self.saglam = None
        elif not sorun:
            self.saglam = self.saglam or simdi
        if self.elle and not elle:  # elle yeniden açıldı: uzun ceza süresi beklenmesin
            self.bekleme = 2 * ARALIK
        self.elle = elle
        if self.acik:
            if elle:
                self.acik, self.neden = False, "elle kapatıldı"
                return "dur"
            iki_yok = list(self.son)[-2:] == ["yok", "yok"]
            if sorun and (sorun[0] or iki_yok or kotu >= 3):
                if simdi - self.acildi > 3600:  # bir saat sorunsuz çalıştıysa eski cezalar unutulur
                    self.durdurma = 0
                self.bekleme = min(EN_COK, BEKLEME * 2 ** self.durdurma)
                self.durdurma += 1
                self.acik, self.neden, self.saglam = False, sorun[1], None
                return "dur"
            return None
        if elle:
            self.neden = "elle kapatıldı"
            return None
        if not sorun and self.saglam is not None and simdi - self.saglam >= self.bekleme and o["bellek"] >= DUR_BELLEK + FRIDAY_BELLEK:
            self.acik, self.acildi, self.neden = True, simdi, ""
            self.son.clear()
            return "baslat"
        return None


# --- ölçüm --------------------------------------------------------------------------------------------------------
def yerel_mi(url):
    return urllib.parse.urlsplit(url).hostname in ("127.0.0.1", "localhost", "::1")


def sure(url, zaman_asimi=5):
    """Adresin bu sunucudan yanıt süresi (ms), yanıt yoksa ya da 5xx/4xx ise None. İnternete çıkmaz: https adresinde de
    127.0.0.1'e bağlanır, alan adını yalnız sertifika ve Host için kullanır. Yönlendirme izlenmez."""
    p = urllib.parse.urlsplit(url)
    port = p.port or (443 if p.scheme == "https" else 80)
    t = time.perf_counter()
    try:
        with socket.create_connection(("127.0.0.1", port), zaman_asimi) as s:
            if p.scheme == "https":
                s = ssl.create_default_context().wrap_socket(s, server_hostname=p.hostname)
            c = http.client.HTTPConnection(p.hostname, port, timeout=zaman_asimi)
            c.sock = s
            c.request("GET", (p.path or "/") + (f"?{p.query}" if p.query else ""),
                      headers={"Host": p.netloc, "User-Agent": "friday-bekci", "Connection": "close"})
            r = c.getresponse()
            while r.read(65536):
                if time.perf_counter() - t > 2 * zaman_asimi:
                    return None
            c.close()
        return (time.perf_counter() - t) * 1000 if r.status < 400 else None
    except (OSError, http.client.HTTPException, ValueError):
        return None


def olc(ayar, adet=40, ara=0.25):
    """{adres türü: {ortanca, p95, hata, sureler}}; istekler tek tek ve aralıklı gider, siteyi yormaz."""
    sonuc = {"zaman": time.strftime("%d.%m.%Y %H:%M:%S"), "bos_bellek_mb": round(bos_bellek())}
    for ad in ("saglik", "sayfa"):
        if ayar.get(ad):
            d = []
            for _ in range(adet):
                d.append(sure(ayar[ad]))
                time.sleep(ara)
            iyi = [round(x, 1) for x in d if x is not None]
            sonuc[ad] = {"hata": len(d) - len(iyi), "ortanca": round(statistics.median(iyi), 1) if iyi else None,
                         "p95": yuzde95(iyi) if iyi else None, "sureler": iyi}
    return sonuc


def kiyasla(eski, yeni):
    """(tamam mı, satırlar). Ortanca hem %25 hem 15 ms'den fazla artarsa ya da yeni hata çıkarsa: yavaşladı."""
    tamam, satir = True, []
    for ad, etiket in (("saglik", "Sağlık adresi"), ("sayfa", "Ana sayfa")):
        a, b = eski.get(ad), yeni.get(ad)
        if not a or not b:
            continue
        kotu = b["ortanca"] is None or b["hata"] > a["hata"] or (
            a["ortanca"] is not None and b["ortanca"] > a["ortanca"] * 1.25 and b["ortanca"] > a["ortanca"] + 15)
        tamam &= not kotu
        satir.append(f"{'✗' if kotu else '✓'} {etiket}: ortanca {a['ortanca']} -> {b['ortanca']} ms, en yavaş %5 "
                     f"{a['p95']} -> {b['p95']} ms, hata {a['hata']} -> {b['hata']}")
    return tamam, satir


def bos_bellek():
    with open("/proc/meminfo", encoding="ascii") as f:
        return next(int(s.split()[1]) for s in f if s.startswith("MemAvailable:")) / 1024


def baski(yol="/sys/fs/cgroup/system.slice/memory.pressure"):
    """Sitenin (docker, nginx: system.slice) bellek beklediği süre. FRIDAY kendi diliminde olduğundan buna karışmaz."""
    try:
        with open(yol, encoding="ascii") as f:
            return float(f.readline().split("avg10=")[1].split()[0])
    except (OSError, IndexError, ValueError):
        return 0.0


def olcum(url):
    return {"ms": sure(url), "bellek": bos_bellek(), "disk": shutil.disk_usage("/").free / 1e9, "baski": baski()}


# --- çalıştırma ---------------------------------------------------------------------------------------------------
def systemctl(*arg):
    cevre = {k: v for k, v in os.environ.items() if k != "NOTIFY_SOCKET"}
    return subprocess.run(["systemctl", *arg], capture_output=True, text=True, timeout=30, env=cevre)


def bildir(metin):
    """sd_notify: systemd bekçinin takılmadığını bilsin (WatchdogSec)."""
    yol = os.environ.get("NOTIFY_SOCKET")
    if yol:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(metin.encode(), "\0" + yol[1:] if yol[0] == "@" else yol)


def izle():
    ayar = json.loads(AYAR.read_text(encoding="utf-8"))
    k = Karar(ayar["esik_ms"], time.monotonic(), ELLE.exists())
    bildir("READY=1")
    print(f"Bekçi başladı: {ayar['saglik']}, yavaşlık sınırı {ayar['esik_ms']} ms.", flush=True)
    while True:
        o = olcum(ayar["saglik"])
        ne = k.adim(o, time.monotonic(), ELLE.exists())
        if ne == "dur":
            systemctl("stop", "--no-block", BIRIM)
            print(f"FRIDAY durduruldu: {k.neden}.", flush=True)
        elif ne == "baslat":
            systemctl("start", "--no-block", BIRIM)
            print("FRIDAY başlatıldı: site hızlı, bellek yeterli.", flush=True)
        elif k.acik and systemctl("is-active", BIRIM).stdout.strip() == "inactive":  # bekçinin dışında durdurulmuş
            systemctl("start", "--no-block", BIRIM)
            print("FRIDAY kapalı bulundu, yeniden başlatıldı.", flush=True)
        durum = {"acik": k.acik, "neden": k.neden, "bekleme": k.bekleme, "durdurma": k.durdurma, "esik_ms": k.esik, **o}
        gecici = CALISMA / ".durum"
        gecici.write_text(json.dumps(durum, ensure_ascii=False), encoding="utf-8")
        gecici.replace(CALISMA / "durum.json")
        bildir("WATCHDOG=1")
        time.sleep(ARALIK)


def durum():
    try:
        d = json.loads((CALISMA / "durum.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print("Bekçi çalışmıyor, bu yüzden FRIDAY de kapalı. Bakmak için: journalctl -u friday-bekci -n 20")
        return 1
    print("FRIDAY açık." if d["acik"] else f"FRIDAY kapalı: {d['neden']}. Site {d['bekleme']} sn sorunsuz kalınca açılır."
          if not ELLE.exists() else "FRIDAY elle kapatıldı. Açmak için: friday-bekci baslat")
    print(f"Site: {'yanıt yok' if d['ms'] is None else format(d['ms'], '.0f') + ' ms'} (yavaşlık sınırı {d['esik_ms']:.0f} ms)."
          f" Boş bellek {d['bellek']:.0f} MB, boş disk {d['disk']:.0f} GB.")
    g = systemctl("show", "friday.slice", "-p", "MemoryCurrent", "--value").stdout.strip()
    if g.isdigit():
        print(f"FRIDAY'in kullandığı bellek (Tailscale dahil): {int(g) / 2**20:.0f} MB.")
    return 0


def main(argv):
    komut = argv[1] if len(argv) > 1 else "durum"
    if komut == "izle":
        izle()
    elif komut == "durum":
        return durum()
    elif komut == "durdur":
        ELLE.touch()
        systemctl("stop", BIRIM)
        print("FRIDAY kapatıldı ve kapalı kalacak. Açmak için: friday-bekci baslat")
    elif komut == "baslat":
        ELLE.unlink(missing_ok=True)
        print("Bekçiye bırakıldı: site hızlıysa FRIDAY birazdan açılır.")
    elif komut == "olc":
        s = olc(json.loads(AYAR.read_text(encoding="utf-8")))
        if "--kaydet" in argv:
            OLCUM.mkdir(parents=True, exist_ok=True)
            (OLCUM / f"{Path(argv[argv.index('--kaydet') + 1]).name}.json").write_text(json.dumps(s), encoding="utf-8")
        for ad in ("saglik", "sayfa"):
            if ad in s:
                print(f"{ad}: ortanca {s[ad]['ortanca']} ms, en yavaş %5 {s[ad]['p95']} ms, hata {s[ad]['hata']}")
        print(f"boş bellek: {s['bos_bellek_mb']} MB")
    elif komut == "kiyasla" and len(argv) > 3:
        tamam, satir = kiyasla(*(json.loads((OLCUM / f"{Path(a).name}.json").read_text(encoding="utf-8")) for a in argv[2:4]))
        print("\n".join(satir))
        return 0 if tamam else 1
    elif komut == "ayarla" and len(argv) > 3:  # site-koru.sh: ayarla SAGLIK_ADRESI SAYFA_ADRESI|-
        ayar = {"saglik": argv[2], "sayfa": "" if argv[3] == "-" else argv[3]}
        if not yerel_mi(ayar["saglik"]):
            print("Sağlık adresi bu sunucuda olmalı (http://127.0.0.1:...).")
            return 1
        s = olc(ayar)
        if any(s[ad]["hata"] for ad in ("saglik", "sayfa") if ad in s):
            print("Site şu an bazı isteklere yanıt vermiyor; adresleri kontrol et. Hiçbir şey kurulmadı.")
            return 1
        ayar["esik_ms"] = esik(s["saglik"]["sureler"])
        AYAR.parent.mkdir(mode=0o700, exist_ok=True)
        AYAR.write_text(json.dumps(ayar), encoding="utf-8")
        OLCUM.mkdir(parents=True, exist_ok=True)
        (OLCUM / "once.json").write_text(json.dumps(s), encoding="utf-8")
        print(f"FRIDAY yokken site: sağlık adresi {s['saglik']['ortanca']} ms"
              + (f", ana sayfa {s['sayfa']['ortanca']} ms" if "sayfa" in s else "")
              + f". Bekçinin yavaşlık sınırı {ayar['esik_ms']} ms.")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
