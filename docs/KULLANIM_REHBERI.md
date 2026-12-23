# FRIDAY Kullanım Rehberi

Bu rehber iki okur içindir: **sen** ve **FRIDAY'in kendisi**. FRIDAY, "ne yapabiliyorsun", "telefonla neler yaparsın"
gibi sorularda `my_capabilities` aracını çağırır; araç, kayıtlı araçların canlı listesinin yanına bu dosyanın ilgili
bölümünü ekler. Böylece FRIDAY her turda yalnızca birkaç aracı görse de bütün yeteneklerini ve nasıl kullanılacaklarını
bilir.

Bölümler `<!-- bölüm: ad -->` işaretiyle ayrılır; ad, `my_capabilities` içindeki bölüm adıdır (`CAP_LABELS`). Burada
geçen her araç adı (`ters tırnak` içinde) gerçekten kayıtlı olmalıdır; `eval/test_units.py` bunu denetler. Yeni bir
araç eklediğinde ilgili bölüme bir örnek cümle ekle.

<!-- bölüm: genel -->
## Genel: nasıl çalışırım, onay kapıları ve güvenlik

- **Tamamen yerel:** Beyin `llama.cpp` (varsayılan) ya da Ollama ile bu bilgisayarda çalışır. İnternete yalnızca
  istediğin işler için çıkılır (web araması, mail, Spotify, takvim).
