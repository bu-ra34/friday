# Telefonu FRIDAY'e Bağlama

Telefonunuzdan FRIDAY'e evde de dışarıda da güvenle ulaşırsınız. Bağlantı **Tailscale** (ücretsiz, şifreli özel ağ) üzerinden kurulur; FRIDAY internete açılmaz.

## 1. Bilgisayarda

1. FRIDAY klasöründeki **`telefon_bagla.bat`** dosyasına çift tıklayın (ya da Kurulum Sihirbazı'nın son adımındaki **Telefonu Bağla** düğmesine basın).
2. Tailscale kurulu değilse "kurulsun mu?" diye sorar: **E** deyin. Windows izin isterse **Evet** deyin.
3. Tarayıcıda Tailscale giriş sayfası açılırsa Google/Microsoft/Apple hesabınızla giriş yapın. **Telefonda da bu hesabı kullanacaksınız.**
4. Sonunda tarayıcıda büyük bir **QR kod** sayfası açılır. Bu sayfayı açık bırakın.
5. Pencere "FRIDAY'i kapatıp yeniden açın" derse: saat yanındaki FRIDAY simgesi > Çıkış, sonra FRIDAY'i yeniden açın.

QR kodu daha sonra tekrar görmek için: FRIDAY penceresi > Komut Merkezi > **Telefon** sekmesi > **QR Kodu Göster**.

## 2. Telefonda (Android)

1. Play Store'dan **Tailscale** uygulamasını kurun, açın ve bilgisayardaki **aynı hesapla** giriş yapın. VPN izni sorarsa **İzin ver** deyin.
2. **FRIDAY.apk** dosyasını telefona alıp açın. "Bilinmeyen kaynaklardan yüklemeye izin ver" uyarısı çıkarsa izin verip kurun.
3. FRIDAY uygulamasını açın. Tailscale'in bağlı olduğunu kontrol eder.
4. **QR tara**'ya basın ve bilgisayardaki QR kodu okutun. Bitti.
5. Önerilir: Android **Ayarlar > Ağ (Bağlantılar) > VPN > Tailscale ⚙ > Her zaman açık VPN** (Always-on VPN) açın. Böylece Tailscale kendiliğinden kapanmaz ve FRIDAY bağlantısı kopmaz.

## 3. Telefonda iş yaptırma (Termux gerekmez)

Bilgisayardaki FRIDAY'e "telefonda alarm kur", "Spotify'ı aç", "fenerini yak", "şarj kaç?", "WhatsApp'tan Efe'ye 'geliyorum' yaz" gibi komutlar verebilirsiniz. Desteklenenler: uygulama açma (adı yaklaşık yazılabilir), adres açma, alarm, zamanlayıcı, fener, ses düzeyi, pil, bildirim, pano, WhatsApp mesajı, Instagram DM.

- **Sürüm 1.4+: telefonun tam kontrolü.** FRIDAY telefonun ekranını okuyabilir (`screen`), dokunabilir (`tap`), yazabilir (`type`), geri / ana ekran / son uygulamalar tuşlarına basabilir ve kaydırabilir. Özel komutu olmayan uygulamalarda da işi kendisi adım adım yapar: uygulamayı açar, ekrana bakar, dokunur/yazar ve sonucu ekranda görür. "Instagram'dan efe.yilmaz'a 'selam' yaz" demeniz yeterli: sohbet açılır, mesaj yazılır ve gönderilir. Bunun için aşağıdaki **Erişilebilirlik** izni açık olmalı.

- **Sürüm 1.3+: uygulama kapalıyken de çalışır.** Eşleştirdikten sonra arka planda bir bağlantı kalır; bildirim çubuğunda sessiz bir **"FRIDAY bağlı"** bildirimi görünür. Telefon yeniden açılınca kendiliğinden başlar. Bildirim "bilgisayara ulaşılamıyor" diyorsa Tailscale'i ve bilgisayarda FRIDAY'i kontrol edin; "PC sürümü eski" diyorsa bilgisayardaki FRIDAY'i güncelleyin.
- Uygulama açılınca eksik izinleri **birer kez** açıklar (sonra uzun basma menüsü > **Arka plan izinleri**'nden ✓/✗ durumu görülür):
  - **Diğer uygulamaların üzerinde göster:** telefon cebinizdeyken "Spotify'ı aç", alarm gibi ekran açan komutlar için gerekir. Yoksa FRIDAY bunu söyler.
  - **Pil kısıtlaması yok:** ekran kapalıyken bağlantının kopmaması için.
  - **Erişilebilirlik > "FRIDAY telefon kontrolü"** (1.3'te adı "FRIDAY WhatsApp gönderici"): WhatsApp/Instagram'da Gönder'e basmak ve ekran kontrolü için. Tüm uygulamalarda çalışır, ama ekranı yalnız bilgisayardan bir komut gelince okur/kullanır ve içeriğini kaydetmez. Kapalıysa WhatsApp sohbeti açılır, mesaj yazılı gelir ve Gönder'e siz basarsınız; ekran komutları ve Instagram çalışmaz. 1.4'e güncelledikten sonra çalışmıyorsa bu izni bir kez kapatıp açın. Android 13+ ayarı gri gösterirse: Ayarlar > Uygulamalar > FRIDAY > ⋮ > **Kısıtlanmış ayarlara izin ver**, sonra tekrar açın.
- **WhatsApp:** kişi rehberden (yaklaşık adla) bulunur, bunun için **Kişiler** izni istenir; numara da yazılabilir. Birden çok kişi uyarsa FRIDAY hangisi olduğunu sorar. Telefon kilitliyse mesaj gönderilmez, FRIDAY bunu söyler.
- **Instagram:** kullanıcı adıyla (@ olmadan) çalışır; telefonda Instagram'a giriş yapılmış olmalı. Telefon kilitliyse mesaj gönderilmez.
- 1.2 ve öncesi: komutlar yalnız **FRIDAY uygulaması telefonda açıkken** çalışır. Telefon hiç bağlı değilse FRIDAY "Telefon bağlı değil — telefonda FRIDAY uygulaması açık olmalı." der.
- Eski Termux köprüsü kuruluysa önce o kullanılır; hafıza eşitleme (sync) yalnız Termux ile çalışır.
- İlk açılışta bildirim, mikrofon ve kişiler izni sorulur; bildirim ve WhatsApp komutları için izin verin.

## Aramalar (sürüm 1.6.1)

> **Uyarı (WhatsApp kullanım koşulları):** FRIDAY, WhatsApp Desktop'u pencere otomasyonuyla (düğmelere kendisi basarak) kullanır. Bu, WhatsApp'ın kullanım koşullarına **aykırıdır** (otomatik/yetkisiz erişim yasağı). WhatsApp bunu fark ederse hesabınızı geçici ya da kalıcı olarak kısıtlayabilir. Bu riski kabul etmiyorsanız WhatsApp aramalarını kapatın (`data/wacall.json` içinde `"mode": "off"`); SMS otomatik cevabı bundan etkilenmez.

### Ne çalışır

- **Sesli aramalar WhatsApp Desktop'tan (bilgisayarda):** "kuaförü ara, bu hafta akşam 6'dan sonra randevu al", "annemi ara ve akşam geleceğimi söyle". Kişi önce telefonun rehberinden (telefon bağlıysa), bulunamazsa WhatsApp'ın arama kutusundan bulunur; birden çok kişi uyarsa FRIDAY sorar. Numara verilirse `whatsapp://send?phone=` ile sohbet açılır ve sesli arama düğmesine basılır. FRIDAY sesini **CABLE Input**'a (VB-Cable) çalar, WhatsApp mikrofon olarak **CABLE Output**'u kullanır; karşı taraf bilgisayar hoparlöründen (WASAPI loopback) dinlenir.
- **Kimlik:** FRIDAY her görüşmenin ilk cümlesinde kendini tanıtır: "Merhaba, ben <adınız>'ın asistanı FRIDAY."
- **"Aramaları FRIDAY cevaplasın" anahtarı (1.6.1):** aramaları FRIDAY'in cevaplayıp cevaplamayacağını belirleyen tek AÇ/KAPA anahtarı. Üç yerde aynı anahtar bulunur ve iki yönlü eşitlenir (telefonun arka plan bağlantısı üzerinden, birkaç saniye içinde):
  - bilgisayarda FRIDAY penceresinin **Telefon** sekmesinin en üstü,
  - telefonda FRIDAY uygulamasının ana ekranının en üstü,
  - telefondaki kalıcı FRIDAY bildiriminin **"Kapat: aramaları ben cevaplarım" / "Aç: aramaları FRIDAY cevaplasın"** düğmesi.

  Anahtarın yanında durumu yazar: **Açık**, **Kapalı** ya da **Rahatsız Etme nedeniyle açık**. Altındaki ikincil seçenek **"Rahatsız Etme açıkken otomatik"** (varsayılan AÇIK): telefon Rahatsız Etme'ye geçince anahtar kendiliğinden açılır. Anahtarı **KAPALI**'ya getirirseniz FRIDAY hiçbir aramayı cevaplamaz, Rahatsız Etme açık olsa bile; bu kapatma o Rahatsız Etme süresince geçerlidir, Rahatsız Etme bir sonraki açılışta yine otomatik devreye girer (bunu da istemiyorsanız "Rahatsız Etme açıkken otomatik"i kapatın). Sesle: "aramalara sen bak" / "aramaları sen cevapla" (aç), "aramaları bırak" / "artık ben bakarım" / "aramaları cevaplama" (kapat), "aramaları kim cevaplıyor?" (durum).
- **Meşgul modu** (anahtarın eski adı): "meşgulüm, aramalara sen bak" / "meşgul modunu kapat" / "meşgul modu açık mı?" da çalışır. Anahtar açıkken:
  - **WhatsApp'tan gelen arama** bilgisayarda yaklaşık **6 sn** sonra cevaplanır; arayana müsait olmadığınız söylenir ve mesajı alınır. Gecikme sesle değiştirilebilir ("8 saniye sonra cevapla").
  - **Hücresel (SIM) gelen arama** telefonda birkaç çalıştan sonra **reddedilir** ve arayana şu SMS gider: "Merhaba, ben <adınız>'ın asistanı FRIDAY. Kendisi şu an müsait değil. Buraya yazabilir veya WhatsApp'tan arayabilirsiniz."
- **SMS yazışması:** arayan bu SMS'e cevap yazarsa FRIDAY kısa bir yazışma yürütür (aynı güvenlik kuralları): numara başına en çok **5 mesaj** ve **1 saat**; sonra "Notunuzu aldım…" deyip bırakır ve size özet bildirimi gelir. Kurallar: aynı numaraya **30 dakikada en çok bir** otomatik SMS; kısa kodlara (ör. 4 haneli servis numaraları), sabit hatlara, gizli numaralara ve harfli gönderenlere **asla** SMS atılmaz. Yalnız FRIDAY'in az önce SMS attığı numaralardan gelen SMS'ler okunur; diğer SMS'lerinize dokunulmaz. Bilgisayar kapalıysa ilk SMS yine gider, cevap verilmez.
- **Açmadığınız aramalara SMS (1.6.2):** "açmazsam arayanlara mesaj at" / "cevapsız aramalara mesaj gönder" deyin (kapatmak: "açmadığım aramalara mesaj atma"). Bu, aramaları cevaplama anahtarından bağımsızdır: telefon normal çalar, siz açmazsanız ya da reddederseniz arama bitince arayana şu SMS gider: "Merhaba, ben <adınız>'ın asistanı FRIDAY. Kendisi şu an telefona bakamadı, size en kısa sürede dönecek. İsterseniz buraya yazabilirsiniz." Yukarıdaki SMS kuralları ve yazışma aynen geçerlidir; "kim aradı" bunları "Cevapsız arama" olarak gösterir. Telefonda FRIDAY 1.6.2 gerekir.
- **Rahatsız Etme:** telefondaki menüde de **"Rahatsız Etme açıkken aramaları reddet ve SMS at"** olarak bulunur; yukarıdaki "Rahatsız Etme açıkken otomatik" seçeneğiyle aynı ayardır.
- **Görüşmeden sonra:** yazıya dökülmüş konuşma ve kısa özet bildirim olarak gelir ve geçmişe kaydedilir. "Kim aradı?", "son aramalar", "kim yazdı?" iki kanalı da (WhatsApp ve hücresel/SMS) gösterir. **Ses kaydedilmez**, yalnız metin saklanır.
- **Randevu:** FRIDAY verdiğiniz kısıtları (gün, saat aralığı) iletir; aramadan önce Google Takvim'e bakar, uygun saat kısıtlara uyuyor ve takvim boşsa kabul eder ve takvime ekler; yoksa "<adınız> ile teyitleşip sizi tekrar arayacağım" der. Karşı tarafa yalnız adınız verilir.
- **Güvenlik:** FRIDAY doğrulama kodu, şifre, kart/IBAN bilgisi vermez, para göndermez, ödeme yapmaz; böyle bir istekte kibarca reddedip görüşmeyi bitirir. Bir görüşme en fazla **10 dakika** sürer (`FRIDAY_CALL_MAX_SEC`).
- **Hız:** görüşmede en hızlı yerel model kullanılır (araç yok, web yok, cevaplar 1–2 cümle); cevap ~2 sn'den uzun sürerse FRIDAY "Bir saniye..." der.

### Ne çalışmaz ve neden

- **FRIDAY hücresel (SIM) aramada konuşamaz.** Root'suz Android'de uygulamalar görüşmenin giden sesine (uplink) ses veremez; 1.5'teki "telefon hoparlöründen konuş" yolu çoğu telefonda karşı tarafa ulaşmıyordu (yankı giderme FRIDAY'in sesini siliyordu). Bu yol 1.6'da **kaldırıldı** (eski kod `backups/v1.5.1-calls/`). Bilgisayardaki FRIDAY'de "X'i ara" her zaman WhatsApp Desktop'tan yapılır. Sizin konuşacağınız normal hat araması yalnız sunucudaki FRIDAY'dedir ([TELEFON_SUNUCU.md](TELEFON_SUNUCU.md)).
- **Yedek yol yok:** WhatsApp Desktop hazır değilse FRIDAY aramayı yapmaz ve neyin eksik olduğunu söyler (hücresel aramaya sessizce düşmez).
- Windows **Telefon Bağlantısı** (Phone Link) yolu da kaldırıldı: telefonun Bluetooth ile yanınızda olmasını gerektiriyordu ve reddet+SMS ile çakışıyordu.
- Karşı taraf WhatsApp kullanmıyorsa FRIDAY onu arayamaz.
- Android 9'dan eski telefonlarda hücresel arama reddedilemez, dolayısıyla SMS de gönderilmez.

### Kurulum

#### Tek tık kurulum (1.6.1)

Bilgisayarda FRIDAY'e **"aramaları kur"** deyin ya da **Telefon** sekmesinde **WhatsApp aramalarını kur**'a basın (ilk kurulum sihirbazında da **4. Aramalar** adımı aynı işi yapar). FRIDAY eksikleri sırayla kendisi giderir ve her adımı canlı gösterir; sonunda ✓ listesi çıkar:

1. **Python ses ve otomasyon kütüphaneleri** (`soundcard`, `pywinauto`, `sounddevice`, `numpy`, `psutil`) eksikse `pip` ile kurulur.
2. **Sanal ses kablosu (VB-Audio Virtual Cable):** kurulum paketi yalnız `vb-audio.com`'dan (https) indirilir, Windows imzası (**VB-Audio** / Vincent Burel) doğrulanır; imza tutmazsa kurulum durdurulur. Sonra sessiz kurulum başlar: **Windows yönetici onayına (UAC) "Evet" deyin** — sizden istenen tek onay budur. Cihazlar (CABLE Input/Output) görünmezse FRIDAY bilgisayarı yeniden başlatmanızı söyler; sonra "aramaları kur"u bir kez daha deyin.
3. **WhatsApp Desktop** kurulu değilse `winget` ile Microsoft Store'dan kurulur (olmazsa Store sayfası açılır, **Yükle**'ye basın) ve açılır.
4. **Giriş:** WhatsApp'ta oturum yoksa ekranda şu yazı çıkar: "Telefonunuzda WhatsApp > Bağlı cihazlar > Cihaz bağla ile ekrandaki QR'ı okutun". QR'ı okutun; FRIDAY girişi kendisi fark eder.
5. **WhatsApp'ın mikrofonu = CABLE Output** yalnız WhatsApp için ayarlanır; **varsayılan mikrofonunuz değişmez**. FRIDAY sesini CABLE Input'a çalar, karşı tarafı WhatsApp'ın çıkış cihazından (loopback) dinler.

Kurulum tekrar çalıştırılabilir: hazır olan adımlar "zaten kurulu" diye geçilir. Bir WhatsApp araması istediğinizde eksik varsa FRIDAY kurmayı önerir ("evet" demeniz yeterli). Durumu görmek için FRIDAY'e **"WhatsApp aramaları hazır mı?"** deyin (`phone_do` action=`call_pc_status`): her eksik ve nasıl giderileceği Türkçe yazılır.

**Telefonda:** 1.6.1'e güncelledikten sonra FRIDAY uygulaması ilk açılışta bir kez **İzinleri ver** ekranını gösterir (eşleştirme ekranında da **③ İzinler** kartı vardır): mikrofon, bildirim, kişiler, telefon durumu, arama kayıtları, aramaları yönetme ve SMS gönderme/alma tek seferde istenir; Android her birini sırayla sorar, **İzin ver**'e basın. Sonradan uzun basma menüsü > **Arama ve SMS izinleri** aynı akışı açar.

#### Elle kurulum (yedek)

Tek tık kurulum bir adımda takılırsa (ör. şirket bilgisayarında yönetici izni yoksa) aynı adımları elle yapabilirsiniz:

1. **WhatsApp Desktop:** Microsoft Store'dan kurun, açın, telefonla QR kodu okutup giriş yapın ve açık bırakın.
2. **VB-Audio Virtual Cable** (ücretsiz): https://vb-audio.com/Cable/ > VBCABLE_Driver_Pack indirin, `VBCABLE_Setup_x64.exe`'yi **yönetici olarak** kurun, bilgisayarı yeniden başlatın.
3. Python paketleri: `python -m pip install soundcard pywinauto sounddevice numpy psutil` (hoparlör dinleme ve pencere otomasyonu).
4. **WhatsApp'ın mikrofonu:** Ayarlar > Sistem > Ses > **Ses karıştırıcı** > WhatsApp > Giriş cihazı = **CABLE Output (VB-Audio Virtual Cable)**. (WhatsApp'ın kendi Ayarlar > Sesli ve görüntülü bölümünden de seçilebilir.) Varsayılan mikrofonunuzu değiştirmeyin.
5. **Telefonda:** FRIDAY uygulamasında uzun basma menüsü > **Arama ve SMS izinleri**.

