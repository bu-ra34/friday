#!/bin/bash
# FRIDAY sunucu modunu Ubuntu 24.04'e kurar (Oracle Ampere A1 / Arm ya da x86). Tekrar çalıştırmak günceller.
#   sudo bash sunucu/kur.sh            kurulum / güncelleme
#   sudo bash sunucu/kur.sh giris      Claude girişi (bir yıllık anahtar; ekrana yazılmaz, yalnız root okur)
#   sudo bash sunucu/kur.sh ac         telefondan Tailscale olmadan erişim (internete açar: Tailscale Funnel)
#   sudo bash sunucu/kur.sh kapat      internetten kapatır (yalnız kendi Tailscale cihazların erişir)
# Sunucuda başka bir site de çalışıyorsa bunu değil sunucu/site-koru.sh dosyasını kullan (o bunu sınırlarla çağırır).
# Güvenlik duvarında yeni kapı açılmaz: bağlantıyı sunucu dışarıya doğru, Tailscale üzerinden kurar.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
. sunucu/depo.sh
[ "$(id -u)" = 0 ] || { echo "Başına sudo koyarak çalıştır."; exit 1; }
KOD=/opt/friday VERI=/var/lib/friday AYAR=/etc/friday
# Başka bir siteyle paylaşılan sunucu (site-koru.sh kurdu): takas alanı, otomatik güncelleme ve başka paket eklenmez,
# FRIDAY'i bekçi başlatır.
PAYLASIMLI=; [ -f $AYAR/bekci.json ] && PAYLASIMLI=1
baslat() { if [ $PAYLASIMLI ]; then systemctl stop friday-sunucu; systemctl restart friday-bekci; else systemctl restart friday-sunucu; fi; }
ad() { tailscale status --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))'; }

case "${1:-kur}" in
giris)
  install -d -m 0700 $AYAR
  echo "Açılan adrese bilgisayarında gir, Claude hesabınla onayla. Sonunda verilen anahtarı aşağıya yapıştıracaksın."
  gecici=$(mktemp -d); trap 'rm -rf "$gecici"' EXIT
  HOME="$gecici" claude setup-token
  read -rsp "Anahtarı yapıştır (ekranda görünmez), Enter: " t; echo
  t=$(printf %s "$t" | tr -d '[:space:]')
  case "$t" in sk-ant-oat*) ;; *) echo "Bu bir Claude giriş anahtarı değil, değişiklik yapılmadı."; exit 1;; esac
  (umask 077; printf 'CLAUDE_CODE_OAUTH_TOKEN=%s\n' "$t" > $AYAR/claude.env)
  baslat
  echo "Kaydedildi. Ekranda anahtar kaldıysa: clear"
  ;;
ac)
  # internete açmadan önce kapı denenir: anahtarsız hiçbir istek cevap almamalı
  H=$(sed -n 's/^FRIDAY_REMOTE_HOSTS=//p' $AYAR/ayar.env)
  for y in / /api/events /api/phone/poll "/?t=deneme"; do
    k=$(curl -s -m 10 -o /dev/null -w '%{http_code}' -H "Host: $H" "http://127.0.0.1:8770$y" || true)
    [ "$k" = 404 ] || { echo "Giriş kapısı beklenen cevabı vermedi ($y: $k). İnternete açmadım."; exit 1; }
  done
  tailscale funnel --bg --https=443 http://127.0.0.1:8770 || { echo "İnternete açılamadı, erişim eskisi gibi kaldı."; exit 1; }
  echo "Açık. Telefondaki FRIDAY uygulamasını bağlamak için: friday-sunucu esle"
  ;;
kapat)
  tailscale funnel reset
  tailscale serve --bg --https=443 http://127.0.0.1:8770
  echo "İnternetten kapatıldı; yalnız kendi Tailscale cihazların erişir."
  ;;
