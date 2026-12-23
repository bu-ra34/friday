# Değişiklik Günlüğü

## Yayınlanmamış

### Tek tuş güncelleme (bilgisayar)
- Yeni sürüm bildiriminde bilgisayarda da **Güncelle** düğmesi var (`selfupdate.py`): önce ne değişeceğini gösterir,
  onaylayınca GitHub'daki sürümü indirir ve kurar; sonra FRIDAY yeniden açılır.
- İndirilen paketin her dosyası GitHub'ın o sürüm için verdiği dosya özetiyle karşılaştırılır; tek uyumsuzlukta
  hiçbir şeye dokunulmaz.
- Kendi değiştirdiğin dosyalar korunur (yeni hâlleri yedek klasörüne konur); ayarlar, bellek, `.env`, modeller ve
  depoda olmayan dosyalara dokunulmaz. Yalnız satır sonu farkı değişiklik sayılmaz.
- Değişen her dosya önce `backups/guncelleme-<zaman>/` altına yedeklenir; yarıda kalırsa eski sürüm geri konur,
  **Geri al** düğmesi son güncellemeyi internetsiz geri alır. Komut satırı: `python selfupdate.py` (önizleme),
  `--uygula`, `--geri-al`.
- Yalnız bilgisayardaki pencereden başlar: telefon/uzak istekler ve FRIDAY'in kendisi (model) güncelleme başlatamaz.
- Açık ya da salt okunur dosya varsa güncelleme başlamadan söylenir. Yarıda bir dosya kilitlenirse kalanlar geri
  konur ve mesaj gerçekte ne olduğunu söyler; geri alma kilitli dosyada durmaz, kalan dosyalar Geri al'a tekrar
  basınca denenir.
- Kurulduktan sonra FRIDAY yeniden açılana kadar bildirim "kuruldu, yeniden aç" ve Geri al gösterir (sayfa yenilense
  de); ikinci kez güncellemek boş bir yedek oluşturmaz.
- Windows'ta denendi (geçici klasörde 1.0 -> 1.1); bulunan üç hata düzeltildi, düzeltmelerin Windows'ta yeniden
  denenmesi bekliyor.

## 1.1 (23 Aralık 2026)

### Windows'ta henüz denenmeyenler
Bu sürüm Linux'ta 1022 + 88 testle ve GitHub'daki testlerle doğrulandı; yayından önce bağımsız bir kod incelemesinden
geçti ve bulunan hatalar düzeltildi (aşağıda "İnceleme düzeltmeleri"). Aşağıdakiler gerçek Windows donanımında
denenmedi. Sorun çıkarsa kapatma ayarı yanında:
- Söz kesme gerçek mikrofon ve hoparlörle. Bu yüzden 1.1'de varsayılan **kapalı**; kulaklıkla ya da denemek için
  `FRIDAY_BARGE_IN=1`.
- Bas-konuş dikte tuşunun Windows'ta algılanması (`FRIDAY_DIKTE=0`).
- Google Takvim toplantı uyarısı (`FRIDAY_HABER=0`).
- llama-server'ın önbellek kaydetme/yükleme ve yeni bayrakları: desteklenmezse otomatik atılır, beyin eskisi gibi açılır.
- Anında cevap kaynakları (döviz, hava, namaz vakti): ulaşılamazsa soru modele gider (`FRIDAY_QUICK=0`).
- Varsayılan araç yönlendirmesi eskisi gibi (`sticky`). `python measure_prompt.py --live --speed` sabit listenin
  (`FRIDAY_ROUTE=auto`) daha hızlı olduğunu gösterirse sonraki sürümde varsayılan olacak.

### İnceleme düzeltmeleri
Yayından önce bağımsız inceleme (her biri için hatayı yakalayan test eklendi, `eval/test_review_fixes.py`):
- **Klasör düzenleme:** "indirilenler_yedek" gibi adlar yanlışlıkla İndirilenler'i seçmiyor; onayda tam yol görünür.
  Geri alma kaydı taşımadan önce yazılır (yarıda kesilse de geri alınır), kayıt yazılamazsa hiç başlamaz, açık dosya
  kopyalanmaz (kopya kalmaz), geri dönemeyen dosyalar kayıtta kalır ve sonra yeniden denenir. Geri alma da onay ister.
  Proje/program klasörleri (.git, package.json ...) düzenlenmez; OneDrive'a taşınmış Belgeler/Masaüstü bulunur.
- **Onaylar:** arka plan işleri AUTO_RUN kapalıyken artık kendiliğinden onaylanmıyor; dosya taşıma AUTO_RUN açıkken
  de her zaman sorulur.
- **Söz kesme:** yankı katsayısı ses gerçekten çalmaya başlayınca öğrenilir; kullanıcı konuşmadıysa ön ses mesaj
  sayılmaz; ön sesin başındaki FRIDAY'in kendi cümlesi ayıklanır; sesli onayda ön ses kullanılmaz.
