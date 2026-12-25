# Telefon uygulaması: sunucudaki FRIDAY, varsayılan asistan, "Hey Friday"

Uygulama iki FRIDAY'e bağlanabilir. **Otomatik**te önce bilgisayara bakar, bilgisayar kapalıysa sunucudakini açar.
Bilgisayar bağlantısı (Tailscale) eskisi gibi kalır; sunucu bağlantısı Tailscale istemez.

## 1. APK'yı derle (Windows, FRIDAY klasöründe)

Gerekenler: JDK 17, Android SDK (platform 34), Gradle 8.7+ ([KURULUM_PAKETLEME.md](KURULUM_PAKETLEME.md)).

```powershell
.\build_apk.ps1
```

- **Telefondaki APK hangi bilgisayarda derlendiyse orada derle.** İmza farklıysa Android üstüne kurmaz; kaldırıp kurmak
  eşleştirmeyi siler.
- İlk derlemede "Hey Friday" modeli (Vosk, Apache 2.0, ~40 MB) alphacephei.com'dan iner. İstemezsen: `-UyandirmaYok`.
- Çıktı `dist\FRIDAY.apk`. Telefona atıp üstüne kur. Yeni mikrofon servisi izni kurulumda kendiliğinden gelir.

## 2. Sunucuyu internete aç

Önce kurulum ve deneme bitmiş olmalı ([PAYLASIMLI_SUNUCU.md](PAYLASIMLI_SUNUCU.md)). Sunucuda:

```bash
sudo bash friday/sunucu/kur.sh ac       # kapatmak için: kapat
```

Komut önce giriş kapısını dener, sonra Tailscale Funnel'ı açar. Tailscale ilk seferde bir onay adresi yazar: hesap sahibi açıp
onaylar. nginx'e ve güvenlik duvarına dokunulmaz.

## 3. Telefonu bağla

Bağlantıyı ekrana yazdırmadan QR olarak gösterir (bilgisayarda, FRIDAY klasöründe; `SUNUCU` yerine ssh adresi):

```powershell
ssh SUNUCU friday-sunucu esle | python -c "import sys,qrcode; qrcode.make(sys.stdin.read().strip()).show()"
```

Uygulamada sağ üstteki **Menü** düğmesi > **Sunucuya bağlan** > **QR tara**. Bağlantı 10 dakika geçerli ve tek kullanımlık. Sohbete, maile
yapıştırma: içinde giriş anahtarı var.

Sonra aynı menüde **Hangi FRIDAY cevaplasın?**: Otomatik, Hep bilgisayar, Hep sunucu.

## 4. Varsayılan asistan

Menü > **Varsayılan asistan yap** > açılan ekranda **Dijital asistan uygulaması** > FRIDAY. Ana ekran tuşuna uzun basınca (ya
da alt köşeden kaydırınca) ekranın altında **küre** çıkar: dinler, cevabı yazar ve sesli okur, sonra kendiliğinden kapanır.
FRIDAY uygulaması açılmaz, arkadaki ekran olduğu gibi görünür; koyu ton yalnız yazıların arkasındadır. FRIDAY bir şey sorarsa
bir kez daha dinler. Düğme yoktur:

- **"Bitir"** (ya da "kapat", "bu kadar") veya boş yere dokunmak kapatır. **"Uygulamayı aç"** açık sohbetle uygulamayı açar.
  Bu sözler telefonda anlaşılır, Claude'a gitmez.
- Küreye dokunmak konuşmayı durdurur, boştayken yeniden dinletir. Cevaba dokununca ekranda kalır.
- Arama ve mesaj onayı sesle sorulur. Yalnız açık bir **"evet"** onaydır; "ara" ya da "tamam" demek ya da susmak onay
  sayılmaz. Komut çalıştırma gibi başka bir onay yalnız uygulamadaki karttan verilir.
 Uygulamanın içindeki mikrofon düğmesi eskisi gibi sürekli
konuşma içindir.
Güç tuşunun hangi asistanı açacağı telefonun markasına bağlıdır; bazılarında yalnız kendi asistanı seçilebilir.

## 5. "Hey Friday"

Menü > **"Hey Friday" ile uyanma**: Kapalı (varsayılan), Açık, Yalnız şarjdayken.

- Aynı konuşma panelini açar; uygulama açılmaz.
- Yalnız cümle "Hey Friday" ile **başlarsa** uyanır; ad cümlenin içinde geçince uyanmaz.
- Tanıma telefonun içinde ve internetsizdir. Uyandıktan sonraki cümleyi telefonun kendi konuşma tanıması yazıya çevirir.
- Mikrofon sürekli açık olduğu için pil kullanır. Sessizlikte yalnız ses seviyesi ölçülür. Gerçek tüketimi Ayarlar > Pil'den gör.
- Ekran kilitliyse önce kilidi açman istenir: FRIDAY sohbetleri okuyabilir ve komut çalıştırabilir.
- Telefon yeniden başlayınca gelen bildirime bir kez dokun: Android mikrofon servisini kendiliğinden başlattırmıyor.