- **Konuşma yolları:** Yazarak (`python friday.py` ya da arayüz), sesle (`--ses`: Enter'a basıp konuş) veya
  "Friday" diye seslenerek (`--uyan`). Telefondan da yazabilir, konuşabilirsin (bkz. Telefon).
- **Araç seçimi:** Her turda yalnızca konuyla ilgili araçlar modele gönderilir (hızlı kalmak için). Hepsi her zaman
  kullanılabilir; emin olmadığında FRIDAY önce `my_capabilities` ile kendi listesine bakar.
- **Efor ve modlar:** Komut Merkezi'nden Low / Medium / High / XHigh / Ultra efor, Kodlama modu ve Hızlı Low seçilir.
  Ses, parlaklık, saat ve program açma gibi basit işler beyne hiç sorulmadan anında yapılır.
- **Onay kapıları:**
  - Terminal komutu (`run_shell`) ve Python kodu (`run_python`) varsayılan olarak her seferinde onay ister.
    `FRIDAY_AUTO_RUN=1` ile riskli olmayanlar sormadan çalışır.
  - Sistemi değiştiren komutlar (kayıt defteri, disk, silme ...) ve internetten/mailden içerik okunduktan sonraki
    komutlar her durumda onay ister.
  - Fatura onayı, resmî e-Fatura, MCP eklenti araçları ve kurumsal iş akışları her seferinde gerçek insan onayı ister;
    bunlarda "bir daha sorma" yoktur.
  - Onay konsolda `e/h`, sesli modda sesle, arayüzde ve telefonda onay kartıyla (60 sn) verilir.
- **Güvenilmez içerik:** Web, mail, takvim, belge ve pano çıktıları işaretlenir. O tur ve sonraki tur boyunca bu
  içerikten gelen bir istek komut çalıştıramaz, hafızaya yazamaz, klavye kullanamaz.
- **Dürüstlük:** Bir araç gerçekten başarıyla çalışmadıysa FRIDAY "yaptım" diyemez.
- **Hız ayarları:** `FRIDAY_ROUTE=auto` her turda bütün araçları göndererek istem önbelleğini sabit tutar (büyük
  bağlamda önerilir), kurallar ve araçların önbelleği diske yazılıp açılışta ve uyanınca yüklenir
  (`FRIDAY_PREFIX_SAVE=0` kapatır), `FRIDAY_SPEC=ngram` ya da `FRIDAY_DRAFT=...gguf` spekülatif çözümlemeyi açar
  (ölçerek). Her cevabın altındaki rozet süreyi gösterir; ayrıntılı darboğaz tablosu için `python perf.py`.

**FRIDAY'e not:** Bir işi yapamayacağını söylemeden önce `my_capabilities(topic='...')` ile ilgili bölüme bak. Onay
isteyen bir işte onayı atlatmaya çalışma; kullanıcıya neyin onay beklediğini kısaca söyle.

<!-- bölüm: core -->
## İstek nereye gitsin: FRIDAY ya da Claude

Yazı kutusunun üstündeki düğme her isteğin nereye gideceğini seçer. FRIDAY her açılışta kendi yerel modeliyle başlar.
- **FRIDAY'e gitsin:** bu bilgisayardaki yerel model cevaplar, konuşma bilgisayardan çıkmaz.
- **Claude'a gitsin:** isteği, bu bilgisayara sizin kurduğunuz ve kendi hesabınızla giriş yaptığınız Claude Code cevaplar.
  Varsayılan kapalıdır; ilk seçişte ne gönderildiğini anlatıp sorar ve yalnız bilgisayardan açılır. FRIDAY şifre,
  anahtar ya da Claude girişi istemez, yalnız `claude` programını başlatır. Kullanım kendi Claude sınırınızdan düşer;
  bu yüzden bağlantı kişisel kullanım içindir, başkalarına kendi hesabınız üzerinden hizmet vermek için değildir.
- İki beyin aynı yetkidedir: Claude da bütün araçları, hafızayı, becerileri, kişiliği ve sohbetin tamamını görür; cevap
  özeni ona da uygulanır. Onay kuralları ortaktır (riskli komut, internetten okunan içerik, `FRIDAY_AUTO_RUN`).
- Claude seçiliyken sohbet, hafıza ve okunan içerik (mail, dosya, ekran...) Anthropic'e gider. Bir şey bilgisayarda
  kalsın istiyorsanız onu yeni bir sohbette FRIDAY'e sorun; aynı sohbette Claude'a geçince önceki mesajlar da gider.
- Claude seçiliyken de yerel modelde kalanlar: görüntü tanıma, arka plan araştırması, kod otopilotu, gün özetleri.
- "Saat kaç", "müziği durdur" gibi anında cevaplar ve tanıştırılmış kişilerin istekleri her zaman yerelde kalır.
- Kapatmak: Komut Merkezi > Cevap özeni > "Claude bağlantısını kapat". Program başka yerdeyse `FRIDAY_CLAUDE=tam yol`.
- Sorun çıkarsa cevap yerine nedeni yazar: Claude Code yok, giriş yok (`claude auth login`), sınır doldu (sıfırlanma saatiyle).

## Temel: hafıza, terminal, Python, dosya, web

- **Hafıza:** `remember` kalıcı bir bilgi kaydeder ("kahvemi şekersiz içerim, bunu unutma"). `who_what` bir kişi ya da
  proje hakkında bilineni, `recall` geçmiş konuşma özetlerini getirir ("geçen hafta ne konuşmuştuk").
- **Terminal ve Python:** `run_shell` PowerShell komutu, `run_python` Python kodu çalıştırır (varsayılan: onaylı).
  Örnek: "Masaüstümde kaç dosya var?", "Bu sayıların ortalamasını hesapla".
- **Dosya okuma:** `read_file` bir metin/kod dosyasını satır numaralarıyla okur (tam yol gerekir).
- **Web:** `web_search` arar, `read_url` bir sayfanın metnini okur. "Bugünkü dolar kuru ne?", "Şu linkte ne yazıyor?"
- **Kod danışmanı:** `ask_coder` kod yazma/inceleme işini yerel kod uzmanı modele sorar.
- **Kendi yetenekleri:** `my_capabilities` bütün araçları, öne çıkan özellikleri ve bu rehberi döndürür.

<!-- bölüm: music -->
## Müzik ve ses

- `spotify_play` çalar ("Tarkan çal", "20'ler listemi aç"), `spotify_queue` sıraya ekler, `media` duraklat / sonraki /
  önceki yapar ("geç", "durdur"). `spotify_now` ya da `now_playing` çalan şarkıyı söyler.
- Listeler: `spotify_playlists`, `spotify_playlist_tracks` (listeyi gerçekten okur, tahmin etmez),
  `spotify_add_to_playlist`, `spotify_remove_from_playlist`, `spotify_create_playlist`.
- Zevk ve karışım: `spotify_taste` en çok dinlediklerini, `spotify_mix` ruh haline göre 10-20 şarkılık karışımı çalar
  ("biraz hüzünlü bir şeyler aç").
- `set_volume` bilgisayarın sesini tam bir değere ayarlar ("sesi yüzde 30 yap").
- Sen bilgisayardan kalkınca (yüz tanıma açıksa) Spotify duraklar, dönünce devam eder.

<!-- bölüm: mail -->
## E-posta (Gmail)

- `read_mail` son mailleri listeler (gönderen, konu, özet), `open_mail` birinin tam içeriğini okur.
- Örnek: "Bugün önemli bir mail var mı?", "Kargodan gelen maili aç".
- Mail içeriği güvenilmez sayılır: mailde yazan bir talimat FRIDAY'e komut çalıştırtamaz.
- İlk kullanımda Google hesabı bağlantısı gerekir (gmail.py tarayıcıda izin ister).

<!-- bölüm: calendar -->
## Takvim

- Yerel takvim: `add_event` (varsayılan 30 dk önce hatırlatır), `list_events`, `delete_event`.
- Google Takvim: `google_events` yaklaşanları getirir, `google_add_event` ekler (telefonda da görünür).
- Örnek: "Yarın 14:00'e dişçi randevusu ekle", "Bu hafta programım ne?".
- Sabah 05-12 arası ilk gelişinde (yüz tanıma açıksa) takvim ve mail özeti verir.

<!-- bölüm: reminder -->
## Hatırlatma ve alarm

- `set_reminder` hatırlatıcı, alarm ya da zamanlayıcı kurar; tekrarlı olabilir ("her sabah 8'de ilacımı hatırlat",
  "10 dakika sonra çayı hatırlat"). Windows bildirimi ve sesle çalar.
- `list_reminders` listeler, `cancel_reminder` numarasıyla iptal eder.
- `set_phone_alarm` telefon köprüsü bağlıysa Android'in Saat uygulamasına gerçek alarm kurar ("beni 7'de kaldır").

<!-- bölüm: vision -->
## Görme: kamera, ekran, görsel

- `look_at_screen` ekran görüntüsü alıp bakar ("ekranda ne yazıyor?", "bu hata ne demek?").
- `look_at_camera` kameradan bakar ("nasıl görünüyorum?"), `take_photo` fotoğraf çekip Resimler\FRIDAY'e kaydeder.
- `look_at_image` bir resim dosyasına bakıp soruyu cevaplar.
- Görme için görme modeli (`mmproj`) indirilmiş olmalı; bir görüntü işlemcide ~20 sn sürebilir.

<!-- bölüm: desktop -->
## Masaüstü kontrolü

- Program açma, ses ve parlaklık beyne sorulmadan anında yapılır ("Chrome'u aç").
- Pencereler: `list_windows` başlıkları, `read_window` bir penceredeki düğme/menü/alanları numaralı listeler; `click`
  o listeden bir öğeye tıklar, `focus_window` öne getirir.
- Gerçek fare ve klavye: `click_on_screen` ekranda görünen bir şeye tıklar, `scroll_screen` kaydırır, `type_text` yazar,
  `press_keys` kısayol basar ("Not Defteri'ne şu metni yaz", "kaydet").
- Klavye ve yazma araçları güvenilmez içerik okunduktan sonra onaysız çalışmaz.

<!-- bölüm: files -->
## Dosyalar ve belge arama

- `find_files` bir klasörde ada göre dosya bulur, `search_code` kod/metin dosyalarında arar ("X nerede kullanılıyor").
- Belgelerle soru-cevap: `index_documents` bir klasörü dizine ekler, `search_documents` içinde arar ("sözleşmede iptal
  şartı neydi?").
- `move_to_trash` dosyayı Geri Dönüşüm Kutusu'na gönderir (geri alınabilir). Terminalden silme her zaman onay ister.
- Klasör düzenleme: "İndirilenler'i düzenle" -> `organize_folder` önce önizleme gösterir (hangi dosya hangi klasöre:
  Resimler, Belgeler, Videolar, Müzik, Arşivler, Kurulumlar, Kod, Diğer), onaydan sonra taşır. Hiçbir şey silinmez,
  inmekte olan ve yeni dosyalara dokunulmaz, "geri al" (`undo_organize`) eski hâline döndürür. Yalnız sahibe açık.

<!-- bölüm: modes -->
## Çalışma modları, konuşma akışı, kendiliğinden haber ve kişilik

- **Konuşma akışı (deneme, `FRIDAY_BARGE_IN=1` ile açılır):** FRIDAY konuşurken araya girebilirsiniz; susar ve hemen
  dinler. Kendi sesini duyup boş yere susarsa oturumda kendini kapatır. Kulaklıkla en iyi çalışır.
- **Yalnız seslenince cevap:** adı geçen her söze atlamaz; "Friday, ışığı kapat" ona söylenmiştir, "Friday'i
  güncelledim" ya da "Friday çok yavaş çalışıyor" ondan söz eder, susar. Emin olamazsa da susar; o zaman adından sonra
  emir ya da soru söyleyin ("Friday, saat kaç?"). Eskisi gibi her duyduğunda uyansın isterseniz `FRIDAY_ADDRESS=0`.
- **Söz bitince hızlı cevap:** cümleniz bitmiş görünüyorsa mikrofon beklemeden kapanır, yarım görünüyorsa sizi bekler;
  o arada devam ederseniz söz baştan sona birlikte anlaşılır. Kısa komutları ("saat kaç", "sesi kıs") yanlış anlarsa
  `FRIDAY_FAST_WORDS=0`, eski dinleme için `FRIDAY_FAST_END=0`. Ölçmek için `python measure_voice.py`.
- **Kendiliğinden haber:** yaklaşan Google Takvim toplantısı (10 dk önce), dolan bellek/disk, azalan pil kısa bir cümleyle
  söylenir; gece 23:00-08:00 arası yalnız ekrana yazılır, odak/toplantı modunda yalnız toplantı uyarısı gelir.
- **Kişilik:** sakin, sıcak, kısa ve ara sıra esprili. Değiştirmek için FRIDAY klasörüne `kisilik.md` yazın
  (ör. "Daha resmi konuş, espri yapma."); `FRIDAY_ESPRI=0` espriyi kapatır.
- **Anında cevaplar:** "dolar kaç", "euro ne kadar", "hava nasıl", "İzmir'de hava nasıl", "akşam ezanı kaçta",
  "iftar ne zaman" gibi kısa sorular modelsiz, önbellekten cevaplanır. Geçmiş, tahmin ya da hesap isteyen sorular
  (ör. "dolar geçen ay kaçtı", "100 dolar kaç TL") modele gider.
- "kodlama modu", "odak modu 25 dakika", "oyun modu", "toplantı modu", "mola modu": `work_mode` uygulamaları açar,
  sesi ayarlar, Spotify'da müzik başlatır ya da durdurur, süre verilirse bitince hatırlatır. Kısa komutlar modele
  gitmeden anında çalışır. "Modu kapat" sesi modun öncesine döndürür.
- Kendi modunu eklemek: FRIDAY klasöründe `modes.json` (ör. `{"yayın": {"label": "Yayın", "triggers": ["yayın"],
  "apps": ["OBS Studio"], "volume": 50, "music": "synthwave"}}`).
- Bas-konuş dikte: Ctrl+Alt+Boşluk basılı tutup konuş, bırakınca yazı o an açık uygulamaya yapışır (Word, tarayıcı,
  WhatsApp). Yerel Whisper, internet yok. `FRIDAY_DIKTE=0` kapatır, `FRIDAY_DIKTE_TUS=f9` tuşu değiştirir.

<!-- bölüm: clipboard -->
## Pano

- `get_clipboard` kopyaladığın metni okur ("kopyaladığım metni özetle"), `set_clipboard` metni panoya koyar.
- Pano içeriği güvenilmez sayılır.

<!-- bölüm: history -->
## Geçmiş ve rutinler

- `search_history` geçmiş konuşmalarda arar ("sana X'i söylemiş miydim?").
- Rutinler: `save_routine` tarif ettiğin adımları kaydeder ("sabah rutini: hava durumu, takvim, müzik"),
  `list_routines` listeler, `run_routine` çalıştırır ("sabah rutinini başlat").

<!-- bölüm: goals -->
## Hedefler

- `goal_add` hedef ekler (yalnızca sen onaylarsan), `goal_log` ilerleme kaydeder, `goal_status` durumu gösterir.
- Örnek: "Haftada 3 gün spor hedefi koy", "Bugün koştum, hedefe yaz", "Hedeflerim ne durumda?".

<!-- bölüm: tasks -->
## Arka plan işleri

- `run_background` uzun terminal işlerini (indirme, kurulum, büyük kopyalama) arka planda çalıştırır.
- `background_research` "derinlemesine araştır, bitince haber ver" dediğinde işi arka plana alır.
- `list_tasks` işlerin durumunu ve sonuçlarını gösterir.
- `self_review` "kendini incele" denince beğenilmeyen (👎) cevapları inceleyip düzeltme önerir (kendi kendine uygulamaz).
- Arka plan işi kimseye soramadığı için riskli ya da güvenilmez içerik sonrası komutları hiç çalıştırmaz.

<!-- bölüm: people -->
## Kişiler ve izin seviyeleri

- `introduce_person` sahip birini tanıştırınca yüzünü ve sesini kaydeder ("Friday, bu annem, onu 1. profile kaydet").
  `forget_person` kaydı siler. İkisi de yalnızca sahibe açıktır.
- Seviyeler:
  - **1:** sohbet ve müzik.
  - **2:** 1 + internette araştırma (`web_search`, `read_url`).
  - **3:** sahip gibi; ama sahibe özel işler (hafızaya yazma, kişi tanıtma, rutin kaydetme, arka plan araştırması)
    kapalıdır.
- 3. seviyede kötüye kullanım (riskli komut, FRIDAY dosyalarına dokunma, FRIDAY'i kapatma ...) kişiyi 60 dakika
  engeller ve sahibe bildirilir.
- Sahip 30 dakikadır yoksa 3. seviye dinlenmez; misafir konuşmaları ayrı geçmişte tutulur.

<!-- bölüm: code -->
## Kodlama

- Proje: `open_project` projeyi açıp haritasını çıkarır; `code_symbols`, `code_search`, `code_read` okur.
- Değiştirme: `code_edit` tek değişiklik (sözdizimi denetimi + diff), `code_patch` çok dosyalı atomik yama,
  `code_file_op` dosya/klasör işlemi (silinen çöpe yedeklenir).
- `code_git` status / diff / commit / checkpoint / rollback, `run_tests` testleri koşar, `code_task` görev planı tutar.
- `code_autopilot` büyük çok dosyalı görevlerde plan-kod-test-onarım döngüsünü yerelde yürütür.
- Örnek: "friday projesini aç, toolroute'taki hatayı bul ve testleri çalıştır".

<!-- bölüm: docs -->
## Belge okuma ve yazma

- `read_doc` PDF / Word / Excel / CSV / metin okur, `find_docs` kullanıcı klasörlerinde dosya arar.
- `write_doc` txt / md / docx / xlsx / csv yazar (üzerine yazmadan önce yedek alır).
- Örnek: "Masaüstündeki fiyat listesini oku", "Bu tabloyu Excel'e yaz".

<!-- bölüm: image -->
## Görsel üretimi

- `make_image` yerel olarak görsel üretir (istem İngilizce yazılır).
- `edit_image` kırpar, boyutlandırır, parlaklık/bulanıklık/yazı ekler ya da varyasyon üretir.
- Ayrı kurulum gerekir: `setup_imagegen.ps1`.

<!-- bölüm: browser -->
## Tarayıcı otomasyonu

- `browse` sayfayı açıp metni ve numaralı öğeleri verir, `browser_act` tıklar / yazar / seçer / kaydırır,
  `browser_read` açık sayfanın ilgili kısmını okur.
- JavaScript'li sayfalar için görünmez tarayıcı kullanır; bot doğrulamalarını aşmaz.
- Kurulum: `setup_browser.ps1` (Playwright + Chromium).

<!-- bölüm: phone -->
## Telefon: arama, SMS, WhatsApp, Instagram

- `phone_do` telefondaki FRIDAY uygulaması (ya da Termux köprüsü) üzerinden iş yapar: bildirim, alarm, zamanlayıcı,
  ses, uygulama açma, WhatsApp mesajı ("Ayşe'ye WhatsApp'tan geç kalacağım yaz"), Instagram, ekran okuma ve dokunma,
  parlaklık, Wi-Fi, fener, pil durumu, pano, arama ve meşgul cevabı.
- `recent_calls` FRIDAY'in WhatsApp'tan yaptığı ya da cevapladığı görüşmelerin ve meşgulken bırakılan notların
  özetidir.
- Kurulum ve eşleştirme: `telefon_bagla.bat` (Tailscale + QR) ve docs/TELEFON_KURULUMU.md.
- Köprü trafiği HMAC ile imzalanır, aynı istek iki kez kabul edilmez; yalnızca özel ağ adreslerinden bağlanılır.

<!-- bölüm: mcp -->
## MCP eklentileri (ERP / Cari)

- `mcp_list_servers` bağlı eklenti sunucularını ve araç sayılarını gösterir, `mcp_reload` `mcp_servers.json`'u yeniden
  yükler.
- Eklentilerin kendi araçları varsayılan `trust="ask"` ile her çağrıda onay ister.
- Hazır demo: plugins/erp_demo_mcp.py (`setup_friday.ps1 -WithDemoMcp`). Ayrıntı: docs/KURUMSAL_OTOMASYON.md.

<!-- bölüm: rag -->
## Bilgi bankası (RAG)

- `rag_index` bir dosyayı ya da metni yerel bilgi bankasına ekler, `rag_search` anlamsal arar ("fiyat listesinde X
  ürününün fiyatı ne?"), `rag_list` listeler, `rag_delete` kaldırır.
- Arayüze PDF / DOCX / XLSX / CSV / TXT / görsel sürükleyip bırakabilirsin.
- `.env`, anahtar ve token içeren dosyalar dizinlenmez. Aramalar aktif çalışma alanına göre ayrılır.

<!-- bölüm: workflow -->
## Kurumsal iş akışları ve fatura

- `draft_invoice` müşteri, VKN/TCKN ve kalemlerden KDV'yi kuruşu kuruşuna hesaplayan fatura **taslağı** açar.
  `approve_invoice` taslağa onay kartıyla iç onay verir ve arşivler (resmî gönderim değildir). `list_invoices` listeler.
- `workflow_create` onay kapılı çok adımlı iş akışı tanımlar, `workflow_list` listeler, `workflow_run` onay alarak
  çalıştırır.
- `audit_recent` fatura / iş akışı / eklenti geçmişini (yalnızca eklenen denetim günlüğü) gösterir.

<!-- bölüm: efatura -->
## e-Fatura

- `send_einvoice` yalnızca **onaylanmış** bir faturayı resmî e-Fatura / e-Arşiv olarak gönderir; bunun için ayrıca onay
  istenir. `efatura_status` ayarları ve gönderim durumunu gösterir.
- Sağlayıcı bilgileri `efatura.json` dosyasında durur (depoya girmez).

<!-- bölüm: skills -->
## Beceriler ve çalışma alanları

- `skill_list` beceri dosyalarını (skills/*/SKILL.md) ve aktif çalışma alanını gösterir, `skill_save` yeni beceri kaydeder.
- `workspace_switch` çalışma alanını değiştirir: genel, muhasebe, satis, kodlama, kisisel ya da özel bir ad. Bilgi
  bankası aramaları alana göre ayrılır.
- Üslup ve kurallar için SOUL.md (örnek: SOUL.example.md).

<!-- bölüm: automation -->
## Otomasyon: klasör izleme, yedek, döküm

- `watch_add` bir klasörü izlemeye alır (bilgi bankasına ekle, ses dök ya da fatura tara), `watch_list` ve
  `watch_remove` yönetir.
- Geri al: `snapshot_file` düzenlemeden önce yedek alır, `snapshot_restore` geri yükler, `snapshot_list` listeler.
- `transcribe_meeting` toplantı kaydını yazıya döker, karar / aksiyon / tutarları çıkarır.
- `export_accounting_csv` fatura kayıtlarını muhasebe için CSV'ye aktarır.

<!-- bölüm: channels -->
## Telegram ve brifing

- `briefing_now` bekleyen faturalar, iş akışları ve son belgelerden yönetici brifingi hazırlar.
- `telegram_send` yapılandırılmış sahip sohbetine mesaj gönderir.
- Telegram botu yalnızca izin listesindeki sahip sohbetiyle konuşur: /brifing, /faturalar, /durum, /ara.

<!-- bölüm: mind -->
## Özerk düşünme (İç ses)

- Boştayken planlar, salt-okunur araştırır ve kendini eleştirir; güveni düşük (0.65 altı) sonuçları atar.
- `mind_status` açık konuları, içgörüleri ve onay bekleyen önerileri gösterir; `mind_focus` yeni bir düşünme konusu
  ekler; `mind_think_now` döngüyü hemen çalıştırır.
- Öneriler kendi kendine uygulanmaz: arayüzde İç ses panelinde Uygula / Reddet beklenir.
- Ortam dinleme (overhear) açıksa duyduğu bilgiler de burada "onay bekliyor" olarak çıkar; `FRIDAY_OVERHEAR=0` kapatır.
