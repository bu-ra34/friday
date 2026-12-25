# FRIDAY'i hep açık bir sunucuya kurma (sunucu modu)

Bilgisayar kapalıyken telefondan yazdığında ya da konuştuğunda cevabı Claude'dan, kendi aboneliğinden veren küçük FRIDAY.
Oracle'ın ücretsiz Arm sunucusu (Ubuntu 24.04) için yazıldı; Ubuntu 24.04 olan her sunucuda çalışır.

**Sunucuda başka bir site de çalışıyorsa** bu tarifi değil [PAYLASIMLI_SUNUCU.md](PAYLASIMLI_SUNUCU.md) tarifini kullan.

**Sunucudaki FRIDAY'de olan:** sohbet, internette arama, sayfa okuma, kendi hafızası, hedefler, rutinler, hatırlatma ve
randevu (telefona bildirim), telefon işlemleri (alarm, uygulama, mesaj, arama reddetme), kendi 4 GB'lık alanında komut,
Python, dosya, belge ve kod işleri; saat, döviz, hava, namaz vakti; telefonla konuşma.
**İstersen eklenen:** Gmail ve Google Takvim (yalnız okur) ve Spotify. Nasıl: aşağıda "Mail, takvim ve müzik".
**Olmayan (yalnız bilgisayarda):** ekran, kamera, pencere, fare, klavye, pano, bilgisayarın dosyaları, sesi ve medya tuşları,
WhatsApp Desktop'tan sesli arama, yerel modeller (resim üretme ve düzenleme, görüntü anlama, yerel kodlayıcı), tarayıcı
otomasyonu, yüz ve ses tanıma, toplantı dökümü, e-Fatura ve fatura kayıtları, beceriler, MCP eklentileri, iş akışları, Telegram,
kendi kendine düşünme, kod otopilotu. İki FRIDAY'in hafızası ayrıdır.

## 1. Sunucuyu aç (Oracle sayfasında, 5 dakika)

**Compute > Instances > Create instance**:

1. **Image:** Change image > Canonical Ubuntu 24.04 (Arm / aarch64, adında "Minimal" olmayan).
2. **Shape:** Change shape > Ampere > VM.Standard.A1.Flex. **1 OCPU ve 4 GB bellek** yaz: Claude Code
   en az 4 GB istiyor. Ücretsiz sınır 2 OCPU ve 12 GB, ama az kullanılan büyük sunucuyu Oracle "boşta" sayıp geri
   alabiliyor (aşağıda).
3. **Networking:** Create new virtual cloud network, public subnet, "Automatically assign public IPv4 address" işaretli.
4. **SSH keys:** Generate a key pair for me > **Save private key**. Dosyayı sakla, kimseye verme.
5. **Boot volume** olduğu gibi kalsın. **Create**.

"Out of host capacity" çıkarsa o an yer yok demektir; birkaç saat arayla yeniden dene. Sayfada tahmini ücret görünürse
0 olduğundan emin ol, değilse kurma.

## 2. Bilgisayarından bağlan (Windows PowerShell)

Anahtar dosyasını İndirilenler'den kendi klasörüne taşı ve yalnız kendine aç, sonra bağlan (IP adresi sunucunun sayfasında):

```powershell
mkdir $HOME\.ssh -Force; move $HOME\Downloads\ssh-key-*.key $HOME\.ssh\oracle.key
icacls $HOME\.ssh\oracle.key /inheritance:r /grant:r "$($env:USERNAME):F"
ssh -i $HOME\.ssh\oracle.key ubuntu@SUNUCU_IP
```

## 3. Kur (sunucuda)

