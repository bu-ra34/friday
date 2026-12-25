# kur.sh ve site-koru.sh ortak kullanır: imzalı bir apt deposundan TEK paket kurar, sunucudaki başka hiçbir şeye dokunmaz.
#   depo_kur PAKET ANAHTAR_ADRESI PARMAK_IZI "DEPO_ADRESI SURUM BOLUM"
depo_kur() {
  local a plan
  a=$(mktemp); curl -fsSL "$2" -o "$a"
  gpg --show-keys --with-colons "$a" 2>/dev/null | grep -q "^fpr:::::::::$3:" \
    || { rm -f "$a"; echo "$1 imza anahtarı beklenen değil, durdum."; exit 1; }
  if grep -q 'BEGIN PGP' "$a"; then gpg --dearmor < "$a" > "$a.gpg"; else cp "$a" "$a.gpg"; fi
  install -D -m 0644 "$a.gpg" "/etc/apt/keyrings/$1.gpg"; rm -f "$a" "$a.gpg"
  echo "deb [signed-by=/etc/apt/keyrings/$1.gpg] $4" > "/etc/apt/sources.list.d/$1.list"
  apt-get -qq -o DPkg::Lock::Timeout=300 update
  # önce kuru deneme: kurulu bir paketi yükseltecek ya da kaldıracaksa hiç başlama
  plan=$(LC_ALL=C apt-get -s install --no-install-recommends "$1")
  if grep -qE '^(Remv |Inst [^ ]+ \[)' <<< "$plan"; then
    echo "$1 kurulumu sunucudaki başka paketleri değiştirecekti, durdum:"; grep -E '^(Remv |Inst [^ ]+ \[)' <<< "$plan"; exit 1
  fi
  # NEEDRESTART_SUSPEND: paket kurulunca docker, nginx gibi çalışan hizmetler yeniden başlatılmasın
  NEEDRESTART_SUSPEND=1 DEBIAN_FRONTEND=noninteractive \
    apt-get -qq -o DPkg::Lock::Timeout=300 install -y --no-install-recommends "$1" >/dev/null
}

# Bulunulan klasördeki FRIDAY kodunu /opt/friday yapar. Kod root'a ait ve salt okunurdur: FRIDAY kendi kodunu değiştiremez.
# Öncekisi /opt/friday.onceki olarak kalır.
kod_koy() {
  local yeni; yeni=$(mktemp -d /opt/friday-yeni.XXXX)
  cp -r ./*.py ui mobile docs "$yeni"/
  chown -R root:root "$yeni"; chmod -R u=rwX,go=rX "$yeni"
  if [ -d /opt/friday ]; then rm -rf /opt/friday.onceki; mv /opt/friday /opt/friday.onceki; fi
  mv "$yeni" /opt/friday
}
