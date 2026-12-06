"""Proje asistanı ve belge arama.

- find_files / search_code: bir proje klasöründe dosya bulma ve metin arama (.git, node_modules, venv atlanır).
- index_documents / search_documents: PDF, Word, metin ve kod dosyalarını parçalara bölüp SQLite FTS5 dizinine ekler;
  "şu belgede ne yazıyordu" sorularında ilgili parçaları getirir. Dizin memory.db içindedir.
"""
import contextlib
import fnmatch
import os
import re
import sqlite3
import unicodedata
from pathlib import Path

import docs

DB_PATH = os.environ.get("FRIDAY_DB", Path(__file__).parent / "memory.db")
SKIP_DIRS = {".git", "node_modules", "venv", ".venv", "__pycache__", ".idea", ".vscode", "dist", "build", ".mypy_cache"}
TEXT_EXT = {".txt", ".md", ".py", ".js", ".ts", ".tsx", ".jsx", ".json", ".csv", ".html", ".css", ".java", ".c", ".cpp",
            ".h", ".cs", ".go", ".rs", ".yml", ".yaml", ".toml", ".ini", ".sql", ".sh", ".ps1", ".bat", ".xml", ".log"}
DOC_EXT = TEXT_EXT | {".pdf", ".docx"}


def _tr_lower(s: str) -> str:
    return (
        unicodedata.normalize("NFC", str(s or ""))
        .replace("İ", "i")
        .replace("I", "ı")
        .casefold()
        .replace("i\u0307", "i")
    )


def _fts_norm(s: str) -> str:
    return (
        unicodedata.normalize("NFC", str(s or ""))
        .replace("İ", "i")
        .replace("I", "i")
        .replace("ı", "i")
    )


def _is_link_or_junction(p: Path) -> bool:
    if p.is_symlink():
        return True
    is_junc = getattr(os.path, "isjunction", None)
    return bool(is_junc and is_junc(p))


def _walk(folder):
    root_dir = Path(folder).expanduser().resolve()
    for root, dirs, files in os.walk(root_dir):
        root_p = Path(root)
        kept = []
        for d in dirs:
            dp = root_p / d
            if d in SKIP_DIRS or d.startswith(".") or _is_link_or_junction(dp) or docs._is_secret(dp):
                continue
            try:
                if not docs._under(dp.resolve(), root_dir):
                    continue
            except OSError:
                continue
            kept.append(d)
        dirs[:] = kept
        for name in files:
            p = root_p / name
            if name.startswith(".") or _is_link_or_junction(p) or docs._is_secret(p):
                continue
            try:
                if not docs._under(p.resolve(), root_dir):
                    continue
            except OSError:
                continue
            yield p


def find_files(folder: str, pattern: str = "*") -> str:
    """Klasörde ada göre dosya bul (ör. '*.py', '*rapor*')."""
    root_dir = Path(folder).expanduser().resolve()
    if not root_dir.is_dir():
        return f"Klasör yok: {folder}"
    pat = _tr_lower(pattern)
    hits = [str(p) for p in _walk(root_dir) if fnmatch.fnmatch(_tr_lower(p.name), pat)]
    return "\n".join(hits[:200]) + (f"\n... ({len(hits)} dosyadan ilk 200)" if len(hits) > 200 else "") \
        if hits else "Eşleşen dosya yok."


def search_code(folder: str, text: str, pattern: str = "*") -> str:
    """Klasördeki metin/kod dosyalarında arar; dosya:satır: içerik döndürür (regex ya da düz metin)."""
    root_dir = Path(folder).expanduser().resolve()
    if not root_dir.is_dir():
        return f"Klasör yok: {folder}"
    try:
        rx = re.compile(text, re.I)
    except re.error:
        rx = re.compile(re.escape(text), re.I)
    pat = _tr_lower(pattern)
    out = []
    for p in _walk(root_dir):
        if p.suffix.lower() not in TEXT_EXT or not fnmatch.fnmatch(_tr_lower(p.name), pat):
            continue
        try:
            if p.stat().st_size > 2_000_000:
                continue
            for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if rx.search(line):
                    out.append(f"{p}:{i}: {line.strip()[:200]}")
                    if len(out) >= 150:
                        return "\n".join(out) + "\n... (ilk 150 eşleşme)"
        except OSError:
            continue
    return "\n".join(out) if out else "Eşleşme yok."


