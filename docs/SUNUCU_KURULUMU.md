# FRIDAY'i hep açık bir sunucuya kurma (sunucu modu)

Bilgisayar kapalıyken telefondan yazdığında ya da konuştuğunda cevabı Claude'dan, kendi aboneliğinden veren küçük FRIDAY.
Oracle'ın ücretsiz Arm sunucusu (Ubuntu 24.04) için yazıldı; Ubuntu 24.04 olan her sunucuda çalışır.

**Sunucuda başka bir site de çalışıyorsa** bu tarifi değil [PAYLASIMLI_SUNUCU.md](PAYLASIMLI_SUNUCU.md) tarifini kullan.

**Sunucudaki FRIDAY'de olan:** sohbet, internette arama, sayfa okuma, kendi hafızası, hedefler, saat, döviz, hava, namaz
vakti; telefonun mikrofonuyla konuşma (Chrome).
**Olmayan:** bilgisayarı ve dosyaları yönetme, komut çalıştırma, ekran, kamera, müzik, mail, takvim, hatırlatma.
Bunlar bilgisayardaki FRIDAY'de. İki FRIDAY'in hafızası ayrıdır.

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

Adresi telefonda **Chrome** ile aç, 8 haneli kodu gir, Chrome menüsünden **Ana ekrana ekle**. Kod 10 dakika geçerlidir ve
her yeni cihaz için yenisi gerekir. Bilgisayara bağlı FRIDAY uygulaması olduğu gibi kalır; bu ayrı bir simge olur.

## 6. Tailscale olmadan erişim (isteğe bağlı, internete açar)

```bash
sudo bash friday/sunucu/kur.sh ac      # aç
sudo bash friday/sunucu/kur.sh kapat   # kapat
```

Açılınca adresi bilen herkes giriş sayfasını görebilir ama içeri giremez: hem adresteki uzun anahtar hem de sunucuda
üretilen kod gerekir. Kod beş yanlış denemede ölür.

## Koruma

- FRIDAY yalnız 127.0.0.1'i dinler; Oracle güvenlik listesinde yeni kapı açılmaz.
- Sunucuda komut, Python ve dosya aracı yok. Okunan bir sayfa Claude'u kandırsa bile sunucuda çalıştıracak bir şey bulamaz.
- Ayrı, yetkisiz bir kullanıcıyla çalışır; kendi kodunu değiştiremez, iç ağa ve Oracle'ın bilgi adresine erişemez.
- Telefon kaybolursa: `friday-sunucu cihazlar`, sonra `friday-sunucu sil NUMARA`. Açık bağlantı da birkaç saniyede kesilir.
- Kurulum oturunca 22 numaralı kapıyı (SSH) Oracle'ın **Security List** sayfasından kapatıp SSH'ı Tailscale adresinden
  yapabilirsin: `ssh -i $HOME\.ssh\oracle.key ubuntu@friday-sunucu`. Kapatmadan önce bu yoldan bağlanabildiğini gör.

## Oracle'ın geri alma kuralı

Oracle, 7 gün boyunca işlemci, ağ ve bellek kullanımının **üçü birden** %20'nin altındaysa ücretsiz sunucuyu geri
alabileceğini yazıyor. Büyük sunucu seçmemenin nedeni bu. İlk hafta sunucunun **Metrics** sayfasındaki Memory
Utilization'a bak. Boşa yük üretme. Ücretli plana (Pay As You Go) geçmek bir güvence değil: Oracle'ın sayfası bunun geri almayı kaldırdığını yazmıyor
ve o planda sınırı aşan kullanım karta yansır.

Oracle ayrıca 30 gün hiç kullanılmayan hesabı kapatabileceğini yazıyor: ayda bir Oracle hesabına gir.

## Bakım

- Güncelleme: `cd friday && git pull && sudo bash sunucu/kur.sh`
- Sistem ve Claude Code: ayda bir `sudo apt update && sudo apt upgrade`
- Hata kaydı: `sudo journalctl -u friday-sunucu -n 50` (sohbet metni kayda yazılmaz)
- Hafıza yedeği: `/var/lib/friday/backups` (son 14 açılış günü)
