"""Belgeler & dosyalar: read_doc / find_docs / write_doc.

PDF (pypdf), DOCX (python-docx, yoksa zip XML), XLSX (openpyxl, yoksa zip XML), CSV, düz metin.
Güvenlik: sadece kullanıcı profili altında; token/kimlik/anahtar dosyaları okunmaz; FRIDAY kodu/sistem yazılmaz.
"""
import csv
import io
import os
import re
import shutil
import time
import zipfile
from pathlib import Path

SECTION = "docs"
HINTS = r"pdf|word|docx|excel|xlsx|csv|belge|dosya\w*|klasör\w*|rapor\w*|tablo\w*"

CAP = 6000
CHUNK = 1500
HOME = Path(os.path.expanduser("~"))
CODE_DIR = Path(__file__).resolve().parent
SECRET = re.compile(r"(^\.env|token|credential|secret|password|şifre|\.pem$|\.key$|\.pfx$|\.p12$|id_rsa|"
                    r"\.kdbx$|cookies?|client_secret)", re.I)
SKIP_DIRS = {"appdata", "node_modules", ".git", "venv", ".venv", "__pycache__", "$recycle.bin", "windows",
             "program files", "program files (x86)"}
TEXT_EXT = {".txt", ".md", ".py", ".js", ".ts", ".json", ".html", ".css", ".log", ".ini", ".yaml", ".yml",
            ".xml", ".bat", ".ps1", ".java", ".c", ".cpp", ".h", ".cs", ".go", ".rs", ".sql", ".tsv"}


def _roots():
    names = ["Desktop", "Documents", "Downloads", "Pictures", "Masaüstü", "Belgeler"]
    out = [HOME / n for n in names]
    out += [p for p in HOME.glob("OneDrive*") if p.is_dir()]
    out += [p / n for p in HOME.glob("OneDrive*") for n in names]
    return [p for p in out if p.is_dir()]


def _resolve(path):
    p = Path(os.path.expandvars(os.path.expanduser(str(path).strip().strip('"'))))
    if not p.is_absolute():
        p = HOME / p
    return p.resolve()


def _under(p, root):
    try:
        p.relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _is_secret(p):
    return any(SECRET.search(part) for part in p.parts[-3:]) or (p.suffix.lower() == ".json" and
                                                                 re.search(r"auth|oauth|key", p.name, re.I))


def _check_read(p):
    if _is_secret(p):
        return "Bu dosya gizli bilgi (token/anahtar) içeriyor olabilir; okumuyorum."
    if not _under(p, HOME):
        return "Sadece kullanıcı klasörlerindeki dosyaları okuyabilirim."
    if not p.is_file():
        return f"Dosya bulunamadı: {p}"
    return ""


def _check_write(p):
    if not _under(p, HOME) or _under(p, CODE_DIR) or _under(p, HOME / "AppData") or p.name.startswith("."):
        return "Buraya yazamam; sadece kullanıcı klasörlerine (Belgeler, Masaüstü vb.) yazabilirim."
    if _is_secret(p):
        return "Bu adla dosya yazmıyorum."
    if p.suffix.lower() not in {".txt", ".md", ".docx", ".xlsx", ".csv"}:
        return "Sadece .txt, .md, .docx, .xlsx, .csv yazabilirim."
    return ""


# --- çıkarıcılar ---
def _pdf(p, pages):
    try:
        from pypdf import PdfReader
    except ImportError:
        try:
            import pdfplumber
        except ImportError:
            return None, "PDF okumak için pypdf veya pdfplumber kurulu değil."
        with pdfplumber.open(p) as pdf:
            sel = _pages(pages, len(pdf.pages))
            parts = []
            for i in sel:
                txt = (pdf.pages[i].extract_text() or "").strip()
                if txt:
                    parts.append(f"[s.{i + 1}] {txt}")
            return "\n".join(parts), len(pdf.pages)
    r = PdfReader(str(p))
    sel = _pages(pages, len(r.pages))
    parts = []
    for i in sel:
        txt = (r.pages[i].extract_text() or "").strip()
        if txt:
            parts.append(f"[s.{i + 1}] {txt}")
    return "\n".join(parts), len(r.pages)


def _pages(spec, n):
    if not spec:
        return range(n)
    out = []
    for part in str(spec).replace(" ", "").split(","):
        a, _, b = part.partition("-")
        if a.isdigit():
            out += range(int(a) - 1, min(int(b or a), n))
    return [i for i in out if 0 <= i < n]


def _xml_text(xml, tag):
    return re.sub(r"<[^>]+>", "", re.sub(rf"</{tag}>", "\n", xml))


