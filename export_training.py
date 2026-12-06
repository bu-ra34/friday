"""`+` ile puanlanan cevapları LoRA eğitimi için JSONL'e aktarır.

Kullanım: python export_training.py  ->  training.jsonl
Her satır: {"messages": [{"role": "user", ...}, {"role": "assistant", ...}]}
"""
import json
import sqlite3
from pathlib import Path

BASE = Path(__file__).parent
DB = sqlite3.connect(BASE / "memory.db")
MIN_EXAMPLES = 300  # bundan az örnekle eğitim kalıcı bir iyileşme sağlamaz

rows = DB.execute("SELECT id, role, text, rating FROM log ORDER BY id").fetchall()
examples, last_user = [], None
for _, role, text, rating in rows:
    if role == "user":
        last_user = text
    elif role == "assistant" and rating == 1 and last_user:
        examples.append({"messages": [{"role": "user", "content": last_user},
                                      {"role": "assistant", "content": text}]})

out = BASE / "training.jsonl"
out.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in examples), encoding="utf-8")
bad = sum(1 for r in rows if r[3] == -1)
print(f"{len(examples)} iyi örnek ({bad} kötü puanlı cevap hariç tutuldu) -> {out}")
if len(examples) < MIN_EXAMPLES:
    print(f"Eğitim için en az {MIN_EXAMPLES} örnek önerilir; {MIN_EXAMPLES - len(examples)} tane daha '+' gerekiyor.")
