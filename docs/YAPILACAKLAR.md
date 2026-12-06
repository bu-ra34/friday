# FRIDAY — Yapılacaklar (27.10.2026)

Her adımdan sonra birim testler (`python -m unittest discover -s eval -p "test_*.py"`) + gerekirse eval.

## A. Düzeltmeler (35B eval'inde bulunanlar) — hepsi ✅
1. ✅ `set_volume` aracı (pycaw) + `spotify_play(shuffle=...)`
2. ✅ "sıradaki", "geç", "atla", "önceki" kısayolları; "bilgisayarı yeniden başlat" artık müziği durdurmuyor
3. ✅ Sesli modda en fazla 3 cümle, sonra "Devamını ekrana yazdım."
4. ✅ Araç çağırmadan "açtım/çalıyor" iddiası tutulur, model aracı çağırmaya zorlanır
5. ✅ "ister misin?" kalıp soruları temizleniyor
6. ✅ Boş cevapta 2 deneme + son aracın sonucuyla dürüst geri dönüş
7. ✅ Eval r05 kontrolü; `remember` söylenmeyen ayrıntı eklemesin (talimat)

## B. Yenilikler
1. ✅ Saat mesaj sonunda (istem önbelleği bozulmuyor, saat hep güncel)
2. ✅ Konuşurken Enter → susar ve dinler
3. ✅ "Friday" ile uyanma (`--uyan`, tiny Whisper)
5. ✅ Hatırlatıcılar (reminders.py, Windows bildirimi + ses, tekrarlı)
6. ✅ Konuşma hafızası (history.py: FTS5 arama + kapanışta oturum özeti)
7. ✅ Rutinler (save/run_routine)
8. ✅ Kendini geliştirme (improve.py: 👎 → docs/gelisim/ raporu, haftalık otomatik; uygulamaz)
9. ✅ Ekranı görme (look_at_screen/look_at_image; mmproj işlemcide, ~20 sn/görüntü, VRAM değişmedi)
10. ✅ Pano araçları
11. ✅ move_to_trash; terminalden her silme onay ister
13. ✅ tray.py + Başlangıç kısayolu (arka planda, simge menüsü)
15. ✅ Proje asistanı (find_files, search_code)
16. ✅ Belgelerle soru-cevap (PDF/Word/metin dizini)
17. ⏳ Sadece sahibin sesi: kod hazır, kullanıcının ses kaydı gerekli (`python voice.py --kaydet`)
20. ✅ JS'li sayfalar için görünmez Edge (bot doğrulaması aşılmaz) + gzip hatası düzeltildi
21. ✅ Ruh haline göre müzik (spotify_taste + spotify_mix)
24. ✅ Yerel takvim (add_event/list_events, otomatik hatırlatma) — Google Takvim: Google bağlantısı kurulunca
25. ✅ Gmail + Google Takvim (gmail.py: read_mail, open_mail, google_events, google_add_event)
27. ✅ Arka plan işleri (run_background, background_research; sunucu -np 2 -kvu)
29. ✅ Günlük memory.db yedeği (backups/, 14 gün)

Çıkarıldı: 4, 12, 14, 18, 19, 22, 23, 26, 28, 30, 31, 32.

