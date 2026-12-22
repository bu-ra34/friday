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
- **Spekülatif çözümleme (isteğe bağlı):** `FRIDAY_DRAFT=kucuk-model.gguf` (aynı sözlükten küçük bir taslak model)
  llama-server'a `-md` olarak verilir; cevap aynı kalır, üretim hızlanabilir. Görme modeli yüklüyken eklenmez.
- **Daha hızlı açılış:** `scipy` (ekrana tıklama) ve `pywinauto` (pencere okuma) ilk kullanımda yükleniyor. Linux'ta
  ölçüm: `import friday` ~270 ms -> ~130 ms, bellek ~73 MB -> ~50 MB (Windows'ta pywinauto ile fark daha büyük olabilir).
- **Ölçüm:** `python measure_prompt.py --live --speed` README'ye yapıştırılabilir bir hız tablosu basar: önekin soğuk
  okunması, diske yazma/yükleme, ilk token, üretim hızı ve yönlendirmeli/sabit araç listesinin 11 turluk maliyeti.
  `--offline` örnek sohbette listenin kaç turda değiştiğini modelsiz yazar.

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
