#!/data/data/com.termux/files/usr/bin/bash
# FRIDAY beyni: llama-server'ı bu telefonda, çekirdek yapısını kendisi algılayarak uygun ayarlarla başlatır.
#   sh brain.sh         -> başlat (arka planda), /health "ok" olunca "Beyin hazır"
#   sh brain.sh stop    -> durdur
#   sh brain.sh bench   -> hız ölçümü: istem işleme (pp) ve üretim (tg) tok/s
# Ayarlar ortam değişkeniyle değişir: MODEL CTX THREADS MASK PORT FA KV BATCH DRAFT DRAFT_MAX EXTRA  (ör. CTX=4096 sh brain.sh)
# Örnek cihaz ölçümleri ve gerekçeler: BENCH.md (sonuçlar cihaza göre değişir)
[ -z "$BASH_VERSION" ] && exec bash "$0" "$@"   # `sh brain.sh` ile çağrılsa da bash'te çalış
set -u

if [ -z "${MODEL:-}" ]; then  # IQ4_NL sığmıyor: yeniden paketleme ~4.4 GB anonim bellek ister, 1-2.5 GB'ı swap'e düştü
    MODEL=$HOME/models/Qwen3-8B-Q3_K_M.gguf
    [ -f "$MODEL" ] || MODEL=$HOME/models/Qwen3-8B-IQ4_NL.gguf
