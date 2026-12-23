# FRIDAY

[![tests](https://github.com/bu-ra34/friday/actions/workflows/tests.yml/badge.svg)](https://github.com/bu-ra34/friday/actions/workflows/tests.yml)

**%100 yerel, gizlilik odaklı Türkçe yapay zekâ asistanı ve kurumsal otomasyon platformu.**
Harici LLM API'si veya bulut bağımlılığı olmadan kendi bilgisayarınızda çalışır; masaüstü otomasyonu, ses/yüz tanıma, kodlama ajanı, yerel bilgi bankası (RAG), MCP eklenti motoru ve onay kapılı iş akışlarını tek platformda birleştirir.

---

## Öne Çıkanlar

- **Çift Yerel Beyin + Efor Yönetimi:** Varsayılan `llama.cpp` arka ucu (**`dengeli · 64K`** profili; sihirbaz kataloğunda `Qwen3-8B-Q4_K_M`, `Qwen3.6-35B-A3B-UD-Q2_K_XL` ve `Qwen3.6-35B-A3B-UD-IQ3_XXS`, `zirve` profilinde `128K` bağlam) veya `Ollama` arka ucu (`$env:FRIDAY_BACKEND="ollama"`). Komut Merkezi'nden `Low / Medium / High / XHigh / Ultra` efor seviyeleri, bağımsız **Kodlama modu** anahtarı ve opsiyonel **Hızlı Low** (küçük model yönlendirmesi) seçilebilir.
- **Yerel MCP Eklenti Motoru ([mcpclient.py](mcpclient.py)):** `stdio` (JSON-RPC 2.0) ve SSRF korumalı yerel HTTP MCP sunucularını (`mcp_servers.json`) bağlar; varsayılan `trust="ask"` her harici araç çağrısında kullanıcı onayı ister. Hazır demo ERP/Cari sunucusu ([plugins/erp_demo_mcp.py](plugins/erp_demo_mcp.py)) ile gelir.
- **Dosya Yükleme, Türkçe Hibrit RAG & Sohbet Sıkıştırma ([rag.py](rag.py), [turn.py](turn.py)):** Arayüze PDF/DOCX/XLSX/CSV/TXT/görsel sürükleyip bırakın (`/api/upload`), belgeleri gizli veri filtresiyle yerel 256 boyutlu vektör bilgi bankasında (`rag_index`, `rag_search`) arayın. Uzun sohbetlerde bağlam dolarken eski turlar otomatik özetlenir.
- **Onay Kapılı Kurumsal İş Akışları & Fatura Taslağı ([workflows.py](workflows.py)):** `Decimal` hassasiyetle KDV/ara toplam hesabı, `VKN/TCKN` doğrulama, **kullanıcı onay kartı olmadan resmîleşmeyen** fatura taslakları (`draft_invoice` → `approve_invoice`), `exports/invoices/` altında HTML/JSON arşiv ve ekleme-yalnız (append-only) denetim günlüğü (`audit_recent`).
- **Telegram Botu & Günlük Yönetici Brifingi ([channels.py](channels.py)):** Sadece sahip `chat_id` izin listesiyle çalışan yerel uzun-yoklamalı Telegram botu (`channels.json`), zamanlanmış günlük yönetici brifingi (`/brifing`), satır içi butonla tek tık fatura onayı/iptali (`/faturalar`), `/durum` ve `/ara` komutları.
- **Klasör İzleyici & Toplantı Ses Dökümü ([automation.py](automation.py)):** Seçilen klasörleri (`rag_index` veya `invoice_scan` modunda) otomatik izleyip gizli dosyaları (`.env`, anahtarlar) atlayarak SHA-256 tekilleştirmeyle indeksler; yüklenen `.wav`/`.mp3`/`.m4a`/`.ogg`/`.flac`/`.webm` toplantı kayıtlarını Türkçe metne döküp aksiyon/tutar çıkarır ve RAG'a ekler.
- **Yetenekler, `SOUL.md` & Çalışma Alanları ([skills.py](skills.py)):** `skills/*/SKILL.md` ile modüler görev talimatları, `SOUL.md` ile kişiselleştirilmiş üslup/kurallar ve çalışma alanı (`genel`, `muhasebe`, `satis`, `kodlama`, `kisisel`) bazlı yalıtılmış RAG araması.
- **Anlık Görüntüler (Geri Al) & ROI/CSV Dışa Aktarımı ([automation.py](automation.py)):** Dosya değişikliği öncesi tek tık geri yüklenebilir anlık görüntüler (`snapshot_file`, `snapshot_restore`), onaylı fatura/tasarruf ROI özeti ve UTF-8-SIG muhasebe CSV dışa aktarımı (`export_accounting_csv`).
- **Ses, Yüz Tanıma & Ortam Dinleme (`overhear`):** `faster-whisper` + `Piper` Türkçe TTS + `sherpa-onnx` konuşmacı doğrulama + OpenCV `YuNet/SFace` yüz tanıma. TV/YouTube gürültü ve 60 sn tekrar filtresiyle (`voice.py`, `overhear.py`) yalnızca sahibin sesi doğrulandığında onay bekleyen not çıkarır.
- **Özerk Düşünme Motoru v2 ([mind.py](mind.py)):** Boş zamanlarda çok adımlı (Planlayıcı → Salt-okunur Araştırma → Öz-Eleştiri Sentezi) bilişsel döngü yürütür; düşük güvenilirlikli (`< 0.65`) çıktıları eler, **İç ses** paneline tek tıkla uygulanabilir/reddedilebilir aksiyon önerileri sunar ve kullanıcı geri bildirimlerinden ağırlık öğrenir.
- **Kendi Yeteneklerini Bilir ([docs/KULLANIM_REHBERI.md](docs/KULLANIM_REHBERI.md)):** Her turda yalnızca ilgili araçlar gönderilse de "ne yapabiliyorsun" sorusunda `my_capabilities` 117 aracın canlı listesini ve bu rehberin ilgili bölümünü (örnek cümleler, izin seviyeleri, onay kapıları) döndürür; rehberde adı geçen her aracın gerçekten var olduğu testle denetlenir.
- **Kodlama, Tarayıcı & Mobil Köprü:** Proje bazlı kodlama araçları (`codews.py`, `codeagent.py`), Playwright tarayıcı otomasyonu (`browser.py`) ve mobil PWA köprüsü (`bridge.py`, `mobile/`).

---

## Modelsiz Hızlı Bakış

Model indirmeden arayüzü görmek için depoyu indirip `ui/index.html?demo=1` dosyasını tarayıcıda açın: küre, sohbet, araç çağrıları ve İç ses paneli sahte verilerle canlı oynar. Kurulum sihirbazı da `ui/wizard.html` dosyasında.

---

## Hızlı Kurulum (Windows, Python 3.12)

### 1. Görsel Kurulum & HuggingFace Model Sihirbazı (Önerilen)
```powershell
# Çift tıklayarak veya terminalden başlatın:
.\kurulum_sihirbazi.bat
# veya:
python wizard.py
```
Sihirbaz donanımınızı (RAM, disk, GPU/VRAM) otomatik algılar; Python paketlerini tek tıkla kurar, HuggingFace üzerinden **devam ettirilebilir (HTTP Range)** indirmeyle aşağıdaki 3 modelden uygun olanı + isteğe bağlı Görme (`mmproj`) ve Türkçe Ses (`Piper`) paketlerini indirir:

| Profil | Model | Boyut | Önerilen Sistem |
|---|---|---:|---|
| **Hafif · Hızlı** | `Qwen3-8B-Q4_K_M.gguf` (`unsloth/Qwen3-8B-GGUF`) | 5.03 GB | 8 GB RAM / hızlı başlangıç |
| **Dengeli (Önerilen)** | `Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf` (`unsloth/Qwen3.6-35B-A3B-GGUF`) | 12.29 GB | 16 GB RAM · MoE (3B aktif) |
| **Zirve · Kalite** | `Qwen3.6-35B-A3B-UD-IQ3_XXS.gguf` (`unsloth/Qwen3.6-35B-A3B-GGUF`) | 13.21 GB | 16–32+ GB RAM · yüksek hassasiyet |

*(Varsayılan çalışma profili **`dengeli · 64K`**'dır. `llama.cpp` modu için `llama/llama-server.exe` gerekir — Sihirbaz Adım 1'deki indirme bağlantısından temin edip `llama/` klasörüne açabilirsiniz. Özel HuggingFace GGUF repo/URL desteği de dahildir; `HF_TOKEN` bellekte kalır, diske yazılmaz.)*

### 2. Tek Komutla CLI Kurulum
```powershell
powershell -ExecutionPolicy Bypass -File setup_friday.ps1 -WithDemoMcp -CreateShortcut
```
İsteğe bağlı bayraklar:
- `-Wizard`: Görsel kurulum sihirbazını (`wizard.py`) açar.
- `-WithBrowser`: Playwright + Chromium kurulumunu ekler (`setup_browser.ps1`).
- `-WithDemoMcp`: `mcp_servers.example.json` dosyasını `mcp_servers.json` olarak etkinleştirir.
- `-CreateShortcut`: Masaüstüne `FRIDAY.lnk` kısayolu ekler.
- `-SkipPip`: Paketler zaten kuruluysa `pip install` adımını atlar.

Kurulum sonrası veya herhangi bir anda sistem sağlığını kontrol etmek için:
```powershell
python doctor.py          # Okunabilir Türkçe durum raporu
python doctor.py --json   # JSON çıktı
```

### 3. Manuel Paket Kurulumu
```powershell
python -m pip install -r requirements.txt
```
*(Görsel üretimi için ayrı sanal ortam: `setup_imagegen.ps1`)*

### 4. Çalıştırma
- **Tepsi + Arayüz (önerilen):** `start_friday.bat` (veya `pythonw tray.py`)
- **Konsol (yazılı):** `python friday.py`
- **Konsol (sesli):** `python friday.py --ses` — Enter'a basıp konuşun (veya yazın); `"çık"` / `"kapat"` ile çıkılır.
- **Küçük/hızlı Ollama arka ucu:** `$env:FRIDAY_BACKEND="ollama"; python friday.py`
- **Telefonu bağla (Tailscale + QR):** `telefon_bagla.bat` dosyasına çift tıklayın — rehber: **[docs/TELEFON_KURULUMU.md](docs/TELEFON_KURULUMU.md)**

> Kurumsal ERP/Cari MCP bağlantısı ve uçtan uca fatura taslağı kurulumu için adım adım rehber: **[docs/KURUMSAL_OTOMASYON.md](docs/KURUMSAL_OTOMASYON.md)**

---

## Dinleyip Düşünme (`overhear`) ve Gizlilik Kapıları

Sesli uyandırma modunda ("Friday" denmeden) sahibin kendi kendine söylediği kısa sözler analiz edilip boştayken öneriye dönüştürülür. Gizlilik kapıları:
1. Yalnızca sesi **sahibe** doğrulanan konuşma işlenir (`FRIDAY_OWNER_MARGIN`, `FRIDAY_LEARN_MIN`).
2. Kamera açıksa kadrajda **yalnız sahip** olmalı ve yüz görünür olmalıdır.
3. Duraklatılmamış olmalı ve FRIDAY kendi konuşurken dinlemez.
4. Medya/TV/YouTube dolguları (`is_overhear_noise`) ve 60 saniye içindeki ardışık tekrarlar elenir.
5. Çıkarılan bilgiler otomatik kaydedilmez: arayüzde **İç ses → "Duyduğum bilgiler (onay bekliyor)"** altında **Kaydet / Sil** onayı bekler (`FRIDAY_OVERHEAR=0` ile tamamen kapatılabilir).

---

## Güvenlik Modeli

- **Güvenilmez İçerik İşaretleme (`guard.py`):** Web, mail, takvim, belge ve pano çıktıları `<<<… — güvenilmez veri>>>` ile işaretlenir. Bu içerik okunduğu tur ve bir sonraki tur boyunca terminal, Python, arka plan, klavye, hafıza ve kod/belge yazma komutları onaysız çalışmaz.
- **Komutlar Varsayılan Olarak Onaylı:** `run_shell` ve `run_python` her seferinde onay ister (yalnızca "bir daha sorma" denen zararsız türler hariç). Riskli olmayan komutların sormadan çalışmasını isteyenler `FRIDAY_AUTO_RUN=1` ile açabilir; bu durumda da `RISKY` kalıbına uyan ve güvenilmez içerikten sonra gelen komutlar yine onay ister.
- **Onay Kapıları:** Riskli komutlar (`RISKY`), `mcpclient` harici araçları (`trust="ask"`), fatura resmîleştirme (`approve_invoice`) ve onay gerektiren iş akışları kullanıcı onayı (konsolda `e/h`, seste veya arayüz onay kartında 60 sn zaman aşımıyla) olmadan çalışmaz.
- **Gizli Bilgi & SSRF Koruması:** `rag.py` `.env`, token, özel anahtar gibi hassas içerikleri indekslemez; `mcpclient.py` uzak HTTP sunucularını açık izin (`allow_remote`) olmadan reddeder; `/api/upload` yalnızca yerel oturum token'ı ve Host/Origin doğrulamasıyla kabul edilir.
- **Argüman & İddia Denetimi:** Araç çağrıları şemaya göre doğrulanır; tur içinde gerçekten başarıyla çalışmış araç yoksa modelin `"yaptım"` iddiası kullanıcıya iletilmez.
- **Bilinen Sınırlar:** Ekran görüntüsünden ve yerel salt-okunur dosyalardan okunan ham metin güvenilmez olarak işaretlenmez; 3. seviye misafirin dosya okuması engellenmez; telefon köprüsü imzalıdır ama ek uçtan uca şifreleme katmanı taşımaz.

---

## Test ve Ölçüm

Eval ve birim testler gerçek `memory.db`, pencereler, Spotify ve internete dokunmaz (geçici DB ve sahte dünya kullanır). Çalışan bir FRIDAY veya `llama-server` varken koşmayı reddeder.

- **Tek komutla bütün testler (LLM, mikrofon, kamera gerekmez):**
  ```powershell
  python eval/run_tests.py          # eval/ + mobile/tests, ~1000 test
  python eval/run_tests.py -k guard # adında "guard" geçenler
  ```
  Windows dışında (ve GitHub Actions'ta) masaüstü/ses paketlerinin yerine `eval/platform_stubs.py` sahteleri konur, yalnız Windows'ta anlamlı ~20 test atlanır. CI kurulumu için `requirements-ci.txt`.
- **Elle seçilmiş birim & entegrasyon paketi:**
  *(Not: `eval/test_ui.py` mutlaka `eval/test_units.py`'den önce verilmelidir.)*
  ```powershell
  python -m unittest eval/test_ui.py eval/test_units.py eval/test_coding_peak.py eval/test_platform_v2.py eval/test_packaging_and_e2e.py eval/test_wizard.py eval/test_v3_os.py eval/test_mind.py eval/test_overhear.py eval/test_idle.py eval/test_toolroute.py eval/test_guard.py eval/test_codews.py eval/test_bridge.py eval/test_face.py
  ```
- **32 Türkçe vaka (canlı beyin evali):** `python eval\run.py --repeat 3 --seed 1`
- **Gerçek hatalardan vaka hasadı:** `python eval\harvest.py` (ardından `python eval\run.py --auto`)
- **Model/aday karşılaştırma:** `python eval\compare.py`
- **İstem ölçümü:** `python measure_prompt.py --offline` (`--live --code baseline --runs 3`)
- **Darboğaz tablosu:** `python perf.py` (gerçek kullanımdan: her aşamanın medyanı ve %95'i, önbellek payı, üretim
  hızı, en yavaş araçlar ve öneri)
- **Hız tablosu:** `python measure_prompt.py --live --speed` (llama-server açık, FRIDAY kapalı): önek önbelleğinin soğuk okunması, diske yazılıp yüklenmesi, ilk token, üretim hızı ve yönlendirmeli/sabit araç listesinin sohbet boyu maliyeti; ayrıntı [CHANGELOG.md](CHANGELOG.md)
- **Eğitim (LoRA) verisi dışa aktarımı:** `+` / `-` ile puanlanan iyi yanıtlardan `python export_training.py`

---

## Dosya Yapısı

- **Çekirdek & Arayüz:** [friday.py](friday.py), [turn.py](turn.py), [guard.py](guard.py), [toolroute.py](toolroute.py), [uibridge.py](uibridge.py), [ui.py](ui.py), [ui/index.html](ui/index.html), [tray.py](tray.py)
- **Platform v2/v3 (Kurumsal, Otomasyon & Kanallar):** [mcpclient.py](mcpclient.py), [rag.py](rag.py), [workflows.py](workflows.py), [skills.py](skills.py), [automation.py](automation.py), [channels.py](channels.py), [SOUL.example.md](SOUL.example.md), [channels.example.json](channels.example.json), [skills/](skills/), [plugins/erp_demo_mcp.py](plugins/erp_demo_mcp.py), [mcp_servers.example.json](mcp_servers.example.json)
- **Kurulum & Sağlık:** [wizard.py](wizard.py), [ui/wizard.html](ui/wizard.html), [kurulum_sihirbazi.bat](kurulum_sihirbazi.bat), [setup_friday.ps1](setup_friday.ps1), [doctor.py](doctor.py), [start_friday.bat](start_friday.bat), [requirements.txt](requirements.txt)
- **Araç Modülleri:** [desktop.py](desktop.py), [spotify.py](spotify.py), [gmail.py](gmail.py), [reminders.py](reminders.py), [docs.py](docs.py), [browser.py](browser.py), [codews.py](codews.py), [codeagent.py](codeagent.py), [imagegen.py](imagegen.py), [workspace.py](workspace.py), [history.py](history.py), [longmem.py](longmem.py), [worldmodel.py](worldmodel.py), [goals.py](goals.py), [bridge.py](bridge.py)
- **Ses, Yüz & Arka Plan:** [face.py](face.py), [voice.py](voice.py), [overhear.py](overhear.py), [mind.py](mind.py), [persons.py](persons.py), [idle.py](idle.py), [selfdev.py](selfdev.py), [improve.py](improve.py)
- **Dokümantasyon & Testler:** [docs/KULLANIM_REHBERI.md](docs/KULLANIM_REHBERI.md) (FRIDAY'in kendi kullanım rehberi; `my_capabilities` aracıyla modele de verilir), [docs/KURUMSAL_OTOMASYON.md](docs/KURUMSAL_OTOMASYON.md), [eval/](eval/), [mobile/](mobile/)

---

## Lisans

[MIT](LICENSE) © 2026 Buğra Koç