## 6. Bilgisayar kapalıyken arama reddetme ve SMS

Anahtar aynı: **Aramaları FRIDAY cevaplasın**. Aramayı telefon reddeder ve SMS'i **yalnız telefon** atar. Arayan cevap yazarsa
metni önce bilgisayardaki FRIDAY hazırlar, ona ulaşılamazsa sunucudaki. Tek SMS gider. Kurallar değişmedi: yalnız cep
numarası, aynı numaraya 30 dakikada en çok bir, bir saatte en çok 5 cevap; kod, şifre ve ödeme bilgisi verilmez.

## 7. "Annemi ara": telefon arar, siz konuşursunuz

Sunucudaki FRIDAY'e "annemi ara" ya da "Ahmet'i ara" deyince telefon **normal hattan** arar, siz konuşursunuz.

- Uygulamanın yeni sürümü (versionCode 17) ve sunucunun güncel hâli birlikte gerekir. Eski uygulamada FRIDAY "yeni sürüm
  gerekiyor" der, öbür işler çalışmaya devam eder.
- Yeni sürüm ilk açılışta izin ekranını bir kez gösterir: **Telefon** iznini verin. İzin yoksa numara tuş takımına yazılır,
  yeşil tuşa siz basarsınız.
- Ad birden çok kişiye uyuyorsa ya da rehberde tam yoksa aramaz, sorar. Sözünüzde geçmeyen birini (ör. okuduğu bir sayfa
  istediyse) ancak onay kartıyla arar. 112 gibi kısa numaraları yalnız tuş takımına yazar, `*` ve `#` kodlarını hiç aramaz.
- FRIDAY görüşmede konuşamaz, bir şey iletemez. Görüşme başlayınca sesli sohbet kendiliğinden biter.
- Uygulama bilgisayardaki FRIDAY'e bağlıyken "ara" eskisi gibi bilgisayardaki WhatsApp'tan yapılır.

## 8. Sürüm 18 ile gelenler

- **Widget:** Menü > **Ana ekrana FRIDAY widget'ı ekle**. Dokununca konuşma paneli, kamera işaretine dokununca fotoğraf sorma.
- **Ana ekran:** çalan şarkı, son mailler ve günün randevuları kart olarak durur; ara, mesaj, alarm, müzik, fotoğraf ve araba
  düğmeleri üstte. Kartlar ve düğmeler Claude'a gitmez, kullanım sınırından yemez.
- **Fotoğraf ve dosya:** ataç düğmesiyle fotoğraf, PDF (en çok 25 sayfa, 8 MB), Word, Excel ve metin dosyası gönderilir.
  Fotoğraf telefonda küçültülür, içindeki konum bilgisi gitmez. Mesajda en çok 4 ek olur. Ekler sunucuda FRIDAY'in kendi
  klasöründe durur; sohbeti silince silinir, 60 günü ya da toplam 150 MB'ı geçince en eskiler silinir.
- **Müzik:** Spotify telefonda çalar (Premium gerekir). Girişi yoksa telefondaki Spotify'da aratıp çalmayı dener. Şarkı düğmeleri o an çalan
  uygulamaya (YouTube Music gibi) gider.
- **Mail ve takvim:** yalnız okur ve özetler. Sunucudaki FRIDAY'in mail yollayan ya da takvime yazan aracı yoktur.
- **Sabah özeti:** her sabah hava, randevular ve önemli mailler tek bildirimle gelir (ilk ayar 08:00). Ana ekrandaki zilden saat
  değişir ya da kapanır; "sabah özetini 9'a al" da olur. Claude'a gitmez.
- **"WhatsApp'tan ne geldi?":** telefondaki bildirimleri okur. Cevabı yalnız siz söyleyince, bildirimin üstünden yazar;
  sözünüzde geçmeyen biriyse önce onay kartı çıkar. Okunan bildirimler cevap için Claude'a gider; içinde kod ya da şifre
  geçen satırdaki sayılar gizlenir.
- **"En yakın eczane nerede?":** telefonun konumuna bakar, en yakınını söyler ve yol tarifini açar. OpenStreetMap'in arama
  hizmetine konum yaklaşık yüz metreye yuvarlanıp gider. Liste nöbetçi eczaneyi bilmez.
- **Araba modu:** "araba modunu aç" ya da Araba düğmesi. Düğmeler büyür, ekran açık kalır, her cevap sesli okunur.

**Yeni izinler** (hepsi isteğe bağlı, verilmeyenin yalnız kendi özelliği çalışmaz):

| İzin | Neden | Nereden |
|---|---|---|
| Konum | "En yakın ... nerede?" | İlk açılıştaki izin ekranı ya da Menü > **Telefon izinleri**; "uygulamayı kullanırken" yeter |
| Bildirim erişimi | "WhatsApp'tan ne geldi?", çalan şarkının adı | Menü > **Bildirimleri okuma izni** > listede FRIDAY |

