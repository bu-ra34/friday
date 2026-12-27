"""Tur profili: her cevabın aşama aşama süresi (ses tanıma, istem hazırlama, ilk token, üretim, araçlar, ilk ses),
istem önbelleğinden okunan pay, üretim hızı ve bellek. Kayıtlar logs/perf.jsonl'a yazılır (son PERF_KEEP tur).

    python perf.py            -> son turların darboğaz tablosu (Markdown)
    python perf.py --son 20   -> yalnız son 20 tur

Ölçüm hiçbir zaman işi bozmaz: her şey try içinde, hata olursa kayıt atlanır. FRIDAY_PROFIL=0 kapatır
(FRIDAY_PERF 1.0'dan beri performans modunu seçer: ayrı)."""
import json
import os
import statistics
import sys
import threading
import time
from pathlib import Path

# Veritabanının yanında: testler (FRIDAY_DB geçici klasörde) gerçek kaydı kirletmez
LOG = Path(os.environ.get("FRIDAY_DB") or Path(__file__).parent / "memory.db").parent / "logs" / "perf.jsonl"
PERF_KEEP = 500
ON = os.environ.get("FRIDAY_PROFIL", "1") != "0"
STAGES = (  # (anahtar, Türkçe ad): tabloda bu sırayla
    ("hear_ms", "Söz bitişinden yazıya"),
    ("stt_ms", "Ses tanıma"),
    ("prep_ms", "İstem hazırlama"),
    ("ttft_ms", "İlk token"),
    ("gen_ms", "Üretim"),
    ("tools_ms", "Araçlar"),
    ("first_audio_ms", "İlk ses (turun başından)"),
    ("total_ms", "Tur toplamı (ses tanıma hariç)"),
    ("e2e_ms", "Uçtan uca (söz bitişinden)"),
)

_lock = threading.Lock()
_cur = None       # süren tur
_last = None      # biten ama henüz yazılmamış tur (seslendirme sonradan eklenir)
_pending = {}     # tur başlamadan ölçülenler (ses tanıma)
EMIT = None       # arayüze olay yollayan fonksiyon (friday bağlar)


def _now():
    return time.monotonic()


def pre(key, ms):
    """Tur başlamadan önce ölçülen bir aşama (ör. ses tanıma): sıradaki tura eklenir."""
    if ON:
        with _lock:
            _pending[key] = _pending.get(key, 0) + int(ms)


def begin(source="metin", text=""):
    """Yeni tur. Önceki tur (seslendirmesiyle) diske yazılır."""
    global _cur, _last
    if not ON:
        return
    with _lock:
        prev, _last = _last, None
        _cur = {"ts": time.time(), "t0": _now(), "source": source, "chars": len(text or ""), "llm": [], "tools": [],
                **_pending}
        _pending.clear()
    if prev:
        _write(prev)


def llm(t_start, t_first, stats, prep_ms=0):
    """Bir model çağrısı: başlangıç, ilk token anı (yoksa None) ve sunucu istatistikleri (friday.STATS)."""
    if not ON or _cur is None:
        return
    try:
        now = _now()
        st = dict(stats or {})
        rec = {"wall_ms": int(round((now - t_start) * 1000)), "prep_ms": int(prep_ms),
               # metin akmadıysa (yalnız araç çağrısı) ilk token yerine sunucunun istem okuma süresi
               "ttft_ms": int(round((t_first - t_start) * 1000)) if t_first else (
                   int(st["prompt_ms"]) if st.get("prompt_ms") else None),
               "prompt_n": st.get("prompt_n"), "prompt_ms": st.get("prompt_ms"), "cache_n": st.get("cache_n"),
               "predicted_n": st.get("predicted_n"), "predicted_ms": st.get("predicted_ms"),
               "tps": st.get("predicted_per_second")}
        if st.get("draft_n"):
            rec["draft_n"], rec["draft_ok"] = st.get("draft_n"), st.get("draft_n_accepted")
        with _lock:
            if _cur is not None:
                _cur["llm"].append(rec)
    except Exception:
        pass


def tool(name, ms, parallel=False):
    if ON and _cur is not None:
        with _lock:
            if _cur is not None:
                _cur["tools"].append({"name": name, "ms": int(ms), **({"parallel": True} if parallel else {})})


def note(**kv):
    if ON and _cur is not None:
        with _lock:
            if _cur is not None:
                _cur.update(kv)


def first_audio():
    """İlk ses çalmaya başladı: turun başından bu ana kadar geçen süre (yalnız ilk kez)."""
    with _lock:
        rec = _cur if _cur is not None else _last
        if rec is not None and "first_audio_ms" not in rec and _now() - rec["t0"] < 300:
            rec["first_audio_ms"] = int((_now() - rec["t0"]) * 1000)


