# FRIDAY yol haritası: 6 track

Bu belge 6 spec'i (prompt-tools, voice, agentic, learning, memory, eval) tek sıraya koyar. Ayrıntılar spec'lerde; burada track adıyla ve adım numarasıyla anılırlar (ör. `voice P1-REC`).

Spec'ler bazı işleri ikişer kez tanımlıyor. Her ortak parça tek bir track'e verildi:

| Ortak parça | Sahibi | Diğerleri ne yapar |
|---|---|---|
| `build_system` / `respond` ayrımı, `STATS`, `OPTIONS` | **eval** STEP 0/0b | prompt-tools STEP 2 ve STEP 8b bunları genişletir, aynı kodu ikinci kez yazmaz. learning Step 11 hazır STATS'ı kullanır. |
| Bilinmeyen araç ve yanlış argüman koruması | **prompt-tools** STEP 5 (erken, hızlı kazanç) | agentic A2 `run_tool()` bu korumanın üstüne kurulur. memory 9c iptal. |
| Araç çağrısı başına log satırı | **agentic** A2 (JSON `role='tool'` satırı) | memory transcript bu satırı okur, memory 9d iptal. learning'in `trace` kolonu yalnızca `{think, retry}` bayraklarını tutar, araçlar log satırından okunur. SECRET maskeleme (learning Step 2) bu satıra uygulanır. |
| `remember` tekrar kontrolü | **memory** 9b (yalnız birebir aynı metin) | Dönüş metni agentic'teki `TAMAM: Zaten kayıtlı` olur. agentic A3'teki difflib ≥0.9 benzerlik kontrolü **iptal**: "çalışıyor / çalışmıyor" gibi zıt cümleler bu eşiği geçip yanlışlıkla atılırdı. |
| Bağlam taşması ve LLM hatası | **prompt-tools** `fit_context` + STEP 7a | agentic A7'den yalnızca Türkçe hata cümleleri alınır. |
| Ollama preload / ısıtma | **learning** Step 10 `warm_brain` | voice P2-PRELOAD iptal, onun yerine `warm_brain` kullanılır. |
| `preserve_thinking` (llama.cpp) | **agentic** B4 | — |
| Kayıt iddiası kontrolü | memory step 10 hemen gelir | agentic B1'deki MEMORY kategorisi gelince memory'nin kontrolü silinir. |
| `export_training.py` | learning Step 7 (FRIDAY_DB) | agentic A10 sadece filtre ekler. |

---

## 1) Özet tablo