- **Anında cevaplar:** "ankara hava nasıl" artık İstanbul'u söylemiyor (81 il, küçük harf, kesme işaretsiz);
  "excel'e dolar kuru yaz", "alarm kur" gibi komutlar modele gider; birkaç saatlik bayat değer "şu an" diye söylenmez.
- **Modlar:** "oyun modu nedir", "odak modu istemiyorum" gibi cümleler mod açmıyor.
- **Durdur:** paralel aramalarda henüz başlamamış olanlar artık çalışmıyor.
- **Diğer:** görme modeli yüklüyken önek kaydı denenmez (llama-server reddediyor), yüklemeden sonra da ısıtma yapılır;
  `kisilik.md` UTF-16 ya da ANSI kaydedilse de, `modes.json` Not Defteri'nin BOM'uyla da okunur; `FRIDAY_HABER_DK=10dk` açılışı çökertmez; takvim
  hatasında 10 dk beklenir; RAM uyarısı FRIDAY'in kendi beyni için verilmez; dikte yapıştırılamazsa bildirilir;
  tur profili ayarı `FRIDAY_PROFIL` oldu (`FRIDAY_PERF` 1.0'dan beri performans modunu seçiyor).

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
  "anında". `python perf.py` son turlardan darboğaz tablosu ve öneri çıkarır (`--son 20`). `FRIDAY_PROFIL=0` kapatır.
- **Daha hızlı açılış:** `scipy` (ekrana tıklama) ve `pywinauto` (pencere okuma) ilk kullanımda yükleniyor. Linux'ta
  ölçüm: `import friday` ~270 ms -> ~130 ms, bellek ~73 MB -> ~50 MB (Windows'ta pywinauto ile fark daha büyük olabilir).
- **Ölçüm:** `python measure_prompt.py --live --speed` README'ye yapıştırılabilir bir hız tablosu basar: önekin soğuk
  okunması, diske yazma/yükleme, ilk token, üretim hızı ve yönlendirmeli/sabit araç listesinin 11 turluk maliyeti.
  `--offline` örnek sohbette listenin kaç turda değiştiğini modelsiz yazar.

### Yeni özellikler (açık kaynak Jarvis/Ultron asistanlarından fikirler, kod alınmadı)
- **Söz kesilebilen sohbet:** FRIDAY konuşurken araya girince susar ve "Friday" ya da Enter beklemeden hemen dinler;
  araya girerken söylenen ilk kelimeler kaybolmaz (son 1,5 sn'lik ses kaydın başına eklenir). Hoparlörden gelen kendi
  sesi, o an çalınan sesle karşılaştırılarak ayıklanır; boş yere iki kez susarsa o oturumda söz kesme kendini kapatır.
  Gerçek hoparlörle denenene kadar varsayılan kapalı; `FRIDAY_BARGE_IN=1` açar.
- **Kendiliğinden haber verme:** sorulmadan, kısa ve seyrek: Google Takvim'de 10 dakika içinde başlayacak toplantı,
  %92'yi geçen bellek (en çok kullanan uygulamayla), 5 GB'ın altına inen disk, %15'in altındaki pil. Her olay bir kez,
  sistem uyarıları saatte en çok bir kez, aralarında en az 5 dakika. Sessiz saatlerde (23:00-08:00) yalnız ekrana not
  düşer; odak/toplantı modunda yalnız takvim. `FRIDAY_HABER=0` kapatır, `FRIDAY_HABER_DK`, `FRIDAY_SESSIZ` ayarlar.
- **Kişilik:** sakin, sıcak, hızlı ve ölçülü esprili; sorunlarda soğukkanlı, belirsizlikte dürüst. Metin özgün, sistem
  isteminde sabit (önbelleği bozmaz). `kisilik.md` ile değiştirilir, `FRIDAY_ESPRI=0|1|2` espri dozunu, `FRIDAY_KISILIK=0`
  tamamını kapatır.
- **Çalışma modları:** "kodlama modu", "odak modu 25 dakika", "oyun modu", "toplantı modu", "mola modu": uygulamaları
  açar, sesi ayarlar, Spotify'ı başlatır/durdurur, süre bitince hatırlatır; "modu kapat" sesi geri getirir. `modes.json`
  ile yeni modlar.
- **Klasör düzenleme:** "İndirilenler'i düzenle": dosyaları türüne göre alt klasörlere toplar. Önce önizleme, sonra
  onay; hiçbir şey silinmez, inmekte olan ve yeni dosyalara dokunulmaz, ev klasörü dışına çıkılmaz, geri alınabilir.
- **Bas-konuş dikte:** Ctrl+Alt+Boşluk basılıyken konuş, bırakınca yazı açık uygulamaya yapışır (yerel Whisper, ek
  paket yok). `FRIDAY_DIKTE=0` kapatır, `FRIDAY_DIKTE_TUS` tuşu değiştirir.
- **Anında sistem durumu:** "bilgisayar nasıl", "RAM ne durumda", "disk dolu mu" modelsiz.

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
