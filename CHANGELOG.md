# Değişiklik Günlüğü

## 1.1 (taslak, yayınlanmadı)

### Hız ve performans
Yerel modelde cevabı en çok geciktiren şey, istemin değişen bir noktasından sonrasının (bütün sohbet geçmişi dahil)
her turda baştan okunmasıdır. 1.1 bu "önek"i sabit tutmaya ve hiç kaybetmemeye odaklanır.
- **Sistem istemi artık turdan tura değişmiyor:** mesajın tetiklediği beceriler sistem istemine değil o turun mesajına
  eklenir. Önceden "fatura" gibi bir tetik kelimesi geçen her mesajda ve sonraki mesajda araçlar ve bütün geçmiş baştan
  okunuyordu.
- **Sabit araç öneki (`FRIDAY_ROUTE=static` / `auto`):** her turda bütün araçlar gönderilir, araç bloğu hiç değişmez.
  `auto`: llama.cpp ve 32K+ bağlamda sabit, aksi halde yönlendirmeli. Varsayılan şimdilik yönlendirmeli (`sticky`);
  ölçüme göre değişecek. Modelsiz simülasyonda 20 mesajlık örnek sohbette yönlendirmeli liste 12 turda değişip toplam
  ~55 bin token yeniden okutuyordu; sabit listede ~3 bin.
- **Önek önbelleği diske yazılır (`--slot-save-path`):** kurallar + araçların önbelleği ilk ısınmadan sonra
  `llama/slots/` altına kaydedilir. Sonraki açılışta ve beyin RAM için uyutulup uyandığında baştan okunmaz, dosyadan
  yüklenir. Kurallar, araçlar, model ya da sunucu ayarları değişince dosya kendiliğinden yenilenir. Kapatmak:
  `FRIDAY_PREFIX_SAVE=0`.
- **Uyanınca ısınma:** önceden beyin uyandıktan sonraki ilk mesaj kuralları ve araçları baştan okuyordu; artık önce
  diskteki önek yüklenir.