Tailscale, sunucuda hiç kapı açmadan güvenli adres verir. `tailscale up` bir adres yazar: bilgisayarında aç, kendi
hesabınla onayla.

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up --hostname=friday-sunucu
git clone -b claude/sunucu-modu https://github.com/bu-ra34/friday
sudo bash friday/sunucu/kur.sh
```

Tailscale ilk seferde HTTPS sertifikasını açmak için bir onay adresi daha yazabilir; onu da onayla ve son komutu tekrarla.

## 4. Claude girişini yap

```bash
sudo bash friday/sunucu/kur.sh giris
```

Yazdığı adreste Claude hesabınla onayla, verilen anahtarı sorulan yere yapıştır. Anahtar bir yıl geçerlidir, yalnız
sunucuda durur. Kimseye gönderme, sohbete yapıştırma.

## 5. Telefonu bağla

Önce yalnız kendi Tailscale'inden dene (telefonda Tailscale açık):

```bash
friday-sunucu kontrol
friday-sunucu baglanti
friday-sunucu kod
```

FRIDAY uygulaması için: [TELEFON_SUNUCU.md](TELEFON_SUNUCU.md). Uygulamasız: adresi telefonda **Chrome** ile aç, 8 haneli kodu gir, Chrome menüsünden **Ana ekrana ekle**. Kod 10 dakika geçerlidir ve
her yeni cihaz için yenisi gerekir.

## 6. Tailscale olmadan erişim (isteğe bağlı, internete açar)

```bash
sudo bash friday/sunucu/kur.sh ac      # aç
sudo bash friday/sunucu/kur.sh kapat   # kapat
```

Komut açmadan önce giriş kapısını dener. Tailscale ilk seferde bir onay adresi yazar; hesap sahibi onaylar. Açılınca adresi
bulan biri anahtarsız yalnız boş bir "bulunamadı" görür. Girmek için uzun anahtar ve sunucuda üretilen kod birlikte gerekir;
kod beş yanlış denemede ölür.

## Mail, takvim ve müzik (isteğe bağlı)

Bilgisayardaki FRIDAY klasöründe giriş dosyaları hazırlanır, `/var/lib/friday` içine konur. Dosyaların içi giriş anahtarıdır:
ekrana yazdırma, sohbete yapıştırma, depoya koyma.

- **Gmail ve Google Takvim:** `credentials.json` ve `google_token.json` kopyalanır; ikisi aynı anda iki yerde çalışır.
- **Spotify:** bilgisayardaki dosya kopyalanmaz, çünkü Spotify her yenilemede yeni anahtar verir ve iki yerden biri düşer. Sunucu
  için ayrı giriş yap (tarayıcı açılır): `python spotify.py --sunucu spotify_sunucu.json`, sonra sunucuya `spotify_token.json` adıyla koy.

Sunucuda (root olarak) sahibi ve izni ayarla, yeniden başlat, dene:

```bash
cd /var/lib/friday && chown friday:friday credentials.json google_token.json spotify_token.json && chmod 600 credentials.json google_token.json spotify_token.json
systemctl restart friday-sunucu && friday-sunucu kontrol
```

`kontrol` iki satırda "bağlı" yazar. Dosya konmazsa o özellik kapalı kalır, gerisi çalışır. Bağlantıyı kaldırmak için dosyayı sil ve
yeniden başlat; Spotify'ın "Uygulamalar" ve Google'ın "Üçüncü taraf erişimi" sayfasından da kesilir.

## Koruma

- FRIDAY yalnız 127.0.0.1'i dinler; Oracle güvenlik listesinde yeni kapı açılmaz.
- **Araçlar ayrı ve kilitli:** komut, Python, dosya ve kod araçları `fridayis` adlı başka bir kullanıcıda çalışır. Claude girişini,
  FRIDAY'in hafızasını, sunucudaki öbür programları, Docker'ı, 127.0.0.1'deki kapıları ve başka süreçleri göremez; root olamaz.
  Diski 4 GB'lık sabit bir dosyadır, belleği en çok 500 MB'tır: taşarsa yalnız o komut kapanır.
- Komutlar bilgisayardaki kuralla çalışır: her komut telefonda onay ister. Okunan bir sayfa Claude'u kandırsa bile onaysız çalışmaz.
- FRIDAY'in kendisi de yetkisiz bir kullanıcıdır; kendi kodunu değiştiremez, iç ağa ve bulut bilgi adresine erişemez.
- **Kalan risk:** onayladığın bir komut o alandaki dosyaları silebilir ve internete veri yollayabilir; o alana gizli dosya koyma.
  Linux çekirdeğinde bilinmeyen bir açık bu kilitleri aşabilir: sistemi güncel tut. Claude giriş anahtarı FRIDAY'in ana
  sürecinin ortamında durur; ona yalnız root ve FRIDAY'in kendisi ulaşır.
- Telefon kaybolursa: sayfadaki **Cihazlar** ya da `friday-sunucu cihazlar`, sonra `friday-sunucu sil NUMARA`. Açık bağlantı da birkaç saniyede kesilir.
- Kurulum oturunca 22 numaralı kapıyı (SSH) Oracle'ın **Security List** sayfasından kapatıp SSH'ı Tailscale adresinden
  yapabilirsin: `ssh -i $HOME\.ssh\oracle.key ubuntu@friday-sunucu`. Kapatmadan önce bu yoldan bağlanabildiğini gör.

## Oracle'ın geri alma kuralı

Oracle, 7 gün boyunca işlemci, ağ ve bellek kullanımının **üçü birden** %20'nin altındaysa ücretsiz sunucuyu geri
alabileceğini yazıyor. Büyük sunucu seçmemenin nedeni bu. İlk hafta sunucunun **Metrics** sayfasındaki Memory
Utilization'a bak. Boşa yük üretme. Ücretli plana (Pay As You Go) geçmek bir güvence değil: Oracle'ın sayfası bunun geri almayı kaldırdığını yazmıyor
ve o planda sınırı aşan kullanım karta yansır.

Oracle ayrıca 30 gün hiç kullanılmayan hesabı kapatabileceğini yazıyor: ayda bir Oracle hesabına gir.

## Bakım

- Yalnız kodu güncelleme (root olarak): `curl -fsSL https://raw.githubusercontent.com/bu-ra34/friday/refs/heads/claude/sunucu-modu/sunucu/guncelle.sh | bash`
- Tam güncelleme: `cd friday && git pull && sudo bash sunucu/kur.sh`
- Sistem ve Claude Code: ayda bir `sudo apt update && sudo apt upgrade`
- Hata kaydı: `sudo journalctl -u friday-sunucu -n 50` (sohbet metni kayda yazılmaz)
- Hafıza yedeği: `/var/lib/friday/backups` (son 14 açılış günü)