def tts(ms):
    with _lock:
        rec = _cur if _cur is not None else _last
        if rec is not None:
            rec["tts_ms"] = rec.get("tts_ms", 0) + int(ms)


def end(kind="model"):
    """Turu bitirir, özetini döndürür ve arayüze 'perf' olayı yollar. Kayıt sonraki turda (ya da kapanışta) yazılır."""
    global _cur, _last
    if not ON:
        return None
    with _lock:
        rec, _cur = _cur, None
        if rec is None:
            return None
        rec["kind"] = kind
        rec["total_ms"] = int((_now() - rec["t0"]) * 1000)
        _summarize(rec)
        _last = rec
    try:
        rec["rss_mb"] = _rss_mb()
    except Exception:
        pass
    ev = {"type": "perf", **{k: rec.get(k) for k in ("kind", "total_ms", "ttft_ms", "tps", "cache_pct", "tools_ms",
                                                     "prompt_n", "steps", "stt_ms", "hear_ms") if rec.get(k) is not None}}
    if EMIT is not None:
        try:
            EMIT(ev)
        except Exception:
            pass
    return ev


def instant(ms, kind="anında", source="sahip", text=""):
    """Modelsiz cevap (saat, döviz, hava, namaz...): tek satırlık kayıt ve arayüz olayı."""
    if not ON:
        return None
    begin(source, text)
    with _lock:
        if _cur is not None:
            _cur["t0"] -= ms / 1000
    return end(kind)


def flush():
    """Kapanışta son turu yazar."""
    global _last
    with _lock:
        rec, _last = _last, None
    if rec:
        _write(rec)


def _summarize(rec):
    calls = rec.get("llm") or []
    if calls:
        first = calls[0]
        rec["ttft_ms"] = first.get("ttft_ms")
        rec["prep_ms"] = sum(c.get("prep_ms") or 0 for c in calls)
        gen = [c.get("predicted_ms") for c in calls if c.get("predicted_ms")]
        rec["gen_ms"] = int(sum(gen)) if gen else None
        rec["prompt_n"] = sum(c.get("prompt_n") or 0 for c in calls)
        cached = sum(c.get("cache_n") or 0 for c in calls)
        if rec["prompt_n"] + cached:
            rec["cache_pct"] = round(100 * cached / (rec["prompt_n"] + cached))
        pn = sum(c.get("predicted_n") or 0 for c in calls)
        pm = sum(c.get("predicted_ms") or 0 for c in calls)
        if pn and pm:
            rec["tps"] = round(pn / pm * 1000, 1)
        rec["steps"] = len(calls)
    if rec.get("tools"):
        rec["tools_ms"] = sum(t["ms"] for t in rec["tools"] if not t.get("parallel")) + max(
            [t["ms"] for t in rec["tools"] if t.get("parallel")] or [0])


def _rss_mb():
    import psutil
    return round(psutil.Process().memory_info().rss / 1048576)