Kamera izni istenmez: fotoğrafı telefonun kendi kamera uygulaması çeker. Bildirim erişimi satırı griyse önce Ayarlar >
Uygulamalar > FRIDAY > ⋮ > **Kısıtlanmış ayarlara izin ver**.

## 9. Sürüm 19: yeni görünüm

- **Ana ekran Büyük Küre'dir.** Yana kaydırınca **Kartlar** gelir. Sağ üstteki menüde **Ana ekran** satırından **Günün Akışı**
  seçilebilir; seçim telefonda saklanır.
- Üstteki arama çubuğu kalktı. **Aramaları FRIDAY cevaplasın** ve **Rahatsız Etme açıkken otomatik** menüde ve Kartlar'daki
  "Aramalara cevap" düğmesinde. Açıkken ana ekranda da yazar. Bilgisayardaki FRIDAY'e bağlıyken eski çubuk durur.
- Yazı boyutu, açık / koyu görünüm, renk, cevap özeni, girişli cihazlar ve uygulama ayarları aynı menüde.
- Açık bir sohbet varken ana ekranda **Sohbet** düğmesi, sohbette ev düğmesi çıkar.
- Küre telefonun tam çözünürlüğünde çizilir. Uygulama arka plandayken, ekran kapalıyken ve araba modunda çizim durur.
- **"Ekranda ne yazıyor?", "bu yorumu kim yazmış?":** FRIDAY ekrandaki uygulamanın yazılarını okur; yazılar yetmiyorsa (resim,
  video, Instagram gibi) ekran görüntüsü alıp ona bakar. Bakarken kendi panelini bir an gizler, arkadaki uygulamayı görür. Bir yere
  dokunması ya da kaydırması gerekirse panel arkaya geçer, cevap sesli gelir.
  - Görüntü cevap için Claude'a gider; telefona ve FRIDAY'in klasörüne ayrıca kaydedilmez, o sohbetin Claude kaydında kalır ve sohbet
    silinince silinir.
  - Android 11 ve FRIDAY'in erişilebilirlik izni gerekir. Kilitli ekranda ve görüntüyü engelleyen uygulamalarda (banka gibi) çalışmaz.
  - Yalnız sunucudaki FRIDAY'e bağlıyken görüntüye bakar; bilgisayardaki FRIDAY yazıları okur.
- Sayfa sunucudan gelir: önce sunucu güncellenir (`friday/sunucu/guncelle.sh`), sonra APK kurulur. Sürüm 18 de yeni sayfayı açar,
  yalnız eski çubuk üstte kalır.
- Yazı tipi Inter'dir (SIL OFL 1.1, `ui/yazi/LICENSE.txt`).

## Güvenlik

- Anahtarı olmayan biri adresi bulsa bile boş bir "bulunamadı" görür, orada FRIDAY olduğunu anlayamaz.
- Giriş için uzun anahtar ve cihaza özel kayıt birlikte gerekir. Yeni cihaz girince öbür cihazlara bildirim gelir.
- Telefon kaybolursa: menüdeki **Girişli cihazlar** ya da sunucuda `friday-sunucu cihazlar`, `friday-sunucu sil NUMARA`.

## Denenecekler (telefonda)

1. Bilgisayar açık, Otomatik: "Bilgisayar" yazıyor, yazışma eskisi gibi.
2. Tailscale'i telefonda kapat: birkaç saniyede "Sunucu"ya geçiyor, cevap geliyor.
3. Mikrofon, ana ekran tuşu ve "Hey Friday" ile birer soru.
4. "Dün hey friday dedim" gibi bir cümlede uyanmıyor.
5. "Bir dakika sonra bana su içmemi hatırlat": uygulama kapalıyken bildirim geliyor.
6. "Hey Friday" deyince başka bir uygulamanın üstünde yalnız panel açılıyor, cevap bitince kapanıyor.
7. Bir fatura fotoğrafı: çek, gönder, içindeki tutarı doğru okuyor mu.
8. "Tarkan çal", sonra ana ekrandaki sonraki şarkı düğmesi.
9. "WhatsApp'tan ne geldi?" ve "En yakın eczane nerede?".
10. Arama reddetme, SMS ve "ara" komutunu yalnız **kendi ikinci numaranla** dene.
11. Ana ekranda yana kaydır: Kartlar geliyor, küre takılmadan küçülüyor. Menüden Günün Akışı'nı seç, uygulamayı kapatıp aç.
12. "Hey Friday", sonra "bitir"; bir daha "Hey Friday", sonra "uygulamayı aç". Boş yere dokununca da kapanıyor.
13. Kendi ikinci numarana sesle mesaj iste: soruya "hayır" deyince gitmiyor, "evet" deyince gidiyor.
14. Instagram'da bir videonun yorumları açıkken "Hey Friday, bu yorumu kim yazmış?": panel bir an kaybolup dönüyor, cevap doğru
    kişiyi söylüyor. "Ekran görüntüsü alınamadı" derse Ayarlar > Erişilebilirlik > FRIDAY'i bir kez kapatıp açın.
