"""Kendini geliştirme döngüsü: 👎 (-1) puanlı cevapları inceler, sebebini ve düzeltme önerilerini rapora yazar.

Hiçbir şeyi kendisi uygulamaz. Rapor docs/gelisim/ klasörüne yazılır; öneriler insan onayı ve eval (eval/run.py)
karşılaştırmasından geçmeden koda girmez. Haftada bir, yeterince yeni 👎 birikince arka planda kendiliğinden çalışır.
"""
import contextlib
import json
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).parent
DB_PATH = os.environ.get("FRIDAY_DB", BASE / "memory.db")
OUT = BASE / "docs" / "gelisim"
STATE = OUT / "durum.json"
MIN_NEW, EVERY_DAYS = 3, 7


def _since():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))["last_id"]
    except (OSError, ValueError, KeyError):
        return 0


def _bad_pairs(since_id):
    with contextlib.closing(sqlite3.connect(DB_PATH)) as db:
        try:
            return db.execute(
                "SELECT a.id, a.ts, u.text, a.text FROM log a JOIN log u ON u.id = a.id - 1 "
                "WHERE a.rating = -1 AND a.role = 'assistant' AND a.id > ? ORDER BY a.id",
                (since_id,),
            ).fetchall()
        except sqlite3.OperationalError:
            return []


def due():
    """Otomatik çalışma zamanı geldi mi: son rapordan bu yana EVERY_DAYS gün geçti ve en az MIN_NEW yeni 👎 var."""
    try:
        last = datetime.fromisoformat(json.loads(STATE.read_text(encoding="utf-8"))["ts"])
    except (OSError, ValueError, KeyError):
        last = datetime.min
    return datetime.now() - last >= timedelta(days=EVERY_DAYS) and len(_bad_pairs(_since())) >= MIN_NEW


def review(chat, model, source_file):
    """chat(model, messages) -> {"content": ...}. Rapor dosyasının yolunu ve kısa özeti döndürür."""
    pairs = _bad_pairs(_since())
    if not pairs:
        return None, "İncelenecek yeni 👎 cevap yok."
    cases = "\n\n".join(
        f"### #{i} ({(ts or '')[:16]})\nKullanıcı: {u or ''}\nFRIDAY: {(a or '')[:1500]}"
        for i, ts, u, a in pairs[-25:]
    )
    prompt = (f"Sen FRIDAY'sin. Kullanıcı aşağıdaki cevaplarını beğenmedi (👎). Kaynak kodun: {source_file}.\n"
              "Her vaka için: (1) cevabın neden kötü olduğu, (2) kök sebep: talimat mı, eksik araç mı, kod hatası mı, "
              "model sınırı mı, (3) somut düzeltme önerisi (hangi dosya/kural, ne değişmeli). Sonra ortak kalıpları "
              "çıkar ve en etkili 3 düzeltmeyi öncelik sırasıyla yaz. Ayrıca her biri için eval/cases.py'ye eklenebilecek "
              "bir test vakası öner. Uydurma: emin olmadığın yerde 'emin değilim' de. Türkçe, Markdown.\n\n" + cases)
    text = chat(model, [{"role": "user", "content": prompt}])["content"]
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{datetime.now():%Y-%m-%d_%H%M}.md"
    path.write_text(f"# FRIDAY gelişim raporu — {datetime.now():%d.%m.%Y %H:%M}\n\n"
                    f"İncelenen 👎 cevap: {len(pairs)}. Öneriler uygulanmadı; onay + eval gerekir.\n\n{text}\n",
                    encoding="utf-8")
    STATE.write_text(json.dumps({"last_id": pairs[-1][0], "ts": datetime.now().isoformat()}), encoding="utf-8")
    return path, f"{len(pairs)} beğenilmeyen cevabı inceledim, rapor hazır: {path.name}"
