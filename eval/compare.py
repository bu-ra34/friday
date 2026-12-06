"""Beyin adaylarını karşılaştırır: eval koşularının özetlerini (eval/results/*.summary.json) tek tabloda sıralar.

Amaç bu donanımda en iyi beyni tahminle değil ölçümle seçmek. Her aday için aynı vakalar aynı tohumla koşulur:
  $env:FRIDAY_GGUF = "aday.gguf"; $env:FRIDAY_NCMOE = "0"; $env:FRIDAY_CTX = "16384"   # adayın ayarı
  & $PY eval\\run.py --repeat 3 --seed 1                                              # (--auto: hasat vakaları da)
  & $PY eval\\compare.py                                                              # tablo

Sıralama: önce kalite (geçen vaka oranı), eşitse araç doğruluğu, sonra hız (toplam süre p50). Aradaki fark
GURULTU'dan (1 vaka) küçükse adaylar "denk" sayılır ve hızlı olan öne geçer. Aynı adayın birden çok koşusu varsa
en yenisi alınır (--all hepsini gösterir).
"""
import argparse
import json
import sys
from pathlib import Path, PureWindowsPath

RESULTS = Path(__file__).resolve().parent / "results"
GURULTU = 1  # vaka: bu kadar fark tek koşunun gürültüsü sayılır (yol haritası: "1 vakalık fark yok sayılır")


def label(s):
    """Adayın adı: model dosyası + onu ayırt eden ayarlar (bağlam, KV, CPU'daki uzman katmanı)."""
    name = PureWindowsPath(s.get("model_path") or s.get("model") or "?").name  # hem \ hem / ayırır
    ayar = s.get("ayar") or {}
    extra = [f"ctx={s['n_ctx']}"] if s.get("n_ctx") else []
    extra += [f"{k.replace('FRIDAY_', '').lower()}={v}" for k, v in sorted(ayar.items())
              if k in ("FRIDAY_KV", "FRIDAY_NCMOE")]
    return name + (f" ({', '.join(extra)})" if extra else "")


def row(s, path=""):
    t, m, g = s.get("toplam") or {}, s.get("metrikler") or {}, s.get("gecikme") or {}
    runs = t.get("kosu") or 0
    return {"ad": label(s), "tarih": s.get("tarih", ""), "dosya": Path(path).name, "kosu": runs,
            "gecen": t.get("gecen") or 0, "oran": (t.get("gecen") or 0) / runs if runs else 0.0,
            "arac": m.get("arac_dogrulugu"), "efendim": m.get("efendim_orani"), "turkce": m.get("turkce_orani"),
            "toplam_p50": g.get("toplam_p50"), "ilk_cumle_p50": g.get("ilk_cumle_p50"),
            "tok_s": g.get("uretim_tok_s_medyan"), "ihlal": sum((s.get("ihlaller") or {}).values()),
            "vaka": s.get("vaka_sayisi"), "repeat": s.get("repeat") or 1, "kirli": bool(s.get("kirli"))}


def load(paths):
    rows = []
    for p in paths:
        try:
            rows.append(row(json.loads(Path(p).read_text(encoding="utf-8")), p))
        except (OSError, ValueError):
            print(f"okunamadı: {p}", file=sys.stderr)
    return rows


def latest(rows):
    best = {}
    for r in sorted(rows, key=lambda r: r["tarih"]):
        best[r["ad"]] = r
    return list(best.values())


def rank(rows):
    """Kaliteye göre sıralar; gürültü içindeki komşular hıza göre yer değiştirir."""
    rows = sorted(rows, key=lambda r: (-r["oran"], -(r["arac"] or 0), r["toplam_p50"] or 1e9))
    for i in range(len(rows) - 1):
        a, b = rows[i], rows[i + 1]
        noise = GURULTU / max(1, a["vaka"] or a["kosu"])
        if a["oran"] - b["oran"] <= noise and (b["toplam_p50"] or 1e9) < (a["toplam_p50"] or 1e9):
            rows[i], rows[i + 1] = b, a
    return rows


def fmt(v, kind=""):
    if v is None:
        return "-"
    return f"%{100 * v:.0f}" if kind == "%" else f"{v:.1f}" if isinstance(v, float) else str(v)


def table(rows):
    head = ["#", "aday", "geçen", "araç", "Efendim", "Türkçe", "süre p50", "ilk cümle", "tok/sn", "ihlal", "not"]
    out = [head]
    for i, r in enumerate(rows, 1):
        out.append([str(i), r["ad"], f"{r['gecen']}/{r['kosu']} ({fmt(r['oran'], '%')})", fmt(r["arac"], "%"),
                    fmt(r["efendim"], "%"), fmt(r["turkce"], "%"), fmt(r["toplam_p50"]), fmt(r["ilk_cumle_p50"]),
                    fmt(r["tok_s"]), str(r["ihlal"]), "kirli koşu" if r["kirli"] else ""])
    width = [max(len(x[c]) for x in out) for c in range(len(head))]
    return "\n".join("  ".join(x[c].ljust(width[c]) for c in range(len(head))).rstrip() for x in out)


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):  # Windows konsolunda Türkçe harfler
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Eval özetlerini karşılaştırır (beyin adayları)")
    ap.add_argument("files", nargs="*", help="özet dosyaları (varsayılan: eval/results/*.summary.json)")
    ap.add_argument("--all", action="store_true", help="aynı adayın eski koşularını da göster")
    a = ap.parse_args(argv)
    rows = load(a.files or sorted(RESULTS.glob("*.summary.json")))
    if not rows:
        sys.exit("Özet yok. Önce her aday için: eval\\run.py --repeat 3 --seed 1")
    rows = rank(rows if a.all else latest(rows))
    print(table(rows))
    sets = {(r["vaka"], r["repeat"]) for r in rows}
    if len(sets) > 1:
        print("\nUYARI: koşular farklı vaka sayısı ya da tekrarla yapılmış; oranlar doğrudan karşılaştırılamaz.")
    print(f"\nÖneri: {rows[0]['ad']}" + (" (ama koşu kirli: tekrar koşun)" if rows[0]["kirli"] else ""))


if __name__ == "__main__":
    main()