def _write(rec):
    try:
        rec = {k: v for k, v in rec.items() if k != "t0"}
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            with open(LOG, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if LOG.stat().st_size > PERF_KEEP * 2500:  # kabaca PERF_KEEP*2 satırı geçince son PERF_KEEP kalır
                lines = LOG.read_text(encoding="utf-8").splitlines()[-PERF_KEEP:]
                LOG.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception:
        pass


def load(path=LOG, last=None):
    try:
        rows = [json.loads(ln) for ln in Path(path).read_text(encoding="utf-8").splitlines() if ln.strip()]
    except (OSError, ValueError):
        return []
    return rows[-last:] if last else rows


def _pct(vals, q):
    vals = sorted(vals)
    if not vals:
        return None
    k = max(0, min(len(vals) - 1, int(round(q * (len(vals) - 1)))))
    return vals[k]


def report(rows):
    """Darboğaz tablosu: her aşamanın medyanı, %95'i ve turun ne kadarını aldığı. Model turları ile modelsiz
    (anında) turlar ayrı sayılır."""
    if not rows:
        return "Henüz ölçülmüş tur yok. FRIDAY ile birkaç mesajlaştıktan sonra tekrar çalıştırın."
    model = [r for r in rows if r.get("kind") == "model"]
    quick = [r for r in rows if r.get("kind") != "model"]
    out = [f"**{len(rows)} tur** ({len(model)} model, {len(quick)} anında)", ""]
    if quick:
        q = [r["total_ms"] for r in quick if r.get("total_ms") is not None]
        out += [f"Anında cevaplar (modelsiz): medyan {statistics.median(q):.0f} ms", ""]
    hear = [r["hear_ms"] for r in rows if r.get("hear_ms")]
    if hear:
        out += [f"Sözün bitişinden yazının hazır olmasına (sesli {len(hear)} tur): medyan "
                f"{_fmt(statistics.median(hear))}, %95 {_fmt(_pct(hear, 0.95))}", ""]
    for r in model:
        if r.get("total_ms") is not None:
            r["e2e_ms"] = r["total_ms"] + (r.get("hear_ms") or r.get("stt_ms") or 0)
    if model:
        tot = statistics.median([r["e2e_ms"] for r in model if r.get("e2e_ms")] or [0]) or 1
        out += ["| Aşama | Tur | Medyan | %95 | Turun payı |", "|---|---:|---:|---:|---:|"]
        worst = None
        for key, label in STAGES:
            vals = [r[key] for r in model if isinstance(r.get(key), (int, float))]
            if not vals:
                continue
            med, p95 = statistics.median(vals), _pct(vals, 0.95)
            # hear_ms ses tanımayı kapsar: iki kez sayılmasın
            summary = key in ("total_ms", "e2e_ms", "first_audio_ms", "hear_ms")
            share = "" if summary else f"%{min(100, 100 * med / tot):.0f}"
            if not summary and (worst is None or med > worst[1]):
                worst = (label, med)
            out.append(f"| {label} | {len(vals)} | {_fmt(med)} | {_fmt(p95)} | {share} |")
        out.append("")
        cache = [r["cache_pct"] for r in model if r.get("cache_pct") is not None]
        tps = [r["tps"] for r in model if r.get("tps")]
        pn = [r["prompt_n"] for r in model if r.get("prompt_n") is not None]
        if cache:
            out.append(f"- İstem önbelleği: okunan istemin medyan %{statistics.median(cache):.0f}'i önbellekten")
        if pn:
            out.append(f"- Baştan okunan istem: medyan {statistics.median(pn):.0f} token, en çok {max(pn)}")
        if tps:
            out.append(f"- Üretim hızı: medyan {statistics.median(tps):.1f} token/sn".replace(".", ","))
        tools = {}
        for r in model:
            for t in r.get("tools") or []:
                tools.setdefault(t["name"], []).append(t["ms"])
        if tools:
            slow = sorted(tools.items(), key=lambda kv: -statistics.median(kv[1]))[:5]
            out.append("- En yavaş araçlar: " + ", ".join(f"{n} {_fmt(statistics.median(v))}" for n, v in slow))
        rss = [r["rss_mb"] for r in rows if r.get("rss_mb")]
        if rss:
            out.append(f"- FRIDAY süreci belleği: {rss[-1]} MB (en çok {max(rss)} MB)")
        ttft = [r["ttft_ms"] for r in model if isinstance(r.get("ttft_ms"), (int, float))]
        if len(ttft) >= 3 and _pct(ttft, 0.95) > max(5000, 3 * statistics.median(ttft)):
            out.append(f"- Takılma: ilk token çoğunlukla {_fmt(statistics.median(ttft))} ama bazı turlarda "
                       f"{_fmt(_pct(ttft, 0.95))}. Bu genelde istem önbelleğinin bozulduğu turlardır (konu değişimi, "
                       f"uyanma); FRIDAY_ROUTE=auto ve önek kaydı bunu hedefler.")
        if worst:
            out += ["", f"**Darboğaz:** {worst[0]} (medyan {_fmt(worst[1])}). {_advice(worst[0], model)}"]
    return "\n".join(out)


def _fmt(ms):
    return f"{ms / 1000:.1f} sn".replace(".", ",") if ms >= 1000 else f"{ms:.0f} ms"


def _advice(stage, rows):
    pn = [r["prompt_n"] for r in rows if r.get("prompt_n") is not None]
    if stage == "İlk token" and pn and statistics.median(pn) > 1500:
        return ("İlk token yavaş ve her turda çok istem baştan okunuyor: FRIDAY_ROUTE=auto ile araç listesini sabit "
                "tutmayı deneyin (python measure_prompt.py --live --speed karşılaştırır).")
    return {
        "İlk token": "İstem zaten önbellekte görünüyor; model yükü yüksek olabilir (RAM, uyku sonrası uyanma).",
        "Üretim": "Cevaplar uzun ya da üretim yavaş: daha kısa cevap (çaba: düşük) ya da FRIDAY_SPEC=ngram denenebilir.",
        "Araçlar": "Bir araç turu uzatıyor: yukarıdaki en yavaş araçlar listesine bakın.",
        "Ses tanıma": "Ses tanıma yavaş: daha küçük bir Whisper modeli denenebilir (FRIDAY_WHISPER=base).",
        "İstem hazırlama": "Geçmiş sığdırma pahalı: çok uzun sohbet; yeni oturum açmak hızlandırır.",
    }.get(stage, "")


if __name__ == "__main__":
    n = None
    if "--son" in sys.argv:
        try:
            n = int(sys.argv[sys.argv.index("--son") + 1])
        except (IndexError, ValueError):
            n = None
    print(report(load(last=n)))