| Track | Beklenen kazanç | Efor | Kaynak maliyeti | Risk |
|---|---|---|---|---|
| **eval** | Kendi başına FRIDAY'i iyileştirmez. Her değişikliği 32 vakalık Türkçe testle sayıya döker, gerilemeleri yakalar. Tasarım sırasında 6 üretim hatası buldu. | 10 sa | İndirme yok. Koşu başına 4-6 dk GPU, `--repeat 3` ile 15-18 dk. ~200 MB RAM. | Düşük. Sahte araçlar gerçek davranıştan sapabilir, tek koşu gürültülü olur. |
| **prompt-tools** (Faz A) | Çöküşler biter: bağlam taşması, Ollama kapalı olması, uydurma araç adı. Ollama'da araçlı turdan sonra eski çıktılar yeniden işlenmez (tahmin 0,5-2 sn/tur). llama.cpp'de yeni oturumun 2,5 sn'lik baştan işleme maliyeti kalkar (ölçülmüş). | 4,5 sa (+Faz B opsiyonel) | Sıfır indirme. VRAM ve RAM değişmez. | Düşük-orta. Karakter sayısıyla token tahmini hatalı olabilir. Suffix dondurma Ollama şablonuna bağlı (kendini kapatan bir kontrolü var). |
| **voice** | P1: konuşma sonu bekleme ~0,4 sn kısalır. Tek kelimelik komutlar geçer. "İzlediğiniz için…" halüsinasyonu engellenir. Listeler sesli okunmaz. Bir tuşla susturma ve düşünmeyi kesme. P2: GPU STT sığarsa STT ~2,5 sn'den 0,2-0,5 sn'ye iner. P3: "Hey Friday". | 13 sa (P1 5 · P2 4 · P3 4) | P1-P2 indirme yok. P3 sadece bench için ~55 MB pip paketi. GPU STT 0,5-1,6 GB VRAM. | Orta. GPU STT hiç sığmayabilir. P3 wake-word Türk aksanında zayıf kalabilir. |
| **agentic** | "Yaptım" deyip yapmama sorunu: ses %X ve karışık mod gerçek araç olur. Doğrulanmamış başarı iddiası hedefi eylem turlarının <%3'ü. "ses kısılmadı" artık tuşa basmaz. Silme komutları onaya bağlanır. | 14 sa (A 8 · B 6) | İndirme yok. Spotify ile okuma ~0,3-1,6 sn, ihlal olursa +1 model turu (en fazla 2). | Orta. Regex tabanlı kontrol yeni ifadeleri kaçırabilir. PowerShell ses snippet'i henüz doğrulanmadı (A0). |
| **memory** (Faz 1) | Her oturum son 2 konuşmanın özetiyle başlar (bugün 0). "dün ne konuştuk" çalışır. Row-210 tipi sahte "kaydettim" yakalanır. | 6,5 sa | İndirme yok. Prompt +150-250 token. Çıkışta 3-5 sn özet (Ctrl+C ile atlanır). | Orta. 8B model özeti yanlış yazabilir. Çözüm `memory.py --forget`, gerekirse `FRIDAY_MEMORY=off`. |
| **learning** | q8_0 KV ~540 MiB VRAM açar (GPU STT için gerekli). `keep_alive -1` ile 5 dk boşta kalınca yeniden yükleme biter. İlk tur ısıtılır. `düzeltmeler` komutu, kullanıcının yazdığı dersler. | 4,5 sa | İndirme yok. Günde ~50 KB DB. | Düşük. `OLLAMA_KV_CACHE_TYPE` tüm Ollama modellerini etkiler. Çökmede model VRAM'de kalır. |
| **Toplam** | | **~52 sa** (tekrarlar düşülünce ~50) | | |

---

## 2) Uygulama dalgaları

**Kural:** `friday.py` ve `voice.py` için aynı anda tek iş çalışır. Aşağıdaki **F1→F8** sırası `friday.py` kilidinin sırasıdır. Her F adımından önce:
- `.bak-<tarih>` yedeği alınır,
- dosya yeniden okunur (satır numaralarına güvenilmez),
- ardından `eval` unit testleri koşulur.

**Yeni dosyalar paralel yazılabilir.** Hiçbir iş bunlara aynı anda dokunmaz:
- `eval/*`
- `measure_prompt.py`
- `memory.py`, `test_memory.py`
- `agent.py`, `tests/test_agentic.py`, `tools/claims_probe.py`
- `voice_bench.py`, `test_voice.py`
- `tests/test_learning.py`

### Dalga 0: hazırlık (~1 sa)
| İş | Dosya |
|---|---|
| Yedekler: friday/desktop/spotify `.bak`, `memory.db.bak-20261027` (FRIDAY kapalıyken) | — |
| voice Phase 0: kullanıcı 25 Türkçe komut kaydeder (~15 dk), TTS hız seçimi | `voice_bench.py` (yeni), `tests/audio/` |
| agentic A0: PowerShell ses snippet'inin elle kontrolü (~2 dk) | — |

### Dalga 1: ölçüm altyapısı ve baseline (~11 sa)
| İş | friday.py kilidi | Paralel dosyalar |
|---|---|---|
| **F1** eval STEP 0 + 0b: build_system/respond/media_shortcut ayrımı, STATS, OPTIONS (davranış birebir aynı) | ✔ | — |
| eval STEP 1-10: harness, sahte araçlar, 32 vaka, unit testler | — | `eval/*` |
| prompt-tools STEP 9: `measure_prompt.py`, F1 sonrası `baseline/` kopyası | — | `measure_prompt.py` |
| **BASELINE:** `eval run.py --baseline --repeat 3` (qwen3:8b; kullanılıyorsa llamacpp da), `measure_prompt --live --code baseline` | — | çıktılar `eval/results`, `%TEMP%\friday_measure` |

