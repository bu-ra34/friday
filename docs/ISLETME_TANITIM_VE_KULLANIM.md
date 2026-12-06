# FRIDAY — İşletmeler İçin Tanıtım ve Kullanım Kılavuzu

## 1. FRIDAY Nedir?

FRIDAY, **bilgisayarınızda yerel çalışan, Türkçe konuşan bir ofis asistanıdır.** Verileriniz buluta gönderilmez; müşteri, fatura ve belge bilgileriniz şirketinizin bilgisayarında kalır.

**Kimler için?** Muhasebe büroları, küçük ve orta ölçekli işletmeler, toptancılar, servis firmaları, serbest çalışanlar.

### Neler Yapar?

| İş | FRIDAY ile |
|---|---|
| Sipariş belgesinden fatura hazırlamak | Belgeyi sürükleyin, taslak fatura hazır |
| Müşteri (cari) ve stok sorgulamak | "ABC Teknoloji'nin VKN'si ne?" diye sorun |
| KDV ve toplam hesaplamak | Hatasız, kuruş hassasiyetinde otomatik |
| Gelen faturaları takip etmek | Klasörü izler, yeni fatura gelince haber verir |
| Telefondan onay vermek | Telegram'dan tek tuşla onay / iptal |
| Günlük özet almak | "/brifing" ile bekleyen işlerin özeti |
| Belgelerde arama | "Geçen ayki Anadolu Lojistik siparişi neydi?" |

### Neden Güvenli?

- **Onaysız hiçbir fatura kesinleşmez.** FRIDAY yalnızca *taslak* hazırlar; son karar her zaman sizindir.
- **Hesaplamayı yapay zekâ yapmaz.** Tutarlar, KDV ve toplam ayrı bir hesap motoruyla, yuvarlama kurallarına uygun hesaplanır.
- **VKN/TCKN kontrolü:** 10 haneli VKN ve 11 haneli TCKN, kontrol hanesiyle doğrulanır; hatalı numarayla taslak açılmaz.
- **Denetim kaydı:** Her taslak, onay ve iptal; kim, ne zaman bilgisiyle silinemez şekilde kaydedilir.
- **Telegram'da yalnızca yetkili kişi** onay verebilir; başkası bota yazsa bile işlem yapılmaz.

> **Önemli:** FRIDAY şu an **resmî e-Fatura / e-Arşiv göndermez.** Onaylanan fatura, arşive (HTML + JSON) kaydedilir ve muhasebe programınıza (Paraşüt, Logo, Mikro vb.) aktarılmaya hazır hâle gelir. Resmî gönderim, kullandığınız entegratör veya muhasebe programı üzerinden yapılır.

---

## 2. Kurulum (Bir Kez)

1. FRIDAY klasöründeki **`kurulum_sihirbazi.bat`** dosyasına çift tıklayın.
2. Sihirbaz gerekli bileşenleri kurar ve sağlık kontrolü yapar.
3. Şirket programınızla bağlantı (cari, stok) kurulum sırasında ayarlanır. Denemek için hazır **demo ERP** ile başlayabilirsiniz.
4. Kurulum bitince masaüstündeki **`start_friday.bat`** ile FRIDAY'i başlatın.

Sorun olursa: `python doctor.py` komutu her şeyi kontrol edip Türkçe rapor verir.

---

## 3. Fatura Kesme — Adım Adım

### Yöntem A: Belgeden (en kolay)

1. Müşteriden gelen **sipariş belgesini** (PDF, Word, Excel/CSV, TXT) FRIDAY penceresine **sürükleyip bırakın.**
2. Yazın veya söyleyin:
   > "Bu siparişin faturasını hazırla."
3. FRIDAY:
   - belgeden kalemleri okur,
   - müşterinin VKN'sini cari kayıtlardan bulur,
   - birim fiyat ve KDV oranını stoktan çeker,
   - **taslak faturayı** ekranda gösterir.
4. Taslağı kontrol edin: müşteri, kalemler, KDV, genel toplam.
5. Doğruysa **"Onayla"** butonuna basın. Yanlışsa "iptal et" deyin ya da düzeltmeyi söyleyin:
   > "Miktarı 10 değil 12 yap."

### Yöntem B: Sesli / Yazılı

> "ABC Teknoloji'ye 5 adet YAZ-001 ve 2 adet SUN-002 için fatura taslağı hazırla."

FRIDAY eksik bilgi varsa (ör. VKN) **uydurmaz, size sorar.**

### Yöntem C: Telefondan (Telegram)

| Komut | Ne yapar |
|---|---|
| `/faturalar` | Onay bekleyen taslakları listeler, her birinin altında **Onayla / İptal** butonu |
| `/brifing` | Bekleyen faturalar, iş akışları ve günün özeti |
| `/durum` | Sistemin çalışıp çalışmadığı |
| `/ara <kelime>` | Belgelerde arama |

Ofiste değilken bile taslakları görüp onaylayabilirsiniz.

### Onaydan Sonra

- Fatura `exports/invoices/` klasörüne **HTML (yazdırılabilir)** ve **JSON** olarak kaydedilir.
- Onaylı faturaları toplu **CSV** olarak dışa aktarıp muhasebe programınıza yükleyebilirsiniz:
  > "Onaylı faturaları CSV olarak dışa aktar."

---

## 4. Gelen Faturaları Otomatik Takip

Bir klasörü (ör. `Gelen Faturalar`) izlemeye alın:

> "Masaüstündeki Gelen Faturalar klasörünü fatura için izle."

Klasöre yeni bir belge düştüğünde FRIDAY VKN ve tutarları okur, size bildirim gönderir ve isterseniz taslak açar. **Hiçbir zaman kendiliğinden onaylamaz.**

---

## 5. Günlük Kullanım Örnekleri

- "Bekleyen faturaları göster."
- "Anadolu Lojistik'in vergi dairesi ne?"
- "LIS-004 stokta kaç tane var, fiyatı ne?"
- "Yeni cari ekle: Deniz Gıda Ltd., VKN 1234567890, Kadıköy VD."
- "Bu ay kaç fatura onaylandı, toplam tutar ne?"
- "Her pazartesi 9'da bekleyen faturaları Telegram'dan bana gönder."

---

## 6. Sık Sorulan Sorular

**Verilerim internete gidiyor mu?**
Hayır. Yapay zekâ modeli ve tüm veriler kendi bilgisayarınızda çalışır. Telegram'ı açarsanız yalnızca bildirim ve özet mesajları Telegram üzerinden size iletilir.

**Yapay zekâ yanlış hesaplarsa?**
Hesaplamayı yapay zekâ yapmaz; ayrı ve test edilmiş bir hesap motoru yapar. Yapay zekâ yalnızca bilgileri toplar.

**Yanlışlıkla onaylarsam?**
Her onaydan önce özet kartı çıkar. Onaylanan kayıt denetim günlüğünde durur; resmî gönderim muhasebe programınızda yapıldığından orada düzeltilebilir.

**Kendi muhasebe programımla çalışır mı?**
Evet, bir bağlayıcı ile (Paraşüt, Logo, Mikro, Excel, SQL veritabanı vb.). Teknik ayrıntı: `docs/KURUMSAL_OTOMASYON.md`.

**Nasıl bir bilgisayar gerekir?**
Windows 10/11, en az 16 GB RAM önerilir. Ekran kartı varsa daha hızlı çalışır.

---

## 7. Destek

Kurulum, şirket programınıza bağlantı ve eğitim için iletişime geçin: **[iletişim bilgisi]**