## Claude kullanımı

- **Model sabit:** sunucudaki her istek `claude-sonnet-5-6` ile gider (`sunucu.py` içinde `MODEL`). Hesabın varsayılan modeli
  kullanılmaz, başka bir model cevap verirse istek kesilir. Bilgisayardaki FRIDAY'in model seçimi değişmez.
- **Her sohbet ayrı oturum:** uygulamadaki her sohbet Claude Code'da kendi oturumuyla sürer. Claude'a yalnız yeni mesaj gider,
  öncesi oturumdadır ve kısa aralıklı mesajlarda istem önbelleğinden okunur. Uzun aradan sonra dönülen sohbette önbellek
  dolmuş olabilir; o zaman oturumun tamamı bir kez yeniden okunur. Konu değişince "Yeni" ile başlamak en az harcayanıdır.
- **Otomatik özet:** oturum yaklaşık 50 bin token olunca eski kısmı Claude Code özetler. Eski bir ayrıntı özette kalmamış
  olabilir; sohbetin tam kaydı FRIDAY'in hafızasında durur ve aranabilir.
- **Diskte:** oturum dosyaları FRIDAY'in kendi klasöründe (`/var/lib/friday/.claude`), sohbet kayıtlarıyla aynı izinlerle durur.
  Sohbeti silince oturumu da silinir. Oturum dosyası kaybolursa sohbet, kayıtlı geçmişten yeni oturumla sürer (son 6 konuşma
  tam, öncesi kısa özet).
