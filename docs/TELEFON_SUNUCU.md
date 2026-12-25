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
da alt köşeden kaydırınca) FRIDAY dinlemeye başlar, cevabı sesli okur ve yeniden dinler. Ses gelmeyince biter.
Güç tuşunun hangi asistanı açacağı telefonun markasına bağlıdır; bazılarında yalnız kendi asistanı seçilebilir.

## 5. "Hey Friday"

Menü > **"Hey Friday" ile uyanma**: Kapalı (varsayılan), Açık, Yalnız şarjdayken.

- Yalnız cümle "Hey Friday" ile **başlarsa** uyanır; ad cümlenin içinde geçince uyanmaz.
- Tanıma telefonun içinde ve internetsizdir. Uyandıktan sonraki cümleyi telefonun kendi konuşma tanıması yazıya çevirir.
- Mikrofon sürekli açık olduğu için pil kullanır. Sessizlikte yalnız ses seviyesi ölçülür. Gerçek tüketimi Ayarlar > Pil'den gör.
- Ekran kilitliyse önce kilidi açman istenir: FRIDAY sohbetleri okuyabilir ve komut çalıştırabilir.
- Telefon yeniden başlayınca gelen bildirime bir kez dokun: Android mikrofon servisini kendiliğinden başlattırmıyor.

## 6. Bilgisayar kapalıyken arama reddetme ve SMS

Anahtar aynı: **Aramaları FRIDAY cevaplasın**. Aramayı telefon reddeder ve SMS'i **yalnız telefon** atar. Arayan cevap yazarsa
metni önce bilgisayardaki FRIDAY hazırlar, ona ulaşılamazsa sunucudaki. Tek SMS gider. Kurallar değişmedi: yalnız cep
numarası, aynı numaraya 30 dakikada en çok bir, bir saatte en çok 5 cevap; kod, şifre ve ödeme bilgisi verilmez.

## Güvenlik

- Anahtarı olmayan biri adresi bulsa bile boş bir "bulunamadı" görür, orada FRIDAY olduğunu anlayamaz.
- Giriş için uzun anahtar ve cihaza özel kayıt birlikte gerekir. Yeni cihaz girince öbür cihazlara bildirim gelir.
- Telefon kaybolursa: sayfadaki **Cihazlar** düğmesi ya da sunucuda `friday-sunucu cihazlar`, `friday-sunucu sil NUMARA`.

## Denenecekler (telefonda)

1. Bilgisayar açık, Otomatik: "Bilgisayar" yazıyor, yazışma eskisi gibi.
2. Tailscale'i telefonda kapat: birkaç saniyede "Sunucu"ya geçiyor, cevap geliyor.
3. Mikrofon, ana ekran tuşu ve "Hey Friday" ile birer soru.
4. "Dün hey friday dedim" gibi bir cümlede uyanmıyor.
5. "Bir dakika sonra bana su içmemi hatırlat": uygulama kapalıyken bildirim geliyor.
6. Arama ve SMS'i yalnız **kendi ikinci numaranla** dene.