Ayarlar `data/wacall.json` dosyasındadır: `"mode": "off"` WhatsApp aramalarını tamamen kapatır, `"delay"` gelen WhatsApp aramasını kaç saniye sonra cevaplayacağını belirler.

**Doğrulanmamış:** WhatsApp Desktop'un düğme adları sürüme ve dile göre değişebilir; FRIDAY önce otomasyon kimliklerini, sonra Türkçe/İngilizce adları dener, bulamazsa "… düğmesi bulunamadı" diye açık bir hata verir.

## 4. Güncellemeler

Yeni bir FRIDAY sürümü yayınlanınca bilgisayar bunu açılışta ve 6 saatte bir kontrol eder (GitHub'a erişim bilgisayardaki `gh` girişiyle ya da `GITHUB_TOKEN` ile; anahtar telefona gönderilmez).

- **Telefonda:** "Yeni sürüm vX.Y mevcut" kutusunda **Güncelle**'ye basın. APK bilgisayar üzerinden indirilir ve Android yükleyicisi açılır. İlk seferde Android "bilinmeyen uygulamaları yükleme" iznini sorar: FRIDAY için izin verip geri dönün ve **Güncelle**'ye tekrar basın.
- **Bilgisayarda:** aynı kutuda **Sürüm sayfası** düğmesi vardır. Yeni paketi indirip FRIDAY klasörünün üzerine açın (ya da klasörde `git pull`), sonra FRIDAY'i yeniden başlatın.
- **Kapat** o sürüm için bildirimi bir daha göstermez. Kontrolü kapatmak için: `FRIDAY_UPDATE_CHECK=0`.

## Bağlantı koparsa

- **Bilgisayarda teşhis:** `telefon_bagla.bat --kontrol` hiçbir şeyi değiştirmeden her adımı ✓ / ✗ ile gösterir (Tailscale kurulu/hizmet/bağlı mı, anahtar süresi, HTTPS yönlendirmesi, FRIDAY 127.0.0.1:8770'te ve `https://<bilgisayar>.ts.net` adresinde cevap veriyor mu, bilgisayar uykuya geçiyor mu) ve her ✗ için çözümü yazar.
- **FRIDAY kendisi de bakar (1.4.1+):** uzaktan erişim açıksa dakikada bir Tailscale'i denetler. Bağlantı kapatılmışsa (oturum açıkken) yeniden açar, kaybolan HTTPS yönlendirmesini yeniden kurar, durmuş Tailscale hizmetini başlatmayı dener. Kendisi çözemediğinde (yeniden giriş gerekiyor, anahtar süresi doluyor, bilgisayarın Tailscale adı değişti) **bir kez** uyarı ve Windows bildirimi gösterir; durum Komut Merkezi > **Telefon** sekmesinde de yazar. Kapatmak için: `FRIDAY_REMOTE_MONITOR=0`.
- **Anahtar süresi:** Tailscale cihaz anahtarları varsayılan olarak ~180 günde dolar ve bağlantı kopar. https://login.tailscale.com/admin/machines sayfasında bilgisayarın (ve telefonun) satırındaki **⋯ > Disable key expiry** ile kalıcı çözün.
- **Bilgisayar adı değişti:** FRIDAY yeni adresi kendiliğinden kabul eder; telefonu yeniden eşleştirin (bilgisayarda Telefon > **QR Kodu Göster**, telefonda ekrana uzun basıp **Yeniden eşleştir**).
- **Uyku:** uyuyan bilgisayara telefon ulaşamaz. Bilgisayar prizdeyken uyumasın diye: Ayarlar > Sistem > Güç ve pil > Ekran ve uyku > prizdeyken uyku: **Hiçbir zaman** (`telefon_bagla.bat` kurulumda bunu sorar; ekran yine kapanır).
- **Telefonda** bildirim ve hata ekranı nedeni söyler: **Tailscale kapalı** (dokununca Tailscale açılır), **Bilgisayar kapalı ya da uykuda**, **FRIDAY bilgisayarda çalışmıyor**, **Eşleştirme geçersiz**. Wi-Fi ↔ mobil veri geçişlerinde uygulama beklemeden yeniden bağlanır.

## Sorun giderme

| Belirti | Çözüm |
|---|---|
| "Python 3.11+ bulunamadı" | Önce `kurulum_sihirbazi.bat` ile FRIDAY kurulumunu tamamlayın. |
| "Tailscale kurulamadı" | https://tailscale.com/download/windows adresinden elle kurun, sonra `telefon_bagla.bat`'ı tekrar çalıştırın. |
| Giriş sayfası açılmadı / giriş tamamlanmadı | Saat yanındaki Tailscale simgesine sağ tıklayın > **Log in**. Sonra `telefon_bagla.bat`'ı tekrar çalıştırın. |
| "HTTPS yönlendirmesi açılamadı" | https://login.tailscale.com/admin/dns sayfasında **MagicDNS** ve **HTTPS Certificates** açık olmalı. Açıp tekrar çalıştırın. |
| Telefonda sayfa açılmıyor | Bilgisayarda `telefon_bagla.bat --kontrol` çalıştırın. Telefonda Tailscale açık ve bağlı mı? İki cihaz aynı hesapta mı? |
| "Yetkisiz" / anahtar hatası | FRIDAY'i kapatıp yeniden açın, sonra QR'ı yeniden okutun. |
| Telefon kayboldu / anahtar paylaşıldı | FRIDAY'i kapatın, FRIDAY klasöründeki `ui_remote_token.txt` dosyasını silin, `telefon_bagla.bat`'ı yeniden çalıştırıp yeni QR'ı okutun. Eski bağlantı artık çalışmaz. Kaybolan telefonu Tailscale yönetim panelinden de kaldırın. |

## Güvenlik notları

- QR kod gizli bir anahtar içerir: ekran görüntüsünü paylaşmayın. Eşleştirme sayfası bilgisayarın geçici klasöründe (`%TEMP%\friday_telefon\eslestir.html`) durur; işiniz bitince silebilirsiniz.
- FRIDAY yalnız Tailscale ağınızdaki cihazlardan ve anahtarla açılır. `telefon_bagla.bat` yalnız `tailscale serve` (ağ içi HTTPS) kullanır, `funnel` (herkese açık internet) kullanmaz.
- Ayarlar: kullanıcı ortam değişkenleri `FRIDAY_REMOTE_HOSTS` / `FRIDAY_PWA_HOSTS` ve arka plan servisi için `servis_env.json` (ikisi de repoya girmez).