- **Spekülatif çözümleme (isteğe bağlı, ölçmeden açmayın):** cevap aynı kalır, yalnız üretim hızı değişir.
  `FRIDAY_SPEC=ngram` ek model gerektirmez (sohbette geçen kalıpları önerir), `FRIDAY_SPEC=mtp` modelin kendi çoklu
  token başlıklarını kullanır (GGUF'ta varsa), `FRIDAY_DRAFT=kucuk-model.gguf` aynı sözlükten küçük bir taslak modeldir.
  Uzmanlar CPU'dayken (MoE) tahmin tutmazsa yavaşlatabilir; `perf.py` tablosuyla karşılaştırın.
- **Hissedilen hız:**
  - *Anında cevaplar:* "dolar kaç", "euro ne kadar", "hava nasıl", "İzmir'de hava nasıl", "akşam ezanı kaçta",
    "iftar ne zaman", "namaz vakti" modele gitmeden, önbellekten cevaplanır (döviz frankfurter/TCMB, hava open-meteo,
    namaz vakti aladhan.com Diyanet yöntemi). Açılışta arka planda ısıtılır. Emin olunmayan her cümle (geçmiş, tahmin,
    hesap, uzun soru) her zamanki gibi modele gider. Kapatmak: `FRIDAY_QUICK=0`.
  - *Cümleler arası boşluk yok:* sesli modda sıradaki cümle, önceki cümle çalarken sese çevrilir
    (`FRIDAY_PRESYNTH=0` kapatır).
  - *Paralel okuma araçları:* model aynı anda birden çok arama/okuma isterse (iki web araması, mail + takvim) hepsi
    birlikte çalışır, tur en yavaşı kadar sürer. Yalnız sahibin turunda ve yalnız ekranı/fareyi/tarayıcıyı/modeli
    kullanmayan okuma araçlarında; onay ve arka plan bilgisi işçilere taşınır. Kapatmak: `FRIDAY_PARALLEL=0`.
  - *İş parçacığı sayısı* fiziksel çekirdek sayısını geçmez (hiper iş parçacıkları üretimi yavaşlatır).
- **Tur profili ve hız rozeti:** her cevabın aşama aşama süresi (ses tanıma, istem hazırlama, ilk token, üretim,
  araçlar, ilk ses), istem önbelleğinden okunan pay, üretim hızı ve bellek `logs/perf.jsonl`'a yazılır. Arayüzde her
  cevabın altında küçük bir rozet: toplam süre, ilk söz, token/sn, önbellek yüzdesi, araç süresi; modelsiz cevaplarda
  "anında". `python perf.py` son turlardan darboğaz tablosu ve öneri çıkarır (`--son 20`). `FRIDAY_PERF=0` kapatır.
- **Daha hızlı açılış:** `scipy` (ekrana tıklama) ve `pywinauto` (pencere okuma) ilk kullanımda yükleniyor. Linux'ta
  ölçüm: `import friday` ~270 ms -> ~130 ms, bellek ~73 MB -> ~50 MB (Windows'ta pywinauto ile fark daha büyük olabilir).
- **Ölçüm:** `python measure_prompt.py --live --speed` README'ye yapıştırılabilir bir hız tablosu basar: önekin soğuk
  okunması, diske yazma/yükleme, ilk token, üretim hızı ve yönlendirmeli/sabit araç listesinin 11 turluk maliyeti.
  `--offline` örnek sohbette listenin kaç turda değiştiğini modelsiz yazar.

### Hata düzeltmeleri
- **Yeni llama.cpp sürümlerinde beyin açılmıyordu (taslak model):** llama.cpp Nisan 2026'da `--draft-max/--draft-min`
  bayraklarını kaldırdı (#22397). FRIDAY artık sunucunun `--help` çıktısına bakıp bayrakları sürüme uyarlıyor
  (`--spec-draft-n-max`), tanınmayan isteğe bağlı ayarları atıyor ve sunucu yine de bir ayarı reddederse onlarsız bir
  kez daha deniyor. Hangi ayarın atıldığı konsola yazılır.
- **Beyin açılamayınca tur sessizce ölüyordu:** `start_brain` hata durumunda `sys.exit` çağırıyordu; beyin bir arayüz
  ya da telefon turunda uyandırılırken açılamazsa iş parçacığı sessizce bitiyor, ekran "Beyin uyandırılıyor"da
  kalıyordu. Artık `server.log`'un son satırıyla bir hata mesajı gösteriliyor ve tur "beyne ulaşamadım" diye bitiyor.
- **Zaman aşımı olmayan dış komutlar:** Spotify şarkı adı (arayüz çipi ve medya tuşları), Windows bildirimi ve
  `taskkill` PowerShell/komut çağrıları takılırsa FRIDAY'i sonsuza dek bekletebiliyordu; artık 10-20 sn sınırı var.
- **Aynı anda iki onay sorusu:** onay penceresi tek; eşzamanlı sorular artık sırayla soruluyor.
- **Türkçe küçük harf:** "İ".lower() Python'da "i̇" (noktalı) verir; namaz vakti cümlelerinde bu yüzden bozuk harf
  çıkıyordu (testte yakalandı, yayına girmeden düzeltildi).
- **Telefon testleri sıraya bağlıydı:** `mobile/tests/test_bridge.py` telefon araç kayıtlarını geri alırken `phone`
  modülünü önbellekte bırakıyordu; sonra çalışan `test_core` telefon araçlarını bulamıyordu. Artık hepsi tek süreçte de
  geçiyor.

### Güvenlik
- `AUTO_RUN` varsayılan olarak kapalı: terminal komutu ve Python kodu her seferinde onay ister.
  Eski davranış: `FRIDAY_AUTO_RUN=1`.

### Kendini bilme
- `my_capabilities` aracı: her turda araçların yalnızca bir kısmı gönderilse de FRIDAY bütün yeteneklerini bilir.
- `docs/KULLANIM_REHBERI.md`: örnek cümleler, izin seviyeleri ve onay kapılarıyla kullanım rehberi; `my_capabilities`
  ilgili bölümü modele verir.

### Arayüz
- Canlı Akış paneli uzun işlerde HUD'un stilini paylaştığı için eziliyordu; düzeltildi.

### Geliştirme
- `python eval/run_tests.py`: bütün testler tek komutla, Windows paketleri olmadan da koşar.
- GitHub Actions'ta test iş akışı ve README'de test rozeti.
