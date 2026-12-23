# FRIDAY paketleme: Windows EXE ve Android APK

## 1. Windows EXE (başlatıcı)

`dist\FRIDAY.exe`, `start_friday.bat` ile aynı işi yapan küçük (~7 MB) bir **başlatıcıdır**: Python 3.11+ bulur ve
`tray.py`'yi (yoksa `friday.py --pencere`) pencere açmadan başlatır. Modeller (`models/`, `llama/`, `*.gguf`),
`memory.db`, token'lar, `credentials.json`, `SOUL.md`, `efatura.json`, `channels.json`, `bridge_secret.txt`
pakete **girmez**; exe FRIDAY klasörünü kullanır.

```powershell
.\build_exe.ps1        # PyInstaller yoksa kurar; çıktı: dist\FRIDAY.exe
```

- Exe'yi FRIDAY klasörüne (ya da bir alt klasörüne) koyun veya `FRIDAY_HOME` ortam değişkenini FRIDAY klasörüne ayarlayın.
- Kontrol: `FRIDAY.exe --version`, `FRIDAY.exe --dry-run` (ne çalıştıracağını yazar), `--help`.
- Simge: `mobile\pwa\icon-512.png` -> `packaging\friday.ico` (Pillow varsa otomatik üretilir).
- Hedef makinede Python 3.11+ ve `requirements.txt` kurulu olmalıdır (kurulum için `setup_friday.ps1`).

## 2. Android APK

`packaging\android` küçük bir uygulamadır: bilgisayardaki FRIDAY PWA'sını tam ekran WebView'de açar
(mikrofon izni dahil). Telefon bilgisayara **Tailscale** üzerinden ulaşır, bu yüzden ev dışında da çalışır.
APK'ya adres gömmek gerekmez; eşleştirme telefonda yapılır.

### İlk açılış (telefonda, bir kere)

1. **① Tailscale** — kurulu değilse "Tailscale'i yükle" Play Store'u açar; kuruluysa ✓ görünür ve
   "Tailscale'i aç" çıkar. Tailscale'e **bilgisayardakiyle aynı hesapla** girip bağlantıyı (VPN) açın.
2. **② Bağlan** — "QR kodu tara" ile bilgisayardaki FRIDAY'in gösterdiği QR'ı okutun
   (Google kod tarayıcı; kamera izni istemez). QR okunamazsa bağlantı kodunu kopyalayıp
   "Bağlantı kodunu yapıştır"a basın (pano okunur, gerekirse elle düzenlenir).

Kod biçimi: `https://<pc>.<tailnet>.ts.net/?t=<anahtar>`. Uygulama `t=` olmayan kodları reddeder;
`.ts.net` olmayan ya da `http`/IP adreslerini (yerel ağ) **uyarıyla** kabul eder — bunlar yalnızca aynı Wi-Fi'da çalışır.
Adres telefona kaydedilir, sonraki açılışlarda doğrudan FRIDAY açılır.

### Bağlanamazsa

Uygulama Türkçe bir hata ekranı gösterir (Tailscale kurulu değil / VPN kapalı / PC'de FRIDAY kapalı ya da uykuda;
401/403 gelirse "eşleştirme geçersiz") ve üç düğme sunar: **Tekrar dene**, **Tailscale'i aç**, **Yeniden eşleştir**
(kayıtlı adresi ve çerezleri siler, eşleştirme ekranına döner). FRIDAY açıkken ekrana **uzun basınca** aynı menü
(Yenile / Adresi düzenle / Tailscale'i aç / Yeniden eşleştir) gelir.

### Derleme

| Araç | Sürüm |
|---|---|
| JDK | 17 veya üstü |
| Android SDK | platform 34 + build-tools 34 (`ANDROID_HOME`) |
| Gradle | 8.7+ (PATH'te `gradle`, ya da `gradle wrapper` ile `gradlew.bat` üretin) |
| İnternet | İlk derlemede `play-services-code-scanner` Maven'dan (Google) indirilir |

```powershell
.\build_apk.ps1                                   # çıktı: dist\FRIDAY.apk (~1,5 MB, debug imzalı)
.\build_apk.ps1 -Url https://pc.xxxx.ts.net/?t=... # isteğe bağlı: adresi APK'ya göm (eşleştirme ekranı atlanır)
```

Eksik araç varsa betik neyin eksik olduğunu yazıp çıkar. APK'yı telefona aktarıp "bilinmeyen kaynaklardan kurulum"a
izin vererek yükleyin. QR tarayıcı Google Play Hizmetleri ister; olmayan telefonlarda yapıştırma yolu kullanılır.
Yerel ağ (http) adresleri için cleartext açık bırakılmıştır; Tailscale adresleri zaten HTTPS'tir.

## 3. Ses ayarları (voice.py)

| Ortam değişkeni | Varsayılan | Anlamı |
|---|---|---|
| `FRIDAY_BARGE_IN` | `0` | `1`: FRIDAY konuşurken siz konuşursanız susar. Hoparlör yankısı yanlış tetikleyebileceğinden varsayılan kapalı; kulaklıkla güvenli. |
| `FRIDAY_BARGE_FACTOR` / `FRIDAY_BARGE_MIN_RMS` / `FRIDAY_BARGE_HOLD` | `3.0` / `900` / `0.35` | Duyarlılık: taban sesin katı, alt RMS, gereken süre (sn). |
| `FRIDAY_ADDRESS` | `1` | Adı geçince önce sözün ona mı söylendiğine bakar (`address.py`, modelsiz); ondan söz ediliyorsa ya da belirsizse susar. `0`: adını her duyduğunda uyanır. |
| `FRIDAY_SPEAK_SUMMARY` | `1` | Uzun cevapta yalnızca ilk 1-2 cümle (en çok `FRIDAY_SPEAK_MAX`=200 karakter) seslendirilir, "Devamı ekranda." eklenir; tam metin ekranda kalır. `0` ile kapatılır. |