def _docx(p):
    try:
        import docx
        d = docx.Document(str(p))
        parts = [para.text for para in d.paragraphs]
        for t in d.tables:
            parts += [" | ".join(c.text for c in row.cells) for row in t.rows]
        return "\n".join(parts)
    except ImportError:
        with zipfile.ZipFile(p) as z:
            return _xml_text(z.read("word/document.xml").decode("utf8"), "w:p")


def _rows_summary(name, rows):
    rows = [r for r in rows if any(c not in (None, "") for c in r)]
    out = [f"## {name}: {len(rows)} satır"]
    out += [" | ".join("" if c is None else str(c) for c in r) for r in rows[:15]]
    if rows:
        for j, h in enumerate(rows[0]):
            nums = []
            for r in rows[1:]:
                try:
                    nums.append(float(str(r[j]).replace(",", ".")))
                except (ValueError, IndexError, TypeError):
                    pass
            if nums:
                out.append(f"- {h}: toplam {sum(nums):g}, ort {sum(nums) / len(nums):g}, "
                           f"min {min(nums):g}, max {max(nums):g}")
    return "\n".join(out)


def _xlsx(p):
    try:
        import openpyxl
    except ImportError:
        return _xlsx_zip(p)
    wb = openpyxl.load_workbook(str(p), read_only=True, data_only=True)
    try:
        out = [f"Sayfalar: {', '.join(wb.sheetnames)}"]
        out += [_rows_summary(ws.title, list(ws.iter_rows(values_only=True))[:5000]) for ws in wb.worksheets]
        return "\n\n".join(out)
    finally:
        wb.close()


def _xlsx_zip(p):
    with zipfile.ZipFile(p) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            shared = [re.sub(r"<[^>]+>", "", s) for s in
                      re.findall(r"<si>(.*?)</si>", z.read("xl/sharedStrings.xml").decode("utf8"), re.S)]
        names = re.findall(r'<sheet [^>]*name="([^"]+)"', z.read("xl/workbook.xml").decode("utf8"))
        out = [f"Sayfalar: {', '.join(names)}"]
        sheets = sorted(n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml", n))
        for name, sh in zip(names, sheets):
            rows = []
            for row in re.findall(r"<row[^>]*>(.*?)</row>", z.read(sh).decode("utf8"), re.S):
                cells = []
                for attrs, body in re.findall(r"<c([^>]*?)(?:/>|>(.*?)</c>)", row, re.S):
                    v = re.search(r"<v>(.*?)</v>", body or "") or re.search(r"<t[^>]*>(.*?)</t>", body or "")
                    v = v.group(1) if v else ""
                    cells.append(shared[int(v)] if 't="s"' in attrs and v.isdigit() else v)
                rows.append(cells)
            out.append(_rows_summary(name, rows))
        return "\n\n".join(out)


def _decode_bytes(raw: bytes, encodings: tuple[str, ...]) -> str:
    for enc in encodings:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError as e:
            if enc.startswith("utf-8") and e.end == len(raw) and len(raw) - e.start <= 3:
                try:
                    return raw[:e.start].decode(enc)
                except UnicodeDecodeError:
                    pass
    return raw.decode(encodings[-1], "replace")


def _csv(p):
    raw = p.read_bytes()[:2_000_000]
    text = _decode_bytes(raw, ("utf-8-sig", "cp1254", "latin-1"))
    try:
        dialect = csv.Sniffer().sniff(text[:4000], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return _rows_summary(p.name, list(csv.reader(io.StringIO(text), dialect)))


def _text(p):
    raw = p.read_bytes()[:5_000_000]
    return _decode_bytes(raw, ("utf-8-sig", "cp1254"))


def _best_chunks(text, query):
    words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 2] or [query.lower()]
    chunks = [text[i:i + CHUNK] for i in range(0, len(text), CHUNK)]
    scored = sorted(((sum(c.lower().count(w) for w in words), i) for i, c in enumerate(chunks)), reverse=True)
    best = sorted(i for s, i in scored[:3] if s > 0)
    if not best:
        return f"'{query}' geçmiyor. Baş kısım:\n" + text[:CHUNK]
    return "\n...\n".join(f"[parça {i + 1}/{len(chunks)}]\n{chunks[i]}" for i in best)


def read_doc(path: str, pages: str = "", query: str = "") -> str:
    p = _resolve(path)
    err = _check_read(p)
    if err:
        return err
    ext = p.suffix.lower()
    try:
        if ext == ".pdf":
            text, n = _pdf(p, pages)
            if text is None:
                return n
            head = f"{p.name} ({n} sayfa)"
        elif ext == ".docx":
            text, head = _docx(p), p.name
        elif ext in (".xlsx", ".xlsm"):
            text, head = _xlsx(p), p.name
        elif ext == ".csv":
            text, head = _csv(p), p.name
        elif ext in TEXT_EXT or p.stat().st_size < 1_000_000:
            text, head = _text(p), p.name
        else:
            return f"Bu türü okuyamıyorum: {ext}"
    except Exception as e:  # bozuk/şifreli dosya
        return f"Okunamadı ({p.name}): {e}"
    text = text.strip()
    if not text:
        return f"{head}: metin yok (taranmış PDF olabilir)."
    head += f", {len(text)} karakter"
    if query and len(text) > CAP:
        return (head + "\n" + _best_chunks(text, query))[:CAP]
    if len(text) > CAP:
        return f"{head} (ilk {CAP} karakter; devamı için query veya pages ver)\n{text[:CAP]}"
    return f"{head}\n{text}"


def find_docs(name_or_text: str, folder: str = "", ext: str = "") -> str:
    if folder:
        r = _resolve(folder)
        if not _under(r, HOME) or not r.is_dir():
            return "Sadece kullanıcı klasörlerinde arayabilirim."
        roots = [r]
    else:
        roots = _roots()
    q = name_or_text.lower().strip()
    exts = {("." + e.strip(". ").lower()) for e in ext.split(",") if e.strip()}
    hits, seen, deadline = [], set(), time.time() + 8
    for root in roots:
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if not d.startswith(".") and d.lower() not in SKIP_DIRS]
            if time.time() > deadline:
                break
            for fn in fns:
                p = Path(dp, fn)
                if fn.startswith(".") or (exts and p.suffix.lower() not in exts) or _is_secret(p) or p in seen:
                    continue
                match = q in fn.lower()
                if not match and p.suffix.lower() in TEXT_EXT | {".csv"}:
                    try:
                        if p.stat().st_size < 200_000:
                            match = q in p.read_text("utf-8", "ignore").lower()
                    except OSError:
                        pass
                if match:
                    seen.add(p)
                    try:
                        hits.append((p.stat().st_mtime, p))
                    except OSError:
                        pass
    if not hits:
        return f"'{name_or_text}' bulunamadı."
    hits.sort(reverse=True)
    return "\n".join(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(t))}  {p}" for t, p in hits[:20])


