# Değişiklik Günlüğü

## 1.1 (taslak, yayınlanmadı)

### Hız ve performans
- `measure_prompt.py --live --route`: araç listesinin turdan tura değişmesinin istem önbelleğine maliyetini ölçer
  (yönlendirmeli araç listesi ile her turda sabit liste, `FRIDAY_ROUTE=0`, karşılaştırılır). `--offline` aynı örnek
  sohbette listenin kaç turda değiştiğini modelsiz yazar.
- _(ölçüm sonucuna göre doldurulacak)_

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