### Dalga 2: hızlı kazançlar (~8 sa)
| İş | Sahip dosya |
|---|---|
| **F2** prompt-tools Faz A, STEP 1-8 ve 11: dondurma, fit_context, try/except, saat SYSTEM'den çıkar, FRIDAY_SAFE, run_shell 6000 | `friday.py`, README |
| **F3** learning Step 7-10: `keep_alive -1`, `unload_ollama`, `warm_brain` (voice preload'unu da karşılar), export_training'e tek satır | `friday.py`, `export_training.py` |
| learning Step 8: Ollama env `q8_0` + FA=1, sakin bir anda tray'den yeniden başlatma | ortam değişkeni |
| voice P2-MEASURE: env değişikliğinden önce ve sonra `nvidia-smi` serbest VRAM ölçümü, STT tepe VRAM ölçümü | (sadece ölçüm) |
| voice P1 iç kısım: Vad, record, transcribe, clean_transcript, Speaker | **voice.py** (paralel, friday.py'ye dokunmaz) |
| agentic A3-A5 (desktop/spotify): HATA/TAMAM önekleri, spotify_shuffle, set_spotify_volume, set_volume | **desktop.py, spotify.py** (paralel) |
| agentic A1: `agent.py` saf fonksiyonlar | `agent.py` (yeni) |

Dalga sonunda eval karşılaştırması ve `measure_prompt --compare` yapılır.

### Dalga 3: ses ve dürüstlük çekirdeği (~15 sa)
| İş | Sahip dosya |
|---|---|
| **F4** voice P1 friday kısmı: ReplyStream END/liste/MAX_SPOKEN, `Interrupted` ile kesme, döngüde `reset()` | `friday.py` |
| **F5** agentic Faz A friday kısmı: `run_tool` (F2 korumasının üstüne, durum + tek log satırı), çekirdek araç durum kelimeleri, MEDIA_COMMANDS düzeltmesi, RISKY_SHELL, TEXT_CALL, HONESTY satırı | `friday.py` |
| **F6** memory Faz 1 bağlantısı: setup, birebir aynı metin kontrolü, SYSTEM sonu (facts → EARLIER CONVERSATIONS), recall, çıkış hook'u, kayıt iddiası kontrolü | `friday.py` (+ `memory.py` paralel yazıldı) |
| voice P2 iç kısım: `_cuda_libs`, `_load_whisper` kademeleri | **voice.py** (F4'ten sonra, paralel) |
| agentic eval vakaları (~8) | `eval/cases.py` |

### Dalga 4: koruma ve ince ayar (~10 sa)
| İş | Sahip dosya |
|---|---|
| **F7** agentic Faz B: iddia cümlelerini tutma (ReplyStream, voice F4'ten sonra), goals, `preserve_thinking`. memory'nin kayıt iddiası kontrolü burada silinir. Kapı: claims_probe B5. | `friday.py`, `agent.py` |
| **F7b** voice P2-GUARD: `/api/ps` kısmi offload koruması | `friday.py` |
| **F8** learning (a): trace bayrakları, `düzeltmeler` / `dersler` / `ders ekle` / `ders sil`, lessons bloğu (facts → lessons → EARLIER CONVERSATIONS → VOICE MODE) | `friday.py` |
| prompt-tools Faz B (opsiyonel, eval 3 koşu kapısı): SYSTEM ve TOOL_SPECS kısaltma | `friday.py` (F8'den sonra), desktop.py, spotify.py |

### Dalga 5: isteğe bağlı ve ertelenenler
- voice P3 (`FRIDAY_WAKE=1`, `voice.py` + `friday.py` döngüsü).
- agentic C (research, atomik masaüstü araçları, sayı koruması).
- memory Faz 2 (embedding). Tetik: facts bloğu >4000 karakter veya gerçek hatırlama kaçırmaları.
- learning'in ertelenen kapıları (ders önerme, LoRA).

---

## 3) VRAM / RAM bütçesi

Ölçülmüş temel: 8188 MiB toplam, boştayken **7808 MiB serbest** (~231 MiB WDDM ayırıyor). Anlık serbest RAM 0,9-1,3 GB ölçüldü (o sırada başka işler çalışıyordu).

### A) Ollama qwen3:8b (varsayılan beyin)
| Bileşen | VRAM bugün (f16 KV) | VRAM q8_0 KV (learning Step 8 sonrası) | RAM |
|---|---|---|---|
| qwen3:8b, 8k bağlam | ~6,6-7,0 GB (KV 1152 MiB, ölçülmüş) | ~6,1-6,5 GB (KV ~612 MiB) | ~0,5-1 GB (tahmin) |
| Serbest kalan | **~0,9-1,3 GB** | **~1,4-1,8 GB** | — |
| STT small-gpu int8_float16 | 0,5-0,8 GB (tahmin) → sınırda | sığar (tahmin) | 0,5-0,9 GB |
| STT turbo-gpu | 1,3-1,6 GB → **sığmaz** | sınırda, P2-MEASURE belirler | +1,6 GB geçici (yüklemede) |
| STT small-cpu (yedek kademe) | 0 | 0 | 0,4-0,6 GB |
| Piper TTS, Silero VAD, wake word | 0 | 0 | VAD ~20 MB, wake 30-100 MB, Piper ölçülmedi |
| FRIDAY Python | 0 | 0 | ~0,3-0,5 GB |
| **ask_coder (qwen2.5-coder 4,7 GB)** | 5,2 + 4,7 > 8 GB. Beyni VRAM'den atar, P2-GUARD STT'yi CPU'ya alır. | aynı | — |

Kural: GPU STT ancak ölçülen tepe değer + 300 MB serbest varsa açılır (voice P2-SELECT).

### B) llama.cpp Qwen3.6-35B-A3B IQ3_XXS
| Bileşen | VRAM | RAM |
|---|---|---|
| llama-server (`--n-cpu-moe 23`, -c 8192, -cram 512) | ~7,1 GB | ~7 GB (CPU'daki uzmanlar) + ≤512 MiB prompt cache |
| Serbest kalan | **~0,7-1 GB** | 16 GB'ın ~8-9 GB'ı dolu, Windows ve tarayıcı eklenince sıkışık |
| STT | small-gpu ancak ölçümle. Pratikte **small-cpu**. Turbo: hayır. | small-cpu 0,4-0,6 GB |
| TTS, VAD | 0 | aynı |
| Kural | Ollama modeli kapalı olmalı (eval preflight bunu zorlar). ask_coder bu modda gizli (prompt-tools STEP 3). | Turbo'nun 1,6 GB'lık geçici yüklemesi pagefile'a taşar. |

---

## 4) Bitti tanımı ve ölçüm

**Genel kural:** Her dalga sonunda şunlar koşulur:
- unit testler,
- `eval run.py --repeat 3 --seed 1`,
- baseline.json ile karşılaştırma.

1 vakalık fark yok sayılır. Testler gerçek `memory.db`'ye, pencerelere ve Spotify'a dokunmaz (FRIDAY_DB kopyası, FRIDAY_SAFE, BaseException korumaları). Ana metrik `prompt_ms` / TTFT'dir. `prompt_eval_count`'un önbellekteki tokenları sayıp saymadığı henüz doğrulanmadı.

| Track | Bitti sayılır, eğer… | Nasıl ölçülür |
|---|---|---|
| eval | Unit testler geçer. İki backend için baseline var. 0 yan etki. memory.db'ye 0 eval satırı yazılmış. | `-m unittest discover -s eval`, `run.py --baseline` |
| prompt-tools | `--offline` assert'leri geçer. Araç doğruluğu (temp 0) ≥ baseline. Türkçe ve Efendim oranı baseline aralığında. 0 `[Şu an` yankısı. Araçlı turdan sonraki ilk istekte `prompt_ms` belirgin düşer. Taşma senaryosu cevap verir. llamacpp'de ikinci oturum 2046 token baştan işlemez. | `measure_prompt.py --live --compare`, server.log `f_keep` |
| voice | `test_voice` #1-#9 geçer. GPU kademesinde WER ≤ CPU baseline. Konuşma bitişinden metne süre ~0,4 sn kısalır. Esc ≤0,2 sn'de susturur. Enter düşünmeyi ≤0,5 sn'de keser. GPU STT açıkken `/api/ps` size_vram==size ve eval tok/s düşüşü %10'dan az. | `voice_bench.py stt`, tur başı gecikme logu |
| agentic | `test_agentic` geçer. claims_probe B5 kapısı: 21 etiketli satırın hepsi yakalanır, 0 yanlış pozitif. Eval'da doğrulanmamış iddia oranı eylem turlarının <%3'ü. "ses kısılmadı" tuşa basmaz. llamacpp'de dürtme turlarında f_keep >0,95. | eval agentic vakaları, guard log satırları, server.log |
| memory | `test_memory` geçer. Recall regex'i 12/12 eşleşir, 0/11 yanlış eşleşme. "selam" / "saat kaç" A/B'sinde kendiliğinden geçmiş konuşma anılmaz. Row-209/210 senaryosunda kontrol devreye girer. | unit test, eval sohbet vakaları |
| learning | Ollama server.log'da `K (q8_0)` ve ~612 MiB görünür. `ollama ps` oturum boyunca "Forever", çıkışta boş. 10 dk boşta kaldıktan sonra load_duration <100 ms. 1. turun prompt süresi <150 ms. `düzeltmeler` 55/83/126/183/203/231 satırlarını listeler. | `FRIDAY_DEBUG=1` STATS, `test_learning` |

---

## 5) Dürüst sınırlar: bu donanımda ulaşılamayanlar

- **Tek GPU'da her şey birden yok.** llama.cpp 35B ile GPU STT (özellikle turbo) aynı anda çalışmaz, çünkü geriye ~1 GB kalıyor. qwen3:8b ile turbo ancak q8_0 KV ile ve ölçüm izin verirse olur. ask_coder her çağrıda beyni VRAM'den atar.
- **Bağlam dar.** 8k bağlamda sabit prompt ~2,7-3,1k token kaplıyor. Geçmişe ~4,4k token kalıyor. Uzun araştırma oturumları sıkıştırılacak. 16k bağlam qwen3:8b'de +0,6-1,1 GB KV demek ve STT ile yarışır.
- **Gecikmenin bir alt sınırı var.** En iyi durumda (GPU STT) konuşma bitişinden ilk sese ~1,5-2 sn (tahmin). CPU STT ile ~3,5-4 sn.
- **Kurallar %100 uygulanmıyor.** Efendim uyumu qwen3:8b'de 15/20, Qwen3.6'da ~8/20. Loglanan 4 gerçek hatanın hepsini SYSTEM zaten yasaklıyordu. Kalıcı çözüm prompt metni değil, kod ve eval vakası. Regex tabanlı iddia kontrolü de yeni ifadeleri kaçırabilir.
- **Sözle araya girme yok.** Tuşsuz, sesle kesmek için yankı engelleme (AEC) gerekir; ertelendi. Hazır "hey friday" modeli yok. hey_jarvis veya İngilizce KWS kullanılacak, Türk aksanında tutma oranı belirsiz.
- **Ses kalitesi ve STT.** Piper Türkçe sınırlı. Daha iyi TTS'ler (FreyaTTS) CPU'da gerçek zamandan yavaş (RTF 1-2). Müzik çalarken (şarkı sözü varsa) VAD konuşmayı ayırt edemez.
- **Kendi kendine öğrenme (LoRA) gerçekçi değil.** 300 puanlanmış tur gerekiyor, bugünkü hızla (4 günde 2 "+") ulaşılmaz. 8 GB'ta 8B QLoRA ayrıca WSL ve ~10 GB indirme ister.
- **RAM sıkışık.** 16 GB'ın ~7 GB'ını llama.cpp alıyor. Ölçüm anında serbest RAM 1 GB civarındaydı, yani pagefile ve yavaş yükleme beklenmeli.
- **Ne gerekir:**
  - ≥16 GB VRAM'li bir GPU: 35B tamamen GPU'da + turbo STT + 16k bağlam.
  - 32 GB RAM.
  - Sesle araya girme için AEC destekli bir mikrofon dizisi veya kulaklık.