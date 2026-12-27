"""Sesli cevabın hızını BU bilgisayarda, kendi mikrofonunla ölçer: söz bitince yazı ne kadar sürede hazır oluyor,
yazıya dökme kaç iş parçacığıyla en hızlı, ilk ses kaç ms'de çıkıyor. FRIDAY kapalıyken çalıştır (bellek ve mikrofon).

    python measure_voice.py                 -> 5 cümle okutur, eski ve yeni dinlemeyi karşılaştırır
    python measure_voice.py --tekrar 2      -> her cümle iki kez

Kayıtlar diske yazılmaz, hiçbir yere gönderilmez.
"""
import argparse
import statistics
import time

LINES = [("Saat kaç?", "kısa komut"),
         ("Yarın hava nasıl olacak?", "tek nefeste"),
         ("Yarın saat dokuzda ... beni uyandır.", "üç nokta yerinde yaklaşık 1 saniye dur"),
         ("Bana ... şey ... kısa bir fıkra anlat.", "düşünür gibi durakla"),
         ("Işığı kapat ve müziği durdur.", "bitirince klavyede bir şeyler yaz")]


def fmt(ms):
    return f"{ms / 1000:.2f} sn".replace(".", ",")


def capture(voice, endpoint, fast):
    """Bir söz: (metin, söz bitişinden yazıya ms, ses)."""
    model, clock = voice._load_whisper(), endpoint.Clock()


    def full(audio, heard):
        quick = endpoint.instant(heard)
        if fast and quick:
            return quick
        segs, _ = model.transcribe(audio.astype("float32") / 32768, language="tr", vad_filter=True,
                                   initial_prompt=voice.HINT, condition_on_previous_text=False)
        return " ".join(s.text.strip() for s in segs)
    ahead = endpoint.Ahead(full, quick=(lambda a: voice._transcribe(voice._tiny, a, None)) if fast else None)
    voice.FAST_END = fast
    got = voice.record(ahead=ahead if fast else None, clock=clock)
    if got is None:
        return "(ses duyulmadı)", None, None
    text = ahead.result(got)[1]
    return text, clock.ms(), got


def threads_table(audio, voice):
    """Aynı kaydı farklı iş parçacığı sayılarıyla yazar: en hızlısı FRIDAY_STT_THREADS için öneri."""
    import os
    from faster_whisper import WhisperModel
    try:
        import psutil
        cores = psutil.cpu_count(logical=False) or 4
    except Exception:
        cores = max(1, (os.cpu_count() or 8) // 2)
    rows = []
    voice._whisper = None  # bellek: aynı anda tek model
    for n in sorted({4, 6, 8, cores} & set(range(1, cores + 1)) | {4}):
        model = WhisperModel(voice.WHISPER_MODEL, device="cpu", compute_type="int8", cpu_threads=n)
        times = []
        for _ in range(4):
            t = time.monotonic()
            voice._transcribe(model, audio, voice.HINT, beam=5)
            times.append((time.monotonic() - t) * 1000)
        rows.append((n, statistics.median(times[1:])))  # ilki ısınma
        del model
    return cores, rows


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tekrar", type=int, default=1)
    args = ap.parse_args()
    import endpoint
    import voice
    print("Modeller yükleniyor...")
    voice.warm_up()
    voice.load_tiny()
    print("Konuşma algılayıcı (VAD):", "var" if endpoint._vad else "YOK (ses yüksekliğine bakılacak)")
    done, last = {True: [], False: []}, None
    for line, how in LINES * args.tekrar:
        for fast in (False, True):
            input(f"\nEnter'a bas ve söyle ({'yeni' if fast else 'eski'} dinleme; {how}): «{line}»")
            text, ms, audio = capture(voice, endpoint, fast)
            print(f"  yazılan: {text}" + (f"   [{fmt(ms)}]" if ms else ""))
            if ms:
                done[fast].append(ms)
                last = audio
    print("\nSözün bitişinden yazının hazır olmasına:")
    for fast in (False, True):
        if done[fast]:
            print(f"  {'yeni' if fast else 'eski'}: medyan {fmt(statistics.median(done[fast]))}, "
                  f"en uzun {fmt(max(done[fast]))} ({len(done[fast])} söz)")
    t = time.monotonic()
    voice._synth("Efendim, saat on ikiye çeyrek var.")
    print(f"Kısa bir cevabın sese çevrilmesi: {fmt((time.monotonic() - t) * 1000)}")
    if last is not None:
        cores, rows = threads_table(last, voice)
        print(f"\nYazıya dökme, iş parçacığı sayısına göre ({cores} fiziksel çekirdek):")
        for n, ms in rows:
            print(f"  {n}: {fmt(ms)}")
        best = min(rows, key=lambda r: r[1])
        base = dict(rows)[4]
        if best[0] != 4 and best[1] < base * 0.9:
            print(f"Öneri: FRIDAY_STT_THREADS={best[0]} (varsayılandan %{100 * (1 - best[1] / base):.0f} hızlı, metin aynı)")
        else:
            print("Öneri: iş parçacığı ayarını değiştirme, varsayılan zaten en iyisi.")


if __name__ == "__main__":
    main()