# --- Belgeler ---------------------------------------------------------------------------------------------
def _db():
    raw_db = str(DB_PATH)
    db = sqlite3.connect(raw_db)
    db.execute("PRAGMA busy_timeout=5000")
    if raw_db != ":memory:":
        db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS doc_files (path TEXT PRIMARY KEY, mtime REAL);
        CREATE VIRTUAL TABLE IF NOT EXISTS doc_chunks USING fts5(path UNINDEXED, part UNINDEXED, text,
                                                                 tokenize='unicode61 remove_diacritics 2');
    """)
    return db


def _extract(p):
    ext = p.suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader
        return "\n".join(f"[sayfa {i}] {pg.extract_text() or ''}" for i, pg in enumerate(PdfReader(p).pages, 1))
    if ext == ".docx":
        import docx
        return "\n".join(par.text for par in docx.Document(p).paragraphs)
    return p.read_text(encoding="utf-8", errors="replace")


def index_documents(folder: str) -> str:
    """Klasördeki belgeleri dizine ekler (değişmeyenleri atlar)."""
    root_dir = Path(folder).expanduser().resolve()
    if not root_dir.is_dir():
        return f"Klasör yok: {folder}"
    added = skipped = failed = 0
    seen_paths: set[str] = set()
    with contextlib.closing(_db()) as db:
        for p in _walk(root_dir):
            if p.suffix.lower() not in DOC_EXT:
                continue
            sp = str(p)
            seen_paths.add(sp)
            try:
                mtime = p.stat().st_mtime
                if p.stat().st_size > 30_000_000:
                    continue
                row = db.execute("SELECT mtime FROM doc_files WHERE path=?", (sp,)).fetchone()
                if row and row[0] == mtime:
                    skipped += 1
                    continue
                text = _extract(p)
            except Exception:
                failed += 1
                continue
            db.execute("DELETE FROM doc_chunks WHERE path=?", (sp,))
            words = _fts_norm(text).split()
            for n, start in enumerate(range(0, max(len(words), 1), 300)):  # ~300 kelimelik, 50 kelime örtüşen parçalar
                db.execute("INSERT INTO doc_chunks VALUES (?, ?, ?)", (sp, n, " ".join(words[max(0, start - 50):start + 300])))
            db.execute("INSERT OR REPLACE INTO doc_files VALUES (?, ?)", (sp, mtime))
            added += 1
        for (old_path,) in db.execute("SELECT path FROM doc_files").fetchall():
            op = Path(old_path)
            try:
                in_folder = docs._under(op.resolve(strict=False), root_dir)
            except OSError:
                in_folder = False
            if in_folder and (old_path not in seen_paths or not op.exists() or docs._is_secret(op)):
                db.execute("DELETE FROM doc_chunks WHERE path=?", (old_path,))
                db.execute("DELETE FROM doc_files WHERE path=?", (old_path,))
        db.commit()
    return f"Dizin güncellendi: {added} yeni/değişen, {skipped} aynı, {failed} okunamayan dosya."


def search_documents(query: str) -> str:
    words = [w for w in re.findall(r"\w+", _fts_norm(query)) if len(w) > 1]
    if not words:
        return "Arama kelimesi yok."
    with contextlib.closing(_db()) as db:
        rows = db.execute(
            "SELECT path, part, snippet(doc_chunks, 2, '«', '»', '…', 60) FROM doc_chunks "
            "WHERE doc_chunks MATCH ? ORDER BY rank LIMIT 8",
            (" OR ".join(f'"{w}"*' for w in words),),
        ).fetchall()
    if not rows:
        return "Dizindeki belgelerde bulunamadı. (Belgeler dizine eklenmemiş olabilir: index_documents)"
    return "\n\n".join(f"{path} (parça {part}):\n{s}" for path, part, s in rows)


TOOLS = {f.__name__: f for f in (find_files, search_code, index_documents, search_documents)}
TOOL_SPECS = [
    {"type": "function", "function": {"name": "find_files", "description": "Bir klasörde ada göre dosya bul",
     "parameters": {"type": "object", "properties": {
         "folder": {"type": "string"}, "pattern": {"type": "string", "description": "ör. *.py, *rapor*"}},
         "required": ["folder"]}}},
    {"type": "function", "function": {"name": "search_code",
     "description": "Proje klasöründeki kod/metin dosyalarında ara ('X nerede kullanılıyor'). dosya:satır döndürür; "
                    "ardından read_file ile o satırlara bak",
     "parameters": {"type": "object", "properties": {
         "folder": {"type": "string"}, "text": {"type": "string", "description": "Aranan metin ya da regex"},
         "pattern": {"type": "string", "description": "Dosya filtresi, ör. *.py"}}, "required": ["folder", "text"]}}},
    {"type": "function", "function": {"name": "index_documents",
     "description": "Bir klasördeki PDF/Word/metin belgelerini aranabilir dizine ekle",
     "parameters": {"type": "object", "properties": {"folder": {"type": "string"}}, "required": ["folder"]}}},
    {"type": "function", "function": {"name": "search_documents",
     "description": "Dizine eklenmiş belgelerde ara ('şu belgede ne yazıyordu', 'sözleşmede iptal şartı'); bulunan "
                    "parçalara dayanarak cevap ver, kaynağı söyle",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
]