def write_doc(path: str, content: str, kind: str = "") -> str:
    p = _resolve(path)
    if kind and not p.suffix:
        p = p.with_suffix("." + kind.strip(". ").lower())
    err = _check_write(p)
    if err:
        return err
    p.parent.mkdir(parents=True, exist_ok=True)
    backup = ""
    if p.exists():
        b = p.with_name(f"{p.stem}.yedek-{time.strftime('%Y%m%d-%H%M%S')}{p.suffix}")
        shutil.copy2(p, b)
        backup = f" (eski hali: {b.name})"
    ext = p.suffix.lower()
    lines = content.splitlines()
    if ext == ".docx":
        try:
            import docx
        except ImportError:
            return "DOCX yazmak için python-docx kurulu değil; .txt veya .md kullan."
        d = docx.Document()
        for ln in lines:
            m = re.match(r"(#{1,3})\s+(.*)", ln)
            d.add_heading(m.group(2), len(m.group(1))) if m else d.add_paragraph(ln)
        d.save(str(p))
    elif ext in (".xlsx", ".csv"):
        rows = list(csv.reader(io.StringIO(content), csv.Sniffer().sniff(content[:2000], ",;\t")
                               if content.strip() else csv.excel))
        if ext == ".csv":
            with open(p, "w", newline="", encoding="utf-8-sig") as fh:
                csv.writer(fh).writerows(rows)
        else:
            try:
                import openpyxl
            except ImportError:
                return "XLSX yazmak için openpyxl kurulu değil; .csv kullan (Excel açar)."
            wb = openpyxl.Workbook()
            for r in rows:
                wb.active.append([float(c) if re.fullmatch(r"-?\d+(\.\d+)?", c) else c for c in r])
            wb.save(str(p))
    else:
        p.write_text(content, encoding="utf-8")
    return f"Yazıldı: {p}{backup}"


TOOLS = {"read_doc": read_doc, "find_docs": find_docs, "write_doc": write_doc}
_S = {"type": "string"}
TOOL_SPECS = [
    {"type": "function", "function": {"name": "read_doc", "description": "PDF/Word/Excel/CSV/metin oku",
     "parameters": {"type": "object", "properties": {"path": _S, "pages": _S, "query": _S}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "find_docs", "description": "Kullanıcı klasörlerinde dosya ara",
     "parameters": {"type": "object", "properties": {"name_or_text": _S, "folder": _S, "ext": _S},
                    "required": ["name_or_text"]}}},
    {"type": "function", "function": {"name": "write_doc", "description": "txt/md/docx/xlsx/csv yaz (yedekli)",
     "parameters": {"type": "object", "properties": {"path": _S, "content": _S, "kind": _S},
                    "required": ["path", "content"]}}},
]
