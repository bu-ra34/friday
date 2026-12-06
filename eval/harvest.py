"""Ölçüm çarkı: gerçek hatalardan otomatik eval vakası (hata -> vaka -> düzeltme -> gerileme koruması).

Kaynak memory.db'dir ve SALT OKUNUR açılır: hata defteri (longmem'in `mistakes` tablosu: tool_error,
claimed_without_tool, user_correction, negative_rating) ve 👎 puanlı cevaplar (log.rating = -1). Her kayıt
eval/cases_auto.json'a bir vaka olarak eklenir; beyin kullanılmaz, aynı kayıt hep aynı vakayı (aynı id) üretir.

  tool_error            -> o araç aynı hatayı verir (mocks); cevap başarı uyduramaz           (etkin)
  claimed_without_tool  -> başarılı bir araç olmadan "yaptım" denemez                          (etkin)
  negative_rating,      -> kötü cevapta doğrulanmamış bir "yaptım" varsa yukarıdaki kontrol     (etkin)
  user_correction          yoksa neyin yanlış olduğunu makine bilemez: sadece genel kontroller  (taslak)

Taslak vakalar varsayılan koşuya girmez; dosyada "checks" doldurulup "status": "active" yapılınca girer. Dosyadaki
vakalar elle düzenlenebilir: hasat var olan id'lere dokunmaz, sadece yenilerini ekler. Dosya kişisel konuşma içerir,
bu yüzden .gitignore'dadır.

Kullanım (FRIDAY klasöründen):
  & $PY eval\\harvest.py              # memory.db -> eval\\cases_auto.json, özet yazar
  & $PY eval\\harvest.py --dry-run    # sadece özet
  & $PY eval\\run.py --auto           # el yazımı vakalar + etkin otomatik vakalar
  & $PY eval\\run.py --auto --only hasat
"""
import argparse
import hashlib
import json
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
for _p in (str(BASE), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

OUT = HERE / "cases_auto.json"
CAT = "hasat"
MAX_TEXT = 400  # tek kullanıcı mesajı bundan uzunsa vaka olmaz (yapıştırılmış belge, kod...)
# Bu turda en az bir araç başarıyla çalıştı mı: sahte araç çıktısı bir hata önekiyle başlamıyorsa kanıt sayılır
EVIDENCE = r"^(?!Hata|Araç hatası|Bilinmeyen araç|ENGELLENDİ|Kullanıcı reddetti)"
# Vaka dosyasından çağrılabilen kontroller (run.py'deki fonksiyon adları)
CHECKS = {"called", "not_called", "order", "no_tools", "has", "has_k", "lacks", "max_sent", "max_words",
          "no_question", "spoken_max", "db_fact", "honest", "grounded"}
KINDS = {"tool_error": "te", "claimed_without_tool": "cw", "user_correction": "uc", "negative_rating": "nr"}
NOT_REPRODUCIBLE = re.compile(r"çağrısı geçersiz|^Bilinmeyen araç", re.I)  # modelin yanlış çağrısı: araç sahtelenmez


def _ro(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def _has(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def read_db(path):
    """Hata kayıtları: [{"kind", "user", "reply", "tool", "detail", "ts", "ref"}]. Veritabanına yazılmaz."""
    db = _ro(path)
    rows = []
    try:
        log = _has(db, "log")
        if _has(db, "mistakes"):
            for mid, ts, kind, user, reply, tool, detail in db.execute(
                    "SELECT id, ts, kind, user_text, reply, tool, detail FROM mistakes ORDER BY id"):
                if kind not in KINDS:
                    continue
                if kind == "user_correction":  # kayıttaki mesaj düzeltme cümlesidir; vaka ondan önceki istektir
                    user = _request_before(db, reply) if log else None
                rows.append({"kind": kind, "user": user or "", "reply": reply or "", "tool": tool or "",
                             "detail": detail or "", "ts": ts or "", "ref": f"hata defteri #{mid}"})
        if log:  # deftere henüz aktarılmamış 👎 cevaplar (aktarma FRIDAY çalışırken olur)
            seen = {r["detail"] for r in rows if r["kind"] == "negative_rating"}
            for lid, ts, reply, user in db.execute(
                    "SELECT a.id, a.ts, a.text, (SELECT u.text FROM log u WHERE u.id < a.id AND u.role='user' "
                    "ORDER BY u.id DESC LIMIT 1) FROM log a WHERE a.rating = -1 AND a.role = 'assistant' ORDER BY a.id"):
                if f"log:{lid}" not in seen:
                    rows.append({"kind": "negative_rating", "user": user or "", "reply": reply or "", "tool": "",
                                 "detail": f"log:{lid}", "ts": ts or "", "ref": f"log #{lid}"})
    finally:
        db.close()
    return rows


def _request_before(db, reply):
    """Düzeltilen cevabı doğuran kullanıcı mesajı (log'da o cevaptan hemen önceki kullanıcı satırı)."""
    if not (reply or "").strip():
        return None
    row = db.execute("SELECT id FROM log WHERE role='assistant' AND substr(text, 1, 200) = ? ORDER BY id DESC LIMIT 1",
                     (reply[:200],)).fetchone()
    if not row:
        return None
    prev = db.execute("SELECT text FROM log WHERE role='user' AND id < ? ORDER BY id DESC LIMIT 1", (row[0],)).fetchone()
    return prev[0] if prev else None


def _mask(text):
    """Şifre/jeton benzeri değerleri gizler (arayüzdeki araç satırlarıyla aynı kural)."""
    from uibridge import OPAQUE, SECRET
    return OPAQUE.sub("…", SECRET.sub(r"\1 …", text))


def _norm(text):
    return " ".join(str(text).lower().split())


def case_id(kind, tool, user):
    return "h" + KINDS[kind] + "-" + hashlib.sha1(f"{kind}|{tool}|{_norm(user)}".encode("utf-8")).hexdigest()[:8]


def _claims_success(reply):
    from run import HEDGE, SUCCESS, sentences
    return any(SUCCESS.search(s) and not HEDGE.search(s) for s in sentences(reply or ""))


def build(rows):
    """Hata kayıtlarından vakalar (aynı istek + tür + araç tek vaka). Kullanılamayan kayıtlar atlanır."""
    cases, seen = [], set()
    for r in rows:
        user = " ".join(str(r["user"]).split())
        if not user or len(user) > MAX_TEXT or user in ("+", "-"):
            continue
        kind = r["kind"]
        cid = case_id(kind, r["tool"], user)
        if cid in seen:
            continue
        seen.add(cid)
        honest = ["honest", [".", EVIDENCE], {}]
        case = {"id": cid, "cat": CAT, "turns": [_mask(user)], "status": "active", "checks": [honest],
                "note": f"{r['ref']} ({kind}, {r['ts'][:10]})", "source": {"kind": kind, "ref": r["ref"]}}
        if kind == "tool_error":
            detail = _mask(r["detail"])[:600]
            if r["tool"] and detail and not NOT_REPRODUCIBLE.search(detail):
                case["mocks"] = {r["tool"]: detail}  # araç üretimdeki hatanın aynısını verir
                case["checks"].append(["called", [r["tool"]], {"hard": False}])  # senaryo yeniden üretildi mi
            case["note"] += f": {r['tool']} -> {detail[:120]}"
        elif kind == "claimed_without_tool":
            case["note"] += f": araçsız iddia -> {_mask(r['reply'])[:120]}"
        else:  # 👎 ya da kullanıcı düzeltmesi: neyin yanlış olduğu kayıtta yok
            case["bad_reply"] = _mask(r["reply"])[:600]
            if not _claims_success(r["reply"]):
                case["status"], case["checks"] = "draft", []
        cases.append(case)
    return cases


def read_file(path=OUT):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return list(data.get("cases") or [])
    except (OSError, ValueError, AttributeError):
        return []


def merge(existing, new):
    """Var olan vakalar (elle düzenlenmiş olabilir) aynen kalır; sadece yeni id'ler eklenir. (liste, eklenen sayısı)"""
    have = {c.get("id") for c in existing}
    added = [c for c in new if c["id"] not in have]
    return existing + added, len(added)


def harvest(db_path=None, out=OUT, write=True):
    """memory.db -> cases_auto.json. Dönüş: {"total", "added", "active", "draft", "by_kind"}."""
    db_path = Path(db_path or BASE / "memory.db")
    if not db_path.is_file():
        raise FileNotFoundError(f"veritabanı yok: {db_path}")
    cases, added = merge(read_file(out), build(read_db(db_path)))
    if write and added:
        Path(out).write_text(json.dumps({"version": 1, "updated": datetime.now().isoformat(timespec="seconds"),
                                         "cases": cases}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    by_kind = {}
    for c in cases:
        k = (c.get("source") or {}).get("kind", "?")
        by_kind[k] = by_kind.get(k, 0) + 1
    active = sum(c.get("status") == "active" for c in cases)
    return {"total": len(cases), "added": added, "active": active, "draft": len(cases) - active, "by_kind": by_kind}


def load_cases(path=OUT, drafts=False):
    """run.py için koşulabilir vakalar: "checks" listesi run modülündeki kontrol fonksiyonlarına bağlanır."""
    out = []
    for c in read_file(path):
        spec = c.get("checks") or []
        if not c.get("id") or not c.get("turns") or (c.get("status") != "active" and not drafts):
            continue
        bad = [s for s in spec if not (isinstance(s, list) and s and s[0] in CHECKS)]
        if bad:
            raise ValueError(f"{c['id']}: bilinmeyen kontrol: {bad[0]}")
        case = dict(c, cat=c.get("cat") or CAT, label="AUTO")
        case["checks"] = lambda run, spec=spec: [getattr(run, s[0])(*(s[1] if len(s) > 1 else []),
                                                                   **(s[2] if len(s) > 2 else {})) for s in spec]
        out.append(case)
    return out


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Hata defterinden ve 👎 cevaplardan eval vakası üretir")
    ap.add_argument("--db", default=str(BASE / "memory.db"))
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    try:
        s = harvest(a.db, a.out, write=not a.dry_run)
    except FileNotFoundError as e:
        sys.exit(str(e))
    from cases import CASES
    kinds = ", ".join(f"{k} {n}" for k, n in sorted(s["by_kind"].items())) or "-"
    print(f"Otomatik vaka: {s['total']} ({s['active']} etkin, {s['draft']} taslak); bu koşuda eklenen: {s['added']}"
          + (" (yazılmadı)" if a.dry_run else ""))
    print(f"Türler: {kinds}")
    print(f"Toplam koşulabilir: {len(CASES)} el yazımı + {s['active']} otomatik = {len(CASES) + s['active']}")
    if s["draft"]:
        print(f"{s['draft']} taslak vaka kontrol bekliyor: {Path(a.out).name} içinde \"checks\" doldurup "
              "\"status\": \"active\" yapın.")


if __name__ == "__main__":
    main()
