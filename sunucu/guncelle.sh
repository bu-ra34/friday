#!/bin/bash
# Sunucuda kurulu FRIDAY'in kodunu GitHub'daki son hâliyle değiştirir. Sunucuda root olarak, tekrar çalıştırılabilir:
#   curl -fsSL https://raw.githubusercontent.com/bu-ra34/friday/refs/heads/claude/sunucu-modu/sunucu/guncelle.sh | bash
# Yalnız FRIDAY'i yeniden başlatır. Siteye, nginx'e, bekçiye, Tailscale'e, girişlere ve hafızaya dokunmaz.
# Yeni kod açılmazsa öncekini geri koyar.
ana() {
  set -euo pipefail
  local dal=${FRIDAY_DAL:-claude/sunucu-modu} sinir=() gecici acikti= ayni=1 hazir= x
  [ "$(id -u)" = 0 ] || { echo "Root değilsin. Önce: sudo -i"; exit 1; }
  [ -f /opt/friday/sunucu.py ] && [ -f /etc/systemd/system/friday-sunucu.service ] \
    || { echo "Bu sunucuda FRIDAY kurulu değil."; exit 1; }
  # paylaşılan sunucuda indirme ve açma da FRIDAY'in payında çalışır: site beklemez
  [ -f /etc/systemd/system/friday.slice ] && sinir=(systemd-run --scope -q --slice=friday.slice)
  gecici=$(mktemp -d); trap "rm -rf '$gecici'" EXIT

  echo "İndiriliyor..."
  "${sinir[@]}" curl -fsSL --retry 3 -o "$gecici/kod.tgz" "${FRIDAY_KAYNAK:-https://codeload.github.com/bu-ra34/friday/tar.gz/refs/heads/$dal}"
  mkdir "$gecici/kod"; "${sinir[@]}" tar -xzf "$gecici/kod.tgz" -C "$gecici/kod" --strip-components=1 --no-same-owner
  cd "$gecici/kod"
  "${sinir[@]}" python3 -I -c 'import ast,glob
for d in glob.glob("*.py"): ast.parse(open(d, encoding="utf-8").read(), d)' || { echo "İnen kod eksik, değişiklik yapmadım."; exit 1; }
  . sunucu/depo.sh

  systemctl is-active -q friday-sunucu && acikti=1
  for x in ./*.py ui mobile docs; do diff -rq "$x" "/opt/friday/$x" >/dev/null 2>&1 || ayni=; done
  if [ ! $ayni ]; then
    kod_koy
    if [ $acikti ]; then
      echo "FRIDAY yeniden başlıyor (bir dakika sürebilir)..."
      systemctl restart friday-sunucu
    fi
  else echo "Kod zaten güncel."; fi
  if [ ! $acikti ]; then
    echo "Yeni kod yerinde. FRIDAY şu an kapalı (bekçi ya da sen durdurmuşsun); kendim açmadım. Açmak için: friday-bekci baslat"
    exit 0
  fi

  for x in $(seq 60); do
    curl -s -m 3 -o /dev/null http://127.0.0.1:8770/ && { hazir=1; break; }
    systemctl is-active -q friday-sunucu || [ "$(systemctl show -p ActiveState --value friday-sunucu)" = activating ] \
      || { sleep 6; systemctl is-active -q friday-sunucu || { echo "Yeni kod yerinde ama bekçi FRIDAY'i şimdilik kapalı tutuyor: friday-bekci durum"; exit 0; }; }
    sleep 2
  done
  if [ ! $hazir ]; then
    [ $ayni ] || { rm -rf /opt/friday-olmadi; mv /opt/friday /opt/friday-olmadi; mv /opt/friday.onceki /opt/friday; }
    systemctl try-restart friday-sunucu
    echo "OLMADI: yeni kod açılmadı, önceki hâline döndüm. Nedeni: journalctl -u friday-sunucu -n 30"
    exit 1
  fi
  friday-sunucu kontrol | grep -v 'Sunucunun adı' || true
  echo "Bitti."
}
ana