fi
# Kaynaktan derlenen llama.cpp (armv8.2-a+dotprod+fp16) paketteki genel derlemeden çok daha hızlı; varsa onu kullan
OPT=$HOME/llama.cpp/build/bin
if [ -x "$OPT/llama-server" ]; then BIN=$OPT/llama-server; else BIN=llama-server; fi
if [ -x "$OPT/llama-bench" ]; then BENCH=$OPT/llama-bench; else BENCH=llama-bench; fi
CTX=${CTX:-6144}            # f16 KV ile ~0.9 GB; az RAM'li telefonda CTX=4096 deneyin
# Büyük çekirdekleri algıla: en yavaş kümeden hızlı olan çekirdekler (hepsi eşitse hepsi). Küçük çekirdekler
# karışınca tüm iş parçacıkları en yavaşı bekler; bu yüzden yalnız büyükler kullanılır.
big_cores() {
    local f c min=0 n=0 mask=0
    for f in /sys/devices/system/cpu/cpu[0-9]*/cpufreq/cpuinfo_max_freq; do
        [ -r "$f" ] || continue; c=$(cat "$f"); { [ $min = 0 ] || [ "$c" -lt $min ]; } && min=$c
    done
    for f in /sys/devices/system/cpu/cpu[0-9]*/cpufreq/cpuinfo_max_freq; do
        [ -r "$f" ] || continue
        i=${f#/sys/devices/system/cpu/cpu}; i=${i%%/*}
        if [ "$(cat "$f")" -gt $min ]; then mask=$((mask | (1 << i))); n=$((n + 1)); fi
    done
    if [ $n = 0 ]; then n=$(nproc 2>/dev/null || echo 4); mask=$(( (1 << n) - 1 )); fi
    printf '%s %X\n' "$n" "$mask"
}
read -r _BIGN _BIGMASK <<<"$(big_cores)"
THREADS=${THREADS:-$_BIGN}
MASK=${MASK:-$_BIGMASK}
PORT=${PORT:-8080}
# flash-attn örnek ARM CPU'da üretimi yavaşlattı (Q3_K_M ölçüm: tg 3.28 -> 2.29 tok/s), bu yüzden varsayılan kapalı.
# KV nicemleme (q8_0) flash-attn ister: FA=on KV=q8_0 CTX=8192 ile RAM kazanılır, hız kaybedilir.
FA=${FA:-off}
KV=${KV:-q8_0}              # sadece FA=on iken uygulanır
BATCH=${BATCH:-512}
# Taslak model (spekülatif çözümleme) sadece elle: DRAFT=$HOME/models/Qwen3-0.6B-Q8_0.gguf sh brain.sh
# Örnek telefonda YAVAŞLATTI (üretim 2.24 -> 1.17 tok/s, kabul %31) ve ~1 GB ek RAM ister; dosya olsa da kendiliğinden açılmaz.
DRAFT=${DRAFT:-}
DRAFT_MAX=${DRAFT_MAX:-4}
EXTRA=${EXTRA:-}
DIR=$HOME/friday
LOG=$DIR/brain.log
PIDF=$DIR/brain.pid
URL=http://127.0.0.1:$PORT
mkdir -p "$DIR"

http_get() {  # $1 = yol; gövdeyi yazar, hata durumunda boş
    if command -v curl >/dev/null 2>&1; then curl -s -m 5 "$URL$1"
    else python3 -c "import sys,urllib.request as u
try: print(u.urlopen(sys.argv[1], timeout=5).read().decode())
except Exception: pass" "$URL$1"; fi
}
healthy() { http_get /health | grep -q '"ok"'; }

stop() {
    [ -f "$PIDF" ] && kill "$(cat "$PIDF")" 2>/dev/null
    pkill -f llama-server 2>/dev/null
    rm -f "$PIDF"
    command -v termux-wake-unlock >/dev/null && termux-wake-unlock
    echo "Beyin durduruldu."
}

start() {
    if healthy; then echo "Beyin zaten çalışıyor ($URL)."; return 0; fi
    command -v "$BIN" >/dev/null || { echo "llama-server yok: pkg install llama-cpp"; exit 1; }
    [ -f "$MODEL" ] || { echo "Model yok: $MODEL"; exit 1; }
    HELP=$("$BIN" --help 2>&1)
    has_flag() { grep -q -- "$1\b" <<<"$HELP"; }   # bu sürümün desteklemediği bayrağı hiç verme

    ARGS=(-m "$MODEL" --host 127.0.0.1 --port "$PORT" -c "$CTX" -np 1 --jinja
          --threads "$THREADS" --threads-batch "$THREADS" -b "$BATCH" -ub "$BATCH")
    has_flag --cpu-mask && ARGS+=(--cpu-mask "$MASK")
    has_flag --cpu-strict && ARGS+=(--cpu-strict 1)
    has_flag --cpu-mask-batch && ARGS+=(--cpu-mask-batch "$MASK")
    has_flag --cpu-strict-batch && ARGS+=(--cpu-strict-batch 1)
    has_flag --cache-reuse && ARGS+=(--cache-reuse 256)
    FAON=0
    if grep -qE -- '--flash-attn.*(on\|off|\[on)' <<<"$HELP"; then                  # yeni sürüm: on|off|auto
        ARGS+=(-fa "$FA"); [ "$FA" = on ] && FAON=1
    elif [ "$FA" = on ] && has_flag --flash-attn; then ARGS+=(-fa); FAON=1; fi           # eski sürüm: bayrak
    # V önbelleğini nicemlemek flash-attn ister; FA kapalıyken f16 kalır
    if [ "$KV" != f16 ] && [ $FAON = 1 ] && has_flag --cache-type-k; then ARGS+=(-ctk "$KV" -ctv "$KV"); fi
    if [ -n "$DRAFT" ]; then
        [ -f "$DRAFT" ] || { echo "Taslak model yok: $DRAFT"; exit 1; }
        if has_flag --spec-draft-model; then                                               # yeni sürüm
            ARGS+=(-md "$DRAFT" --spec-draft-n-max "$DRAFT_MAX" -td "$THREADS" -tbd "$THREADS")
            has_flag --spec-type && ARGS+=(--spec-type draft-simple)
            has_flag --spec-draft-cpu-mask && ARGS+=(-Cd "$MASK" --cpu-strict-draft 1)
        elif has_flag --model-draft; then ARGS+=(-md "$DRAFT" --draft-max "$DRAFT_MAX" -td "$THREADS"); fi  # eski sürüm
    fi
    # mmap AÇIK (bilerek --no-mmap yok): model sayfaları dosyaya dayalı "temiz" bellek olur, Android sıkışınca
    # süreci öldürmek yerine o sayfaları bırakabilir; --no-mmap 4.8 GB anonim bellek ister ve lmkd'nin kurbanı olur.
    # IQ4_NL ağırlıkları dotprod'lu ARM'da yüklemede otomatik yeniden paketlenir (CPU_REPACK), ayrıca ayar gerekmez.
    # --mlock root'suz çalışmaz, verilmez.
    # shellcheck disable=SC2206
    ARGS+=($EXTRA)

    command -v termux-wake-lock >/dev/null && termux-wake-lock   # arka planda CPU kısılmasın
    echo "$BIN ${ARGS[*]}" >"$LOG"
    nohup "$BIN" "${ARGS[@]}" >>"$LOG" 2>&1 &
    echo $! >"$PIDF"
    echo "Beyin yükleniyor (log: $LOG)..."
    for _ in $(seq 120); do
        if healthy; then echo "Beyin hazır"; return 0; fi
        if ! kill -0 "$(cat "$PIDF")" 2>/dev/null; then echo "llama-server kapandı:"; tail -n 20 "$LOG"; exit 1; fi
        sleep 1
    done
    echo "120 sn içinde hazır olmadı; log:"; tail -n 20 "$LOG"; exit 1
}

bench() {
    # Sunucu açıksa onu ölç (gerçek ayarlar; llama-bench ikinci kez model yükler, bu RAM'e sığmaz)
    if healthy; then
        python3 - "$URL" <<'PY'
import json, sys, urllib.request as u
url = sys.argv[1]
def post(path, body):
    r = u.Request(url + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.loads(u.urlopen(r, timeout=600).read())
para = ("Efendim, bugün hava güzel olduğu için sahilde uzun bir yürüyüş yaptık ve akşam yemeğinde balık yedik. "
        "Ardından kitap okuyup erkenden uyuduk; yarın yine yoğun bir iş günü bizi bekliyor. ")
text, n = para, 0
while n < 1500:
    text += para
    n = len(post("/tokenize", {"content": text})["tokens"])
r = post("/completion", {"prompt": text + "\nBu metni tek cümleyle özetle:", "n_predict": 128,
                         "cache_prompt": False, "temperature": 0, "ignore_eos": True})
t = r["timings"]
print(f"istem: {t['prompt_n']} token, {t['prompt_per_second']:.1f} tok/s")
print(f"üretim: {t['predicted_n']} token, {t['predicted_per_second']:.2f} tok/s")
PY
    elif command -v "$BENCH" >/dev/null; then
        BH=$("$BENCH" --help 2>&1)
        B=(-m "$MODEL" -t "$THREADS" -p 1536 -n 128 -b "$BATCH" -ub "$BATCH")
        grep -q -- '--cpu-mask' <<<"$BH" && B+=(--cpu-mask "$MASK")
        grep -q -- '--cpu-strict' <<<"$BH" && B+=(--cpu-strict 1)
        grep -q -- '--flash-attn' <<<"$BH" && B+=(-fa "$FA")
        "$BENCH" "${B[@]}"
    else
        echo "Önce beyni başlatın (sh brain.sh), sonra: sh brain.sh bench"; exit 1
    fi
}

case "${1:-start}" in
    start) start ;;
    stop) stop ;;
    bench) bench ;;
    *) echo "Kullanım: sh brain.sh [start|stop|bench]"; exit 1 ;;
esac
