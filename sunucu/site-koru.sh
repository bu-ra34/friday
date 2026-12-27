#!/bin/bash
# FRIDAY'i, üzerinde başka bir site çalışan Ubuntu 24.04 sunucusuna siteyi koruyarak kurar. Kurmadan önce sunucunun yedeğini al.
#   sudo bash sunucu/site-koru.sh kur SAGLIK_ADRESI SAYFA_ADRESI   ölç, sınırları koy, kur, yeniden ölç (tekrarlanabilir)
#        örnek: kur http://127.0.0.1:8000/healthz https://ornek.com/
#   sudo bash sunucu/site-koru.sh giris                            Claude girişi
#   sudo bash sunucu/site-koru.sh dene                             FRIDAY'in payını sonuna kadar yükleyip siteyi ölçer (~1 dk)
#   sudo bash sunucu/site-koru.sh kaldir [--hepsi]                 hepsini kaldırır (hafıza /root altına yedeklenir; --hepsi: siler)
# Günlük kullanım: friday-bekci durum | durdur | baslat
# Sitenin dosyalarına, konteynerlerine, nginx ayarına, güvenlik duvarına ve DNS'e dokunmaz; kurulumun sonunda bunu denetler.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
. sunucu/depo.sh
[ "$(id -u)" = 0 ] || { echo "Başına sudo koyarak çalıştır."; exit 1; }
B=/etc/systemd/system VERI=/var/lib/friday-bekci
bekci() { systemd-run --scope -q --slice=system.slice python3 -I -X utf8 sunucu/bekci.py "$@"; }  # ölçüm FRIDAY'in payında beklemesin

# Kurulumun kendisi de FRIDAY'in payıyla çalışsın: paket açarken site beklemesin
sinirda() {
  [ "${FRIDAY_SINIRDA:-}" = 1 ] && return
  install -m 0644 sunucu/friday.slice $B/; systemctl daemon-reload
  export FRIDAY_SINIRDA=1; exec systemd-run --scope -q --slice=friday.slice bash "$PWD/sunucu/site-koru.sh" "$@"
}

# Sitenin dokunulmaması gereken hâli: önce ve sonra aynı olmalı
iz() {
  { command -v docker >/dev/null && docker ps -q --no-trunc | sort | xargs -r docker inspect -f 'konteyner {{.Name}} {{.Id}} {{.State.StartedAt}} {{.RestartCount}}'
    for h in docker nginx containerd ssh systemd-resolved; do echo "$h $(systemctl show "$h" -p MainPID,ActiveEnterTimestampMonotonic --value | paste -sd' ')"; done
    echo "dns $(sha256sum < /etc/resolv.conf)"
    [ -d /etc/nginx ] && echo "nginx-ayar $(tar -C /etc -c nginx 2>/dev/null | sha256sum)"
    echo "takas $(sha256sum < /proc/swaps) $(sha256sum < /etc/fstab)"
    ip -o route show table all | grep -v ' cache' | sed 's/ expires [0-9]*sec//' | sort; ip rule; ip -o -4 addr | awk '{print $2,$4}' | sort
    command -v iptables-save >/dev/null && iptables-save 2>/dev/null | grep -v '^#' | sed 's/\[[0-9:]*\]//'
    ss -Hltnp | grep -vE ':8770 |"tailscaled"' | awk '{print "kapi",$4}' | sort -u
  } 2>/dev/null || true
}

kontrol_once() {
  . /etc/os-release; [ "${VERSION_ID:-}" = 24.04 ] || { echo "Ubuntu 24.04 gerekli."; exit 1; }
  [ "$(stat -fc %T /sys/fs/cgroup)" = cgroup2fs ] || { echo "Bu sunucuda kaynak sınırı konamıyor (cgroup v2 yok), kurmuyorum."; exit 1; }
  if [ ! -f $B/friday-bekci.service ]; then
    command -v tailscale >/dev/null && { echo "Tailscale zaten kurulu; ayarını bozmamak için durdum."; exit 1; }
    ss -Hltn 'sport = :8770' | grep -q . && { echo "8770 kapısını başka bir program kullanıyor."; exit 1; }
    [ "$(awk '/MemAvailable/{print int($2/1024)}' /proc/meminfo)" -ge 1500 ] || { echo "Boş bellek 1,5 GB'ın altında: siteyi riske atmamak için kurmuyorum."; exit 1; }
    [ "$(df --output=avail -BG / | tail -1 | tr -dc 0-9)" -ge 12 ] || { echo "Diskte 12 GB'tan az yer var, kurmuyorum."; exit 1; }
  fi
  for p in python3 curl gpg ss; do command -v $p >/dev/null || { echo "$p bulunamadı. Siteye dokunmamak için kendim kurmuyorum."; exit 1; }; done
}

