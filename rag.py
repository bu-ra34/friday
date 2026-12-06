"""Yerel anlamsal vektör bilgi bankası (RAG) ve sürükle-bırak belge indeksleme.

%100 yerel ve standart Python kütüphanesiyle çalışır (harici API/model gerektirmez).
Türkçe karakter katlama + kelime + karakter 3/4/5-gram gömme vektörleri (L2 normalize) ile
SQLite (`rag_docs`, `rag_chunks`) üzerinde hibrit anlamsal + sözcük araması yapar.
"""
import array
import contextlib
import hashlib
import math
import os
import re
import sqlite3
import threading
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path

import docs
import skills

BASE = Path(__file__).parent
DB_PATH = os.environ.get("FRIDAY_DB", BASE / "memory.db")
UPLOADS_DIR = BASE / "uploads"

SECTION = "rag"
HINTS = (r"bilgi banka\w*|rag\b|yükle\w*|sözleşme\w*|fiyat liste\w*|ekli dosya|"
         r"belge\w* ara|doküman\w* ara|döküman\w* ara")
GUIDE = ("Yerel RAG bilgi bankası: ekli veya kayıtlı şirket/kişisel belgelerde arama yapmak için "
         "rag_search, yeni metin/belge eklemek için rag_index, listelemek için rag_list kullan.")

VEC_DIM = 256
CHUNK_SIZE = 900
CHUNK_OVERLAP = 150
MAX_FILE_BYTES = 20 * 1024 * 1024
_FOLD = str.maketrans("çğıöşüâîû", "cgiosuaiu")
_INIT_DBS: set[str] = set()
_INIT_LOCK = threading.Lock()


def fold_tr(text: str) -> str:
    """Türkçe-güvenli küçük harf ve aksan katlama."""
    s = unicodedata.normalize("NFC", text or "")
    s = s.replace("İ", "i").replace("I", "ı").casefold().replace("i\u0307", "i")
    s = s.translate(_FOLD)
    return "".join(ch for ch in unicodedata.normalize("NFKD", s) if unicodedata.category(ch) != "Mn")