kur)
  command -v tailscale >/dev/null || { echo "Önce Tailscale kurulmalı (tarifin 3. adımı)."; exit 1; }
  AD=$(ad); [ -n "$AD" ] || { echo "Önce 'sudo tailscale up' ile giriş yap."; exit 1; }
  export DEBIAN_FRONTEND=noninteractive
  if [ ! $PAYLASIMLI ]; then
    apt-get -qq update
    apt-get -qq install -y python3 curl gnupg unattended-upgrades >/dev/null
  fi
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' || { echo "Python 3.12 gerekli: Ubuntu 24.04 kullan."; exit 1; }

  if ! command -v claude >/dev/null; then  # parmak izi code.claude.com/docs/en/setup sayfasından
    depo_kur claude-code https://downloads.claude.ai/keys/claude-code.asc 31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE \
      "https://downloads.claude.ai/claude-code/apt/stable stable main"
  fi

  if [ ! $PAYLASIMLI ] && [ "$(awk '/SwapTotal/{print $2}' /proc/meminfo)" = 0 ]; then  # 2 GB bellekte Claude Code için pay
    fallocate -l 2G /takas && chmod 600 /takas && mkswap /takas >/dev/null && swapon /takas
    grep -q '^/takas ' /etc/fstab || echo '/takas none swap sw 0 0' >> /etc/fstab
  fi

  id friday >/dev/null 2>&1 || useradd --system --home-dir $VERI --shell /usr/sbin/nologin friday
  # araçların kullanıcısı ve boyu sabit diski: komutlar burada çalışır, Claude girişine ve hafızaya ulaşamaz
  IS=/var/lib/fridayis
  id fridayis >/dev/null 2>&1 || useradd --system --home-dir $IS --shell /usr/sbin/nologin fridayis
  install -m 0644 sunucu/var-lib-fridayis.mount sunucu/friday-arac.service /etc/systemd/system/
  if [ ! -f /var/lib/friday-alan.img ]; then
    (umask 077; fallocate -l ${FRIDAY_ALAN_GB:-4}G /var/lib/friday-alan.img)
    mkfs.ext4 -q -m 0 -E lazy_itable_init=0,lazy_journal_init=0 /var/lib/friday-alan.img
  fi
  mkdir -p $IS; systemctl daemon-reload; systemctl enable -q --now var-lib-fridayis.mount
  install -d -m 0711 -o fridayis -g fridayis $IS; install -d -m 0700 -o fridayis -g fridayis $IS/alan
  install -d -m 0700 -o friday -g friday $VERI
  install -d -m 0700 $AYAR
  printf 'HOME=%s\nPATH=/usr/bin:/bin\nTZ=Europe/Istanbul\nFRIDAY_SUNUCU_VERI=%s\nFRIDAY_REMOTE_HOSTS=%s\nDISABLE_AUTOUPDATER=1\nFRIDAY_ARAC_SOKET=%s\n' \
    $VERI $VERI "$AD" $IS/soket/arac.sock > $AYAR/ayar.env
  printf 'HOME=%s/alan\nPATH=/usr/local/bin:/usr/bin:/bin\nTZ=Europe/Istanbul\nLANG=C.UTF-8\nFRIDAY_ANA_UID=%s\n' $IS "$(id -u friday)" > $AYAR/arac.env
  mkdir -p /etc/systemd/system/friday-arac.service.d
  { echo '[Service]'; ip -o addr show scope global | awk '{sub("/.*","",$4); print "IPAddressDeny=" $4}' | sort -u; } \
    > /etc/systemd/system/friday-arac.service.d/adres.conf

  # kod root'a ait ve salt okunur: FRIDAY kendi kodunu değiştiremez
  yeni=$(mktemp -d /opt/friday-yeni.XXXX)
  cp -r ./*.py ui mobile docs "$yeni"/
  chown -R root:root "$yeni"; chmod -R u=rwX,go=rX "$yeni"
  if [ -d $KOD ]; then rm -rf $KOD.onceki; mv $KOD $KOD.onceki; fi
  mv "$yeni" $KOD

  cat > /usr/local/bin/friday-sunucu <<'S'
#!/bin/bash
# FRIDAY sunucu komutları: friday-sunucu esle | baglanti | kod | cihazlar | sil <no|hepsi> | kontrol
[ "$(id -u)" = 0 ] || exec sudo "$0" "$@"
set -a; . /etc/friday/ayar.env; [ -f /etc/friday/claude.env ] && . /etc/friday/claude.env; set +a
kisit=(); [ -f /etc/systemd/system/friday.slice ] && kisit=(systemd-run --scope -q --slice=friday.slice)
cd /var/lib/friday && exec "${kisit[@]}" /usr/sbin/runuser -u friday -- /usr/bin/python3 -I -X utf8 /opt/friday/sunucu.py "${@:-kontrol}"
S
  chmod 755 /usr/local/bin/friday-sunucu
  install -m 0644 sunucu/friday-sunucu.service /etc/systemd/system/
  systemctl daemon-reload
  [ $PAYLASIMLI ] || systemctl enable -q friday-sunucu
  baslat
  tailscale serve status 2>/dev/null | grep -q 8770 || tailscale serve --bg --https=443 http://127.0.0.1:8770
  [ $PAYLASIMLI ] || { sleep 4; friday-sunucu kontrol || true; }
  ;;
*) sed -n 2,8p "$0"; exit 2;;
esac
