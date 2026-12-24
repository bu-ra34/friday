# FRIDAY'i başka bir sitenin sunucusuna kurma (siteyi koruyarak)

Ubuntu 24.04 sunucunda zaten bir site çalışıyorsa bu tarifi kullan. FRIDAY siteden artan güçle çalışır; site zorlanırsa
FRIDAY durur, düzelince kendiliğinden açılır.

## Kur

Önce sunucunun **yedeğini al** (sağlayıcının anlık yedeği). Sonra sunucuda:

```bash
git clone -b claude/sunucu-modu https://github.com/bu-ra34/friday
sudo bash friday/sunucu/site-koru.sh kur http://127.0.0.1:8000/healthz https://ornek.com/
```

İlk adres sitenin sunucu içindeki sağlık adresi, ikincisi ana sayfası. Komut bir Tailscale adresi yazar: bilgisayarında aç,
onayla. Yarıda kalırsa aynı komutu tekrarla. Sonra:

```bash
sudo bash friday/sunucu/site-koru.sh giris   # Claude girişi (adresi aç, onayla, anahtarı yapıştır)
sudo bash friday/sunucu/site-koru.sh dene    # FRIDAY'in payını sonuna kadar yükleyip sitenin hızını ölçer
friday-bekci durum
```

Telefonu bağlamak için: `friday-sunucu baglanti` ve `friday-sunucu kod` (ayrıntı: [SUNUCU_KURULUMU.md](SUNUCU_KURULUMU.md) 5. adım).

## Kaldır

```bash
sudo bash friday/sunucu/site-koru.sh kaldir
```

FRIDAY'in hafızası `/root` altına yedeklenir. Onu da silmek için sonuna `--hepsi` ekle.

## Site nasıl korunuyor

| Koruma | Değer | Neden |
|---|---|---|
| İşlemci | yalnız sitenin istemediği an, en çok çekirdeğin %50'si | denemede tam yükte site hızı değişmedi; %50 sağlayıcının işlemci kısıtlamasına takılmamak için |
| Bellek | FRIDAY 800 MB, Tailscale 180 MB, toplam 1000 MB; takas alanı yok | Claude Code ile ölçülen en yüksek kullanım bunun çok altında; 4 GB'lık sunucuda siteye 3 GB kalır |
| Disk | okuma 80, yazma 20 MB/sn; diskte 3 GB kalınca FRIDAY durur | günlük kullanım bunun çok altında |
| Bellek biterse | çekirdek önce FRIDAY'i kapatır (OOM önceliği) | site en son etkilenir |
| Bekçi | 5 saniyede bir siteyi yoklar | son 4 yoklamanın 3'ü yavaşsa, art arda 2 yanıtsız varsa ya da boş bellek 400 MB'ın altındaysa FRIDAY'i durdurur |

- Yavaşlık sınırı kurulumda, FRIDAY yokken ölçülür. Tek yavaş istek FRIDAY'i durdurmaz.
- Düzelince 2 dakika bekleyip açar; tekrarlarsa bekleme ikiye katlanır (en çok 1 saat).
- FRIDAY'i yalnız bekçi başlatır. Bekçi ölürse FRIDAY de durur. Sunucu yeniden başlayınca önce site açılır.
- **Takas alanı eklenmez:** sitenin belleği de diske taşınabilir ve site yavaşlardı.
- **Paketler:** yalnız Tailscale ve Claude Code eklenir. Kurulu bir paketi değiştirecekse kurulum başlamadan durur; docker ve
  nginx yeniden başlatılmaz.
- **Ağ:** Tailscale çekirdek ağına dokunmadan çalışır (userspace): güvenlik duvarı, yönlendirme ve DNS değişmez, nginx'in
  443'üyle çakışmaz.
- FRIDAY sitenin klasörlerini, Docker'ı ve nginx ayarlarını göremez.
- Kurulumun sonunda konteynerlerin, nginx'in, ağın ve DNS'in değişmediği denetlenir.

**Korumadığı şeyler:** sitenin kendi hatası, sitenin kendi trafiğiyle dolması, sağlayıcının arızası ve FRIDAY kapalıyken de
süren yavaşlık. Bekçi yalnız FRIDAY'i kapatabilir. Yavaşlığı fark etmesi 10-20 saniye sürer.

## Bakım

- Kod güncelleme: `cd friday && git pull`, sonra aynı `kur` komutu.
- Paket güncelleme, siteye dokunmadan:
  `sudo apt-get update && sudo NEEDRESTART_SUSPEND=1 apt-get install --only-upgrade tailscale claude-code`
- Kayıtlar: `journalctl -u friday-bekci -n 20`