def _tokens(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", fold_tr(text)) if len(w) >= 2]


def embed_text(text: str, dim: int = VEC_DIM) -> list[float]:
    """Kelime + Türkçe ek-duyarlı karakter n-gram projeksiyonundan L2-normalize yoğun vektör üretir."""
    vec = [0.0] * dim
    toks = _tokens(text)
    if not toks:
        return vec

    def _add(feat: str, weight: float):
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        val = int.from_bytes(digest, "little")
        idx = val % dim
        sign = 1.0 if ((val >> 8) & 1) else -1.0
        vec[idx] += sign * weight

    for tok in toks:
        _add("w:" + tok, 1.5)
        padded = f"<{tok}>"
        for n in (3, 4, 5):
            if len(padded) >= n:
                for i in range(len(padded) - n + 1):
                    _add(f"g{n}:{padded[i:i + n]}", 1.0)

    norm = math.sqrt(sum(x * x for x in vec))
    if norm > 0:
        inv = 1.0 / norm
        vec = [x * inv for x in vec]
    return vec


def _pack(vec: list[float]) -> bytes:
    return array.array("f", vec).tobytes()


def _unpack(blob: bytes) -> list[float]:
    arr = array.array("f")
    arr.frombytes(blob)
    return list(arr)


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def ensure_tables(db: sqlite3.Connection):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS rag_docs (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            source TEXT NOT NULL,
            path TEXT DEFAULT '',
            workspace TEXT NOT NULL DEFAULT 'genel',
            chunk_count INTEGER DEFAULT 0,
            char_count INTEGER DEFAULT 0,
            ts TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS rag_chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_id TEXT NOT NULL,
            chunk_idx INTEGER NOT NULL,
            text TEXT NOT NULL,
            vec BLOB NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_rag_chunks_doc ON rag_chunks(doc_id);
    """)
    cols = {r[1] for r in db.execute("PRAGMA table_info(rag_docs)").fetchall()}
    if "workspace" not in cols:
        db.execute("ALTER TABLE rag_docs ADD COLUMN workspace TEXT NOT NULL DEFAULT 'genel'")
    db.commit()


def _db() -> sqlite3.Connection:
    raw_db = str(DB_PATH)
    if raw_db == ":memory:":
        db = sqlite3.connect(raw_db)
        db.execute("PRAGMA busy_timeout=5000")
        ensure_tables(db)
        return db
    db_file = Path(raw_db).resolve()
    key = str(db_file)
    db = sqlite3.connect(str(db_file))
    db.execute("PRAGMA busy_timeout=5000")
    db.execute("PRAGMA journal_mode=WAL")
    with _INIT_LOCK:
        need_init = (
            key not in _INIT_DBS
            or not db_file.exists()
            or db_file.stat().st_size == 0
            or db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rag_docs'").fetchone() is None
        )
        if need_init:
            ensure_tables(db)
            _INIT_DBS.add(key)
    return db


def chunk_text(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    clean = re.sub(r"\n{3,}", "\n\n", (text or "").replace("\r\n", "\n")).strip()
    if not clean:
        return []
    if len(clean) <= size:
        return [clean]
    out = []
    step = max(100, size - overlap)
    i = 0
    while i < len(clean):
        part = clean[i:i + size].strip()
        if part:
            out.append(part)
        if i + size >= len(clean):
            break
        i += step
    return out


def extract_file_text(path: Path, allow_any_path: bool = False) -> str:
    p = Path(path).resolve()
    if docs._is_secret(p):
        raise ValueError("Bu dosya gizli bilgi (token/anahtar) içeriyor olabilir; okumuyorum.")
    if not allow_any_path and not (docs._under(p, UPLOADS_DIR) or docs._under(p, docs.HOME)):
        raise ValueError("Yalnız kullanıcı klasörleri veya uploads/ içindeki dosyalar indekslenebilir.")
    if not p.is_file():
        raise ValueError(f"Dosya bulunamadı: {p}")
    if p.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"Dosya boyutu çok büyük (en fazla {MAX_FILE_BYTES // (1024 * 1024)} MB): {p.name}")
    ext = p.suffix.lower()
    if ext == ".pdf":
        text, info = docs._pdf(p, "")
        if text is None:
            raise ValueError(str(info))
        return text
    if ext == ".docx":
        return docs._docx(p)
    if ext == ".xlsx":
        return docs._xlsx(p)
    if ext == ".csv":
        return docs._csv(p)
    if ext in docs.TEXT_EXT or ext in {".tsv", ".yaml", ".yml", ".xml"}:
        return docs._text(p)
    raise ValueError(f"Desteklenmeyen dosya türü: {ext or p.name}")


def _norm_ws(workspace: str, for_filter: bool = False) -> str:
    raw = str(workspace or "").strip()
    if not raw:
        return "" if for_filter else "genel"
    if for_filter and fold_tr(raw) in ("tumu", "all"):
        return ""
    return skills._normalize_workspace(raw)


def index_text(text: str, title: str, source: str = "not", path: str = "", workspace: str = "") -> dict:
    clean_title = " ".join(str(title or "").split())[:120] or "Başlıksız Belge"
    chunks = chunk_text(text)
    if not chunks:
        raise ValueError("Belge içinde indekslenecek metin bulunamadı.")
    ws = _norm_ws(workspace, for_filter=False)
    clean_path = str(path or "")[:300]
    doc_id = uuid.uuid4().hex[:10]
    now = datetime.now().isoformat(timespec="seconds")
    rows = [(doc_id, idx, ch, _pack(embed_text(ch))) for idx, ch in enumerate(chunks)]
    with contextlib.closing(_db()) as db:
        if clean_path:
            old_ids = [
                r[0] for r in db.execute(
                    "SELECT id FROM rag_docs WHERE path = ? AND workspace = ?",
                    (clean_path, ws),
                ).fetchall()
            ]
            for oid in old_ids:
                db.execute("DELETE FROM rag_chunks WHERE doc_id = ?", (oid,))
                db.execute("DELETE FROM rag_docs WHERE id = ?", (oid,))
        db.execute(
            "INSERT INTO rag_docs (id, title, source, path, workspace, chunk_count, char_count, ts) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (doc_id, clean_title, str(source or "not")[:32], clean_path, ws, len(chunks), len(text), now),
        )
        db.executemany(
            "INSERT INTO rag_chunks (doc_id, chunk_idx, text, vec) VALUES (?, ?, ?, ?)",
            rows,
        )
        db.commit()
    return {
        "doc_id": doc_id,
        "title": clean_title,
        "source": str(source or "not"),
        "workspace": ws,
        "chunks": len(chunks),
        "chars": len(text),
        "preview": " ".join(chunks[0].split())[:160],
        "ts": now,
    }


def index_file(path: str, title: str = "", workspace: str = "", allow_any_path: bool = False) -> dict:
    p = Path(os.path.expandvars(os.path.expanduser(str(path or "").strip().strip('"')))).resolve()
    text = extract_file_text(p, allow_any_path=allow_any_path)
    return index_text(text, title or p.name, source="dosya", path=str(p), workspace=workspace)


def search(query: str, top_k: int = 5, workspace: str = "") -> list[dict]:
    q_txt = str(query or "").strip()
    if not q_txt:
        return []
    q_vec = embed_text(q_txt)
    q_toks = set(_tokens(q_txt))
    lim = max(1, min(20, int(top_k or 5)))
    ws = _norm_ws(workspace, for_filter=True)
    with contextlib.closing(_db()) as db:
        if ws:
            rows = db.execute(
                "SELECT c.doc_id, d.title, d.source, d.workspace, c.chunk_idx, c.text, c.vec "
                "FROM rag_chunks c JOIN rag_docs d ON d.id = c.doc_id WHERE d.workspace = ?",
                (ws,),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT c.doc_id, d.title, d.source, d.workspace, c.chunk_idx, c.text, c.vec "
                "FROM rag_chunks c JOIN rag_docs d ON d.id = c.doc_id"
            ).fetchall()
    scored = []
    for doc_id, title, source, doc_ws, cidx, ctext, blob in rows:
        cos = max(0.0, _cosine(q_vec, _unpack(blob)))
        if q_toks:
            ctoks = set(_tokens(ctext + " " + title))
            hits = sum(1 for qt in q_toks if any(qt in ct or ct.startswith(qt[:4]) for ct in ctoks))
            lex = hits / len(q_toks)
        else:
            lex = 0.0
        score = 0.65 * cos + 0.35 * lex
        if score > 0.05:
            scored.append((score, doc_id, title, source, doc_ws, cidx, ctext))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [
        {
            "doc_id": did,
            "title": title,
            "source": src,
            "workspace": doc_ws,
            "chunk_idx": cidx,
            "score": round(sc, 4),
            "text": ctext,
        }
        for sc, did, title, src, doc_ws, cidx, ctext in scored[:lim]
    ]


def list_docs(limit: int = 50, workspace: str = "") -> list[dict]:
    lim = max(1, min(200, int(limit or 50)))
    ws = _norm_ws(workspace, for_filter=True)
    with contextlib.closing(_db()) as db:
        if ws:
            rows = db.execute(
                "SELECT id, title, source, path, workspace, chunk_count, char_count, ts "
                "FROM rag_docs WHERE workspace = ? ORDER BY ts DESC, rowid DESC LIMIT ?",
                (ws, lim),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT id, title, source, path, workspace, chunk_count, char_count, ts "
                "FROM rag_docs ORDER BY ts DESC, rowid DESC LIMIT ?",
                (lim,),
            ).fetchall()
    return [
        {
            "doc_id": r[0],
            "title": r[1],
            "source": r[2],
            "path": r[3],
            "workspace": r[4],
            "chunks": r[5],
            "chars": r[6],
            "ts": r[7],
        }
        for r in rows
    ]


def delete_doc(doc_id: str) -> bool:
    cid = str(doc_id or "").strip()
    if not cid:
        return False
    row_path = ""
    still_used = False
    with contextlib.closing(_db()) as db:
        row = db.execute("SELECT path FROM rag_docs WHERE id=?", (cid,)).fetchone()
        if row:
            row_path = row[0] or ""
        cur = db.execute("DELETE FROM rag_docs WHERE id=?", (cid,))
        db.execute("DELETE FROM rag_chunks WHERE doc_id=?", (cid,))
        if row_path:
            still_used = db.execute("SELECT 1 FROM rag_docs WHERE path=? LIMIT 1", (row_path,)).fetchone() is not None
        db.commit()
        deleted = cur.rowcount > 0
    if deleted and row_path and not still_used:
        try:
            p = Path(row_path).resolve()
            if docs._under(p, UPLOADS_DIR) and p.is_file():
                p.unlink(missing_ok=True)
        except OSError:
            pass
    return deleted


# --- FRIDAY Araçları ---
def rag_index(path_or_text: str, title: str = "") -> str:
    """Bir dosyayı (yol verilmişse) ya da ham metni yerel anlamsal bilgi bankasına (RAG) indeksler."""
    raw = str(path_or_text or "").strip()
    if not raw:
        return "Hata: İndekslenecek dosya yolu veya metin belirtin."
    cand = Path(os.path.expandvars(os.path.expanduser(raw.strip('"')))).resolve()
    ws = skills.get_active_workspace()
    try:
        if len(raw) < 260 and "\n" not in raw and cand.is_file():
            info = index_file(str(cand), title=title, workspace=ws)
        else:
            info = index_text(raw, title or "Kullanıcı Notu", source="not", workspace=ws)
        return (
            f"Bilgi bankasına eklendi ({info.get('workspace', ws)}): "
            f"{info['title']} (id={info['doc_id']}, {info['chunks']} parça)."
        )
    except Exception as e:
        return f"Hata: {e}"


def rag_search(query: str, top_k: int = 4) -> str:
    """Yerel bilgi bankasında anlamsal ve sözcük tabanlı arama yapar."""
    ws = skills.get_active_workspace()
    hits = search(query, top_k=top_k, workspace=ws)
    if not hits:
        return "Yerel bilgi bankasında eşleşen kayıt bulunamadı."
    return "\n\n".join(
        f"[{h['title']} · parça {h['chunk_idx'] + 1} · skor {h['score']:.2f}]\n{h['text']}"
        for h in hits
    )


def rag_list() -> str:
    """Yerel bilgi bankasındaki belgeleri listeler."""
    ws = skills.get_active_workspace()
    items = list_docs(30, workspace=ws)
    if not items:
        return "Bilgi bankasında henüz kayıtlı belge yok."
    return "\n".join(f"- [{d['doc_id']}] {d['title']} ({d['chunks']} parça, {d['ts'][:16].replace('T', ' ')})"
                     for d in items)


def rag_delete(doc_id: str) -> str:
    """Bilgi bankasından belge siler."""
    return "Belge silindi." if delete_doc(doc_id) else f"Belge bulunamadı: {doc_id}"


TOOLS = {f.__name__: f for f in (rag_index, rag_search, rag_list, rag_delete)}
TOOL_SPECS = [
    {"type": "function", "function": {
        "name": "rag_index",
        "description": "Bir dosya yolunu (PDF/DOCX/XLSX/CSV/TXT) veya metni yerel vektör bilgi bankasına ekle",
        "parameters": {"type": "object", "properties": {
            "path_or_text": {"type": "string", "description": "Dosya yolu veya indekslenecek metin"},
            "title": {"type": "string", "description": "Belge başlığı (isteğe bağlı)"}},
            "required": ["path_or_text"]},
    }},
    {"type": "function", "function": {
        "name": "rag_search",
        "description": "Yüklenen veya indekslenen şirket/kişisel belgelerde anlamsal arama yap (fiyat listesi, sözleşme, cari)",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "Aranacak konu veya soru"},
            "top_k": {"type": "integer", "description": "En iyi kaç parça dönsün (varsayılan 4)"}},
            "required": ["query"]},
    }},
    {"type": "function", "function": {
        "name": "rag_list",
        "description": "Bilgi bankasındaki kayıtlı belgeleri listele",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "rag_delete",
        "description": "Belge kimliğine göre bilgi bankasından belge kaldır",
        "parameters": {"type": "object", "properties": {"doc_id": {"type": "string"}}, "required": ["doc_id"]},
    }},
]