case "${1:-}" in
kur)
  [ $# = 3 ] || { sed -n 2,12p "$0"; exit 2; }
  kontrol_once
  ILK=; [ -f $B/friday-bekci.service ] || ILK=1
  sinirda "$@"
  trap 'echo; echo "Kurulum yarıda kaldı. FRIDAY sınırlarının dışına çıkmaz. Yeniden denemek için aynı komut, geri almak için: sudo bash sunucu/site-koru.sh kaldir"' ERR
  mkdir -p -m 0700 $VERI; iz > $VERI/iz-once
  if [ $ILK ]; then
    echo "== 1/6 Site ölçülüyor (FRIDAY yokken)"
    bekci ayarla "$2" "$3"
  else echo "== 1/6 Site daha önce ölçülmüş, o ölçüm kullanılıyor"; fi

  echo "== 2/6 Sınırlar ve bekçi"
  install -D -m 0644 sunucu/bekci.py /opt/friday-bekci/bekci.py; chmod 755 /opt/friday-bekci
  printf '#!/bin/bash\n[ "$(id -u)" = 0 ] || exec sudo "$0" "$@"\nexec /usr/bin/python3 -I -X utf8 /opt/friday-bekci/bekci.py "$@"\n' > /usr/local/bin/friday-bekci
  chmod 755 /usr/local/bin/friday-bekci
  install -m 0644 sunucu/friday-bekci.service $B/
  # sunucudaki öbür programların klasörleri FRIDAY'e görünmez
  gizli="-/srv -/var/www -/var/backups -/var/lib/docker -/run/docker.sock -/run/containerd -/etc/letsencrypt -/etc/nginx"
  for d in /opt/*/; do case "$d" in /opt/friday*|/opt/claude*) ;; *) gizli+=" -${d%/}";; esac; done
  mkdir -p $B/friday-sunucu.service.d $B/friday-arac.service.d $B/tailscaled.service.d
  printf '[Service]\nSlice=friday.slice\nOOMScoreAdjust=1000\nIOSchedulingClass=idle\n' > $B/friday-arac.service.d/paylasimli.conf
  cat > $B/friday-sunucu.service.d/paylasimli.conf <<S
[Unit]
BindsTo=friday-bekci.service
After=friday-bekci.service
[Service]
Slice=friday.slice
MemoryHigh=700M
MemoryMax=800M
MemorySwapMax=0
# sunucuda bellek biterse çekirdek önce araçları, sonra FRIDAY'i kapatır
OOMScoreAdjust=950
OOMPolicy=continue
IOSchedulingClass=idle
TimeoutStopSec=5
RestartSteps=5
RestartMaxDelaySec=300
LimitFSIZE=200M
InaccessiblePaths=$gizli
S
  # Tailscale çekirdek ağına hiç dokunmaz (userspace): sanal ağ kartı, yönlendirme, güvenlik duvarı kuralı ve DNS değişikliği yok;
  # 443'ü de yalnız kendi içinde açar, nginx'inkiyle çakışmaz
  cat > $B/tailscaled.service.d/paylasimli.conf <<'S'
[Service]
Slice=friday.slice
Environment=GOMEMLIMIT=100MiB
ExecStart=
ExecStart=/usr/sbin/tailscaled --tun=userspace-networking --state=/var/lib/tailscale/tailscaled.state --socket=/run/tailscale/tailscaled.sock --port=0
ExecStopPost=
MemoryHigh=140M
MemoryMax=180M
MemorySwapMax=0
OOMScoreAdjust=900
S
  systemctl daemon-reload; systemctl enable -q friday-bekci

  echo "== 3/6 Tailscale"
  if ! command -v tailscale >/dev/null; then
    touch $VERI/tailscale-bizim
    depo_kur tailscale https://pkgs.tailscale.com/stable/ubuntu/noble.noarmor.gpg 2596A99EAAB33821893C0A79458CA832957F5868 \
      "https://pkgs.tailscale.com/stable/ubuntu noble main"
  fi
  systemctl enable -q --now tailscaled
  tailscale debug prefs 2>/dev/null | grep -q '"WantRunning": true' && tailscale status >/dev/null 2>&1 \
    || { echo "Aşağıdaki adresi bilgisayarında aç, kendi Tailscale hesabınla onayla (10 dakika beklerim):"
         tailscale up ${FRIDAY_TS_EK:-} --hostname=friday-sunucu --accept-dns=false --accept-routes=false --netfilter-mode=off --timeout=10m; }

  echo "== 4/6 FRIDAY ve Claude Code"
  command -v claude >/dev/null || touch $VERI/claude-bizim
  bash sunucu/kur.sh kur

  echo "== 5/6 Site yeniden ölçülüyor (FRIDAY açıkken)"
  for _ in $(seq 30); do systemctl is-active -q friday-sunucu && break; sleep 5; done
  bekci olc --kaydet sonra >/dev/null
  bekci kiyasla once sonra || { bekci durdur; echo "Site yavaşladı: FRIDAY'i kapalı bıraktım."; exit 1; }

  echo "== 6/6 Siteye dokunuldu mu"
  iz > $VERI/iz-sonra
  if diff $VERI/iz-once $VERI/iz-sonra; then echo "✓ Konteynerler, nginx, ağ, güvenlik duvarı, DNS ve kapılar bu komuttan önceki gibi."
  else echo "! Yukarıdaki satırlar bu komut çalışırken değişti (siteyi bu arada güncellediysen normaldir)."; fi
  bekci durum || true
  [ -f /etc/friday/claude.env ] || echo "Sıradaki adım: sudo bash sunucu/site-koru.sh giris"
  ;;
giris) sinirda "$@"; bash sunucu/kur.sh giris;;
dene)
  echo "FRIDAY'in payı sonuna kadar yükleniyor, bu sırada site ölçülüyor..."
  bekci olc --kaydet bos >/dev/null
  systemd-run -q --collect --unit=friday-deneme --slice=friday.slice -p RuntimeMaxSec=90 -p OOMScoreAdjust=1000 -p MemoryMax=400M \
    python3 -I -c 'import multiprocessing as m,os
def f():
    b = bytearray(os.urandom(1 << 20)) * 60
    while True: sum(b[::4096]); sum(range(20000))
[m.Process(target=f).start() for _ in range(4)]'
  sleep 3; bekci olc --kaydet yuklu >/dev/null; systemctl stop friday-deneme
  bekci kiyasla bos yuklu
  ;;
kaldir)
  systemctl disable -q --now friday-bekci friday-sunucu friday-arac 2>/dev/null || true
  [ -f $VERI/tailscale-bizim ] && command -v tailscale >/dev/null && { timeout 20 tailscale logout || true; }
  paket=()
  for p in tailscale claude; do [ -f $VERI/$p-bizim ] && command -v $p >/dev/null && paket+=($([ $p = claude ] && echo claude-code || echo $p)); done
  if [ ${#paket[@]} -gt 0 ]; then
    NEEDRESTART_SUSPEND=1 DEBIAN_FRONTEND=noninteractive apt-get -qq -o DPkg::Lock::Timeout=300 purge -y "${paket[@]}" >/dev/null
    for p in "${paket[@]}"; do rm -f /etc/apt/sources.list.d/$p.list /etc/apt/keyrings/$p.gpg /var/lib/apt/lists/*${p%-code}*; done
  fi
  if [ "${2:-}" != --hepsi ] && [ -d /var/lib/friday ]; then
    y=/root/friday-hafiza-$(date +%Y%m%d-%H%M%S).tar.gz; (umask 077; tar -C /var/lib -czf "$y" friday); echo "FRIDAY'in hafızası: $y"
  fi
  systemctl disable -q --now var-lib-fridayis.mount 2>/dev/null || true
  if [ "${2:-}" != --hepsi ] && [ -f /var/lib/friday-alan.img ]; then  # sıkıştırmadan taşınır: site bu sırada yavaşlamasın
    y=/root/friday-alan-$(date +%Y%m%d-%H%M%S).img; mv /var/lib/friday-alan.img "$y"; echo "Araçların dosyaları (4 GB, istemiyorsan sil): $y"
  fi
  rm -rf $B/friday-sunucu.service $B/friday-sunucu.service.d $B/friday-arac.service $B/friday-arac.service.d $B/var-lib-fridayis.mount $B/friday-bekci.service $B/friday.slice $B/tailscaled.service.d/paylasimli.conf
  rmdir $B/tailscaled.service.d 2>/dev/null || true
  rm -rf /opt/friday /opt/friday.onceki /opt/friday-olmadi /opt/friday-bekci /etc/friday /var/lib/friday /var/lib/friday-alan.img /var/lib/friday-bekci /usr/local/bin/friday-sunucu /usr/local/bin/friday-bekci
  [ ${#paket[@]} -gt 0 ] && [[ " ${paket[*]} " == *" tailscale "* ]] && rm -rf /var/lib/tailscale /var/cache/tailscale
  rmdir /var/lib/fridayis 2>/dev/null || true
  for u in friday fridayis; do id $u >/dev/null 2>&1 && userdel $u; done
  systemctl daemon-reload; systemctl stop friday.slice 2>/dev/null || true; systemctl reset-failed 2>/dev/null || true
  echo "FRIDAY, bekçi, sınırlar ve bizim kurduğumuz paketler kaldırıldı. Siteye dokunulmadı."
  ;;
*) sed -n 2,12p "$0"; exit 2;;
esac