## Hız (2026-10-31, onaylandı — yapılacak)
- H0 ✅ Beyin ayarı: ub512 + ncmoe 26 + mmproj Q8 + açılışta prime_cache (ilk mesaj 2 sn, sonraki ~8 sn)
- H1 ❌ İptal: araç listesi değişirse istem önbelleği bozulur, her mesaj ~35 sn olur.
- H1b ✅ Yuva sabitleme (sohbet 0, görme/arka plan 1) + --no-cache-idle-slots: tıklama/ekrana bakmadan sonraki cevap 17-35 sn → ~5 sn
- H2 ✅ Basit komutlarda düşünme kapalı, karmaşık işlerde açık (THINK_WORDS'ü gözden geçir).
- H4 ✅ Hızlı yollar (saat, tarih, ses %, parlaklık, Başlat menüsündeki her uygulamayı açma): ses, parlaklık, program açma, saat vb. beyne sormadan anında (media_shortcut gibi).
- H5 ◐ Fare tıklaması 30-43 → 16 sn (beyin ayarıyla). Zoom kapatmak 4/7, küçük görüntü 5/7 isabet: denendi, olmadı. model eminse zoom + doğrulama turlarını atla (~30 sn -> ~15 sn hedef).
- H6 ✅ (zaten vardı: ReplyStream) Sesli modda cümle cümle konuşma (ilk cümle hazır olunca TTS başlasın).

## Yüz tanıma (2026-11-02)
- ✅ face.py (YuNet + SFace, OpenCV 5, kamera 0 DirectShow; sadece yüz özellikleri face_owner.npy'de, görüntü saklanmaz)
- ✅ Gelince karşılama / sabah 05-12 ilk gelişte takvim + mail özeti (yan yuvada, araçsız)
- ✅ Kalkınca (120 sn yüz yok) bu bilgisayarda çalan Spotify'ı duraklatır; sadece sahip dönünce devam
- ✅ Sesli komut sadece sahip son 20 sn'de görüldüyse (kamera yoksa açık); yazı her zaman kabul; --yuzsuz kapatır
- ⏳ Kullanıcı kaydı: python face.py --kaydet; eşikler (0.363 benzerlik, 0.8 algılama) gerçek yüzle doğrulanmadı

## Kişiler ve izin seviyeleri (2026-11-02)
- ✅ "Friday, bu annem, onu 1. profile kaydet" → introduce_person: yüz (watcher karelerinden) + 5 cümle ses + hitap sorusu; "X'i unut" → forget_person
- ✅ Seviye 1: sohbet + müzik; 2: + web_search/read_url; 3: sahibe özel (introduce/forget/remember/save_routine/background_research) hariç her şey — check_call kodla uygular
- ✅ 3. seviye kötüye kullanım (riskli komut, FRIDAY dosyaları, FRIDAY'i kapatma, aygıt kapatma, flag_misuse) → 60 dk engel (bans tablosu) + sahibe bildirim
- ✅ Sahip 30 dk yoksa 3. seviye dinlenmez; kamerada başka yüz varsa Windows bir kez kilitlenir. Klavye: sahip 60 sn'dir yok + kadrajda biri varsa reddedilir
- ✅ Misafir konuşmaları ayrı geçmiş, yan yuva (1); kişinin hitabı kullanılır

## Arayüz (2026-11-03) ✅
- ✅ ui/index.html: ortada hareketli küre (bekliyor / dinliyor / düşünüyor / konuşuyor), sohbet, araç çipleri, kamera/kişi çipleri, bildirimler. Demo: `ui/index.html?demo=1`.
- ✅ ui.py: yerel sunucu (127.0.0.1:8770+), jetonlu; konsol ve arayüz aynı konuşmayı paylaşır (TURN_LOCK). `--arayuzsuz` kapatır.
- ✅ Tepsi simgesine sol tık (ya da "Arayüzü aç") pencereyi açar.
- ✅ Durdur: düşünürken/araç sırasında da cevabı keser (yarım tur geçmişten silinir), dinlemeyi ve sesi durdurur.
- ✅ look_at_camera: "nasıl görünüyorum" → yüz tanımanın açık tuttuğu kameranın son karesine bakar.
- ✅ take_photo: kameradan fotoğraf çekip OneDrive/Resimler/FRIDAY'e kaydeder ve açar.
- Kalan: gerçek mikrofon ve Edge penceresiyle canlı deneme. Telefon genişliğinde bildirim küçük kürenin üstüne biniyor (masaüstünde sorun yok).

## Güven, ölçüm çarkı, koddaki kurallar, bölme (2026-11-10)
- ✅ Bayat `.pyc`: kum havuzu testi ve `run_tests` bayt kodu yazmaz (bozuk diff "geçti" görünebiliyordu).
- ✅ `friday.py` bölündü: `persons.py`, `turn.py`, `uibridge.py` (2662 → ~1800 satır). Ortak durum `friday.py`'de;
  yeni modüller onu `F` (= friday modülü) üzerinden okur. Araç listesi ve istemler bölme öncesiyle bire bir aynı.
- ✅ Güvenilmez içerik: web/mail/takvim/belge/pano çıktısı işaretlenir; o tur + sonraki tur komutlar onay ister.
- ✅ Araç çağrısı şema denetimi, sonuç sınıfı (`guard.outcome`), sonuca bağlı "yaptım" kontrolü, çıkış kodu.
- ✅ Hasat: hata defteri + 👎 → `eval/cases_auto.json`; `eval\run.py --auto`; günde bir boşta-çalışma işi.
- ⏳ Eval canlı koşusu: bu değişikliklerden sonra `eval\run.py --repeat 3 --seed 1` baseline ile karşılaştırılmadı
  (beyin gerekir). İddia kuralı sıkılaştı: araç çağrılıp hepsi başarısız olduysa model bir kez daha dürtülür.
- ✅ Arayüzde onay kartı: arayüzden/telefondan gelen turda onay gerektiren komut pencerede sorulur (Onayla / Reddet,
  60 sn; cevap klavye kuralından geçer). Gerçek Edge penceresinde denenmedi.
- ✅ Hafıza eşitlemesi: benzer ama farklı bilgiler (0.9 benzerlik eşiği) artık birleştirilmiyor; sadece yazım farkı
  aynı bilgi sayılır. Telefonun kendi `remember` kuralı (`core._same`, 0.9) aynı kaldı.
- ✅ `requirements.txt` (sürümler sabitlenmedi; `pip freeze` ile sabitlenmeli).
- ⏳ Hedef 150+ vaka: hasat gerçek kayıt biriktikçe büyür; taslak vakalara kontrol yazmak elle.
- Kalan (incelemeden): köprü trafiği şifresiz; CI yok (Windows koşucusu + depoda olmayan yüz modelleri için karar
  gerekir); 3. seviye misafirin dosya okuması engellenmiyor.

## Dinleyip düşünme (overhear)
- ✅ Sesli modda sahibin tesadüfen duyulan sözleri (sahip tek başına, yüzü görünür, FRIDAY konuşmuyor) saklanır; boştayken
  beyin kalıcı bilgi çıkarır. Bilgiler hafızaya kendiliğinden girmez: İç ses'te "Duyduğum bilgiler (onay bekliyor)"
  altında Kaydet / Sil (kaynak `@overhear`; `@` ile başlayan kaynak "kullanıcının sözü" diye gösterilmez).
- ✅ Aç/kapat tercihi kalıcı (`settings` tablosu); `FRIDAY_OVERHEAR=0` her zaman kapatır.
- ✅ Sahip payı yüzünden reddedilen ses artık nedeniyle birlikte yazılır (`FRIDAY_OWNER_MARGIN`).
- Ortam: `FRIDAY_OVERHEAR`, `FRIDAY_OVERHEAR_SPEAK_GAP`, `FRIDAY_OWNER_MARGIN`, `FRIDAY_LEARN_MIN`.
- Kalan: gerçek mikrofon, kamera ve arayüz penceresiyle canlı deneme yapılmadı.
