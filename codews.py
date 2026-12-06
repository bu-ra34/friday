"""Kod çalışma alanı: açık proje haritası, AST sembol haritası, arama/okuma, atomik çoklu yama, dosya/git ve otopilot.

Aktif proje kullanıcı profili altında olmalı; FRIDAY'in kendi klasörü salt okunur açılır.
Düzenlemeler sadece aktif projede; sözdizimi denetimi (.py/.json), yedek/git + unified diff ile döner.
Komutlar liste argümanla (shell yok), cwd=proje, zaman aşımlı; yıkıcı komutlar onaysız çalışmaz.
"""
import ast
import difflib
import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SECTION = "code"
HINTS = (r"kod\w*|proje\w*|hata\w*|bug\w*|test\w*|derle\w*|çalıştır\w*|script\w*|python|repo\w*|git\b|"
         r"fonksiyon\w*|sınıf\w*|class|traceback|devam et|mimari\w*|refactor\w*|modül\w*|uygulama\w*|"
         r"backend|frontend|typescript|javascript|rust|go\b|docker|branch|dal\b|commit|yama\w*|sembol\w*|"
         r"otopilot|autopilot")
GUIDE = ("Senior code workflow: open_project first; code_symbols/code_search/code_read to map before editing; "
         "code_edit (1 change) or code_patch (atomic multi-file JSON edits); code_file_op for mkdir/move/copy/delete; "
         "code_git for status/diff/branch/checkpoint/rollback/commit; run_tests to verify. For large multi-step tasks "
         "call code_autopilot or track with code_task ('devam et' -> code_task('')).")

HOME = Path(os.path.expanduser("~"))
CODE_DIR = Path(__file__).resolve().parent
SKIP = {".git", "node_modules", "venv", ".venv", "env", "__pycache__", ".mypy_cache", ".pytest_cache", "dist",
        "build", ".idea", ".vscode", "target", ".tox", ".friday_backup", ".friday_trash", ".next", ".nuxt",
        "coverage", "out", "bin", "obj"}
LANG = {".py": "Python", ".js": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript", ".jsx": "JavaScript",
        ".go": "Go", ".rs": "Rust", ".java": "Java", ".cs": "C#", ".c": "C", ".cpp": "C++", ".h": "C/C++",
        ".rb": "Ruby", ".php": "PHP", ".kt": "Kotlin", ".swift": "Swift", ".ps1": "PowerShell", ".sh": "Shell"}
CODE_EXTS = set(LANG)
ENTRY = {"main.py", "app.py", "__main__.py", "manage.py", "setup.py", "pyproject.toml", "package.json", "index.js",
         "main.go", "Cargo.toml", "Makefile", "main.rs", "Program.cs", "tsconfig.json", "go.mod", "pom.xml",
         "build.gradle"}
TASK_FILE = ".friday_task.md"
TRASH_DIR = ".friday_trash"
CKPT_FILE = ".friday_checkpoints.json"
SCRATCH_NAMES = (TASK_FILE, CKPT_FILE, TRASH_DIR, ".friday_backup")
DESTRUCTIVE = re.compile(r"\brm\s+-\w*[rf]|\brmdir\b|\bdel\b|\berase\b|\brd\s+/s|\bformat\b|Remove-Item|"
                         r"Format-Volume|\bmkfs|\bdd\s+if=|git\s+push\s+.*(--force|-f\b)|git\s+reset\s+--hard|"
                         r"git\s+clean\s+-\w*f|shutdown|diskpart", re.I)
TIMEOUT = 300
NOWIN = 0x08000000 if os.name == "nt" else 0
CONFIRM = None  # friday.py bağlar: CONFIRM(kind, text) -> bool
STATE = {"root": None, "readonly": False}

_REGEX_SYM = [
    ("py_like", re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_]\w*(?:\s*\([^)]*\))?)")),
    ("js_class", re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:abstract\s+)?(class|interface|type|enum)\s+([A-Za-z_$]\w*)")),
    ("js_fn", re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s*\*?\s+([A-Za-z_$]\w*\s*\([^)]*\))")),
    ("js_arrow", re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$]\w*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$]\w*)\s*=>")),
    ("c_like", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?(fn|func|struct|enum|trait|impl|mod|interface)\s+([^{;]+)")),
    ("jvm_cs", re.compile(r"^\s*(?:public|private|protected|internal|static|final|abstract|async|override|virtual|\s)*(class|interface|struct|enum|record|def|fun)\s+([A-Za-z_]\w*(?:<[^>]+>)?)")),
    ("sh_ps", re.compile(r"^\s*(?:function|filter)\s+([A-Za-z_][\w-]*)\b")),
]
_REGEX_METHOD = re.compile(
    r"^(  |\t)(?:public|private|protected|static|async|override|\s)*(?:get\s+|set\s+)?([A-Za-z_$]\w*\s*\([^;{}]*\))\s*(?::[^{]*)?\{"
)
_CTRL_WORDS = {"if", "for", "while", "switch", "catch", "else", "try", "return", "new"}


def _resolve(path, base=None):
    raw = str(path or "")
    if "\x00" in raw:
        raise ValueError("Geçersiz yol (null baytı).")
    p = Path(os.path.expandvars(os.path.expanduser(raw.strip().strip('"'))))
    if not p.is_absolute():
        p = (base or HOME) / p
    return p.resolve()


def _under(p, root):
    try:
        p.relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _walk(root, depth=99):
    for dp, dns, fns in os.walk(root):
        rel = Path(dp).relative_to(root)
        dns[:] = sorted(d for d in dns if d not in SKIP and not d.endswith(".egg-info"))
        if len(rel.parts) >= depth:
            dns[:] = []
        for f in sorted(fns):
            yield Path(dp) / f


def _git(root, *args, timeout=30):
    try:
        r = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, stdin=subprocess.DEVNULL, creationflags=NOWIN,
        )
        return r.returncode, r.stdout or "", r.stderr or ""
    except (OSError, subprocess.SubprocessError) as e:
        return 1, "", str(e)


def _project_files(root):
    """Git reposunda .gitignore dikkate alınarak (izlenen + yeni) dosyaları döndürür; yoksa _walk'a düşer."""
    if (root / ".git").exists():
        try:
            r = subprocess.run(
                ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                capture_output=True, timeout=15, stdin=subprocess.DEVNULL, creationflags=NOWIN,
            )
            if r.returncode == 0:
                resolved_root = root.resolve()
                files = []
                for raw in r.stdout.split(b"\x00"):
                    if not raw:
                        continue
                    rel = raw.decode("utf-8", errors="replace")
                    parts = Path(rel).parts
                    if any(pt in SKIP or pt.endswith(".egg-info") for pt in parts):
                        continue
                    p = (root / rel).resolve()
                    if _under(p, resolved_root) and p.is_file():
                        files.append(p)
                files.sort(key=lambda x: x.relative_to(resolved_root).as_posix())
                for f in files:
                    yield f
                return
        except (OSError, subprocess.SubprocessError):
            pass
    yield from _walk(root)


def _read_text(p):
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _read_checked(p: Path, max_bytes: int = 5_000_000):
    """İkili (binary) veya UTF-8 olmayan dosyaları bozmadan reddeder."""
    try:
        size = p.stat().st_size
        if size > max_bytes:
            return None, f"Dosya çok büyük (>{max_bytes // (1024 * 1024)} MB): {p.name}"
        raw = p.read_bytes()
    except OSError as e:
        return None, f"Dosya okunamadı ({p.name}): {e}"
    if b"\x00" in raw[:8192]:
        return None, f"İkili (binary) dosya okunamaz/düzenlenemez: {p.name}"
    try:
        return raw.decode("utf-8"), ""
    except UnicodeDecodeError:
        return None, f"UTF-8 olmayan dosya okunamaz/düzenlenemez: {p.name}"


def _check_syntax(path: Path, text: str) -> str:
    suf = path.suffix.lower()
    if suf == ".py":
        try:
            ast.parse(text, filename=str(path))
        except SyntaxError as e:
            return f"\n⚠ Sözdizimi hatası ({path.name}:{e.lineno}): {e.msg}"
    elif suf == ".json":
        try:
            json.loads(text)
        except json.JSONDecodeError as e:
            return f"\n⚠ JSON hatası ({path.name}:{e.lineno}): {e.msg}"
    return ""


def _replace_crlf_safe(text: str, old: str, new: str):
    """Birebir veya Windows CRLF normalleştirmesi ile tekil old->new değişimi yapar."""
    if not old:
        return None, "old metni dosyada bulunamadı (birebir eşleşmeli); önce code_read ile bak."
    count = text.count(old)
    if count == 1:
        return text.replace(old, new, 1), ""
    if count > 1:
        return None, f"old metni {count} kez geçiyor; daha fazla çevre satırı ekleyip tekilleştir."
    if "\r\n" in text:
        norm_t = text.replace("\r\n", "\n")
        norm_o = old.replace("\r\n", "\n")
        norm_n = new.replace("\r\n", "\n")
        ncount = norm_t.count(norm_o) if norm_o else 0
        if ncount == 1:
            return norm_t.replace(norm_o, norm_n, 1).replace("\n", "\r\n"), ""
        if ncount > 1:
            return None, f"old metni {ncount} kez geçiyor; daha fazla çevre satırı ekleyip tekilleştir."
    return None, "old metni dosyada bulunamadı (birebir eşleşmeli); önce code_read ile bak."


def _backup_file(root: Path, p: Path, tag: str = "") -> str:
    if (root / ".git").exists() or not p.exists():
        return ""
    bdir = root / ".friday_backup"
    bdir.mkdir(exist_ok=True)
    suffix = f".{tag}" if tag else ""
    bak = bdir / f"{p.name}.{time.strftime('%Y%m%d-%H%M%S')}{suffix}"
    n = 1
    while bak.exists():
        n += 1
        bak = bdir / f"{p.name}.{time.strftime('%Y%m%d-%H%M%S')}_{n}"
    shutil.copy2(p, bak)
    return f"\nYedek: {bak.relative_to(root).as_posix()}"


def _guess_test(root):
    pkg = root / "package.json"
    if pkg.is_file():
        txt = _read_text(pkg)
        try:
            data = json.loads(txt)
        except ValueError:
            data = {}
        deps = {**(data.get("dependencies") or {}), **(data.get("devDependencies") or {})}
        script = str((data.get("scripts") or {}).get("test", ""))
        if "vitest" in deps or "vitest" in script:
            return ["npx", "vitest", "run"]
        if "jest" in deps or "jest" in script:
            return ["npx", "jest"]
        return ["npm", "test"]
    if (root / "Cargo.toml").is_file():
        return ["cargo", "test"]
    if (root / "go.mod").is_file():
        return ["go", "test", "./..."]
    if (root / "pom.xml").is_file():
        return ["mvn", "test"]
    if (root / "build.gradle").is_file() or (root / "build.gradle.kts").is_file():
        return ["gradle", "test"]
    if any(root.glob("*.sln")) or any(root.glob("*.csproj")):
        return ["dotnet", "test"]
    if any((root / f).is_file() for f in ("pytest.ini", "conftest.py")) or \
            "pytest" in _read_text(root / "pyproject.toml") + _read_text(root / "setup.cfg"):
        return [sys.executable, "-m", "pytest", "-q"]
    for d in ("tests", "test", "eval"):
        if (root / d).is_dir():
            return [sys.executable, "-m", "unittest", "discover", "-s", d, "-p", "test_*.py"]
    return [sys.executable, "-m", "unittest", "discover", "-p", "test_*.py"]


def _root():
    r = STATE["root"]
    if r is not None and not Path(r).is_dir():
        STATE["root"] = None
        STATE["readonly"] = False
        return None
    return r


def close_project() -> str:
    STATE["root"] = None
    STATE["readonly"] = False
    return "Proje kapatıldı."


def _file(file, write=False):
    root = _root()
    if not root:
        return None, "Önce open_project ile bir proje aç."
    if "\x00" in str(file or ""):
        return None, "Geçersiz dosya yolu."
    try:
        p = _resolve(file, root)
    except ValueError as e:
        return None, str(e)
    if not _under(p, root):
        return None, "Sadece aktif projenin içindeki dosyalara dokunabilirim."
    if write and STATE["readonly"]:
        return None, "Bu proje (FRIDAY'in kendi kodu) salt okunur açıldı; düzenlemiyorum."
    return p, ""


def open_project(path: str, depth: int = 3) -> str:
    if "\x00" in str(path or ""):
        return "Geçersiz klasör yolu."
    try:
        p = _resolve(path)
    except ValueError as e:
        return str(e)
    if not p.is_dir():
        return f"Klasör bulunamadı: {p}"
    if not _under(p, HOME) or _under(p, HOME / "AppData"):
        return "Sadece kullanıcı profilindeki proje klasörlerini açabilirim."
    try:
        d = max(1, min(6, int(depth)))
    except (TypeError, ValueError):
        d = 3
    STATE["root"], STATE["readonly"] = p, _under(p, CODE_DIR) or _under(CODE_DIR, p)
    tree, langs, entries, n = [], {}, [], 0
    for f in _project_files(p):
        n += 1
        rel = f.relative_to(p)
        if f.suffix in LANG:
            langs[LANG[f.suffix]] = langs.get(LANG[f.suffix], 0) + 1
        if f.name in ENTRY and len(rel.parts) <= 2:
            entries.append(rel.as_posix())
        if len(rel.parts) <= d and len(tree) < 150:
            tree.append(rel.as_posix())
    lang = ", ".join(f"{k} {v}" for k, v in sorted(langs.items(), key=lambda x: -x[1])[:5]) or "-"
    git_info = "hayır"
    if (p / ".git").exists():
        c1, br, _ = _git(p, "rev-parse", "--abbrev-ref", "HEAD")
        c2, st, _ = _git(p, "status", "--porcelain")
        branch = br.strip() if c1 == 0 and br.strip() else "?"
        dirty = len([ln for ln in st.splitlines() if ln.strip()]) if c2 == 0 else 0
        git_info = f"evet (dal: {branch}, {dirty} değişiklik)"
    guess = _guess_test(p)
    out = [f"Proje: {p}{' (salt okunur)' if STATE['readonly'] else ''}", f"{n} dosya; diller: {lang}",
           f"Giriş noktaları: {', '.join(entries[:12]) or '-'}",
           f"Test komutu tahmini: {' '.join(Path(guess[0]).stem if i == 0 else a for i, a in enumerate(guess))}",
           f"git: {git_info}", f"Ağaç (derinlik {d}):"] + tree
    if n > len(tree):
        out.append(f"... (+{n - len(tree)} dosya daha)")
    if (p / TASK_FILE).is_file():
        out.append(f"Açık görev var ({TASK_FILE}); code_task('') ile devam et.")
    return "\n".join(out)


def _fmt_args(node):
    args = [a.arg for a in node.args.posonlyargs] + [a.arg for a in node.args.args]
    if node.args.vararg:
        args.append("*" + node.args.vararg.arg)
    if node.args.kwarg:
        args.append("**" + node.args.kwarg.arg)
    if len(args) > 6:
        args = args[:6] + ["..."]
    return ", ".join(args)


def _py_outline(text: str, include_imports: bool = False):
    try:
        tree = ast.parse(text)
    except SyntaxError as e:
        return [f"(Sözdizimi hatası L{e.lineno}: {e.msg})"]
    lines = []
    if include_imports:
        imps = []
        for node in tree.body:
            if isinstance(node, ast.Import):
                imps.extend(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imps.append(node.module)
            if len(imps) >= 8:
                break
        if imps:
            lines.append("imports: " + ", ".join(imps[:8]))
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            bases = ", ".join(ast.unparse(b) for b in node.bases) if hasattr(ast, "unparse") and node.bases else ""
            bstr = f"({bases})" if bases else ""
            end = getattr(node, "end_lineno", node.lineno)
            lines.append((node.lineno, f"class {node.name}{bstr} [L{node.lineno}-L{end}]"))
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    pfx = "async def" if isinstance(item, ast.AsyncFunctionDef) else "def"
                    mend = getattr(item, "end_lineno", item.lineno)
                    lines.append((item.lineno, f"  {pfx} {item.name}({_fmt_args(item)}) [L{item.lineno}-L{mend}]"))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            pfx = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            end = getattr(node, "end_lineno", node.lineno)
            lines.append((node.lineno, f"{pfx} {node.name}({_fmt_args(node)}) [L{node.lineno}-L{end}]"))
    return lines


def _regex_outline(p: Path, text: str):
    suf = p.suffix.lower()
    out = []
    for ln_no, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith(("//", "#", "/*", "*")):
            continue
        if suf in (".js", ".ts", ".tsx", ".jsx"):
            m = _REGEX_SYM[1][1].match(line)
            if m:
                out.append((ln_no, f"{m.group(1)} {m.group(2)} [L{ln_no}]"))
                continue
            m = _REGEX_SYM[2][1].match(line)
            if m:
                out.append((ln_no, f"function {m.group(1)} [L{ln_no}]"))
                continue
            m = _REGEX_SYM[3][1].match(line)
            if m:
                out.append((ln_no, f"const {m.group(1)} => [L{ln_no}]"))
                continue
            m = _REGEX_METHOD.match(line)
            if m:
                head = m.group(2).split("(", 1)[0].strip()
                if head not in _CTRL_WORDS:
                    out.append((ln_no, f"  {m.group(2).strip()} [L{ln_no}]"))
        elif suf in (".go", ".rs"):
            m = _REGEX_SYM[4][1].match(line)
            if m:
                out.append((ln_no, f"{m.group(1)} {m.group(2).strip()[:80]} [L{ln_no}]"))
        elif suf in (".java", ".cs", ".kt", ".rb", ".php", ".c", ".cpp", ".h", ".swift"):
            m = _REGEX_SYM[5][1].match(line)
            if m:
                out.append((ln_no, f"{m.group(1)} {m.group(2)} [L{ln_no}]"))
        elif suf in (".ps1", ".sh"):
            m = _REGEX_SYM[6][1].match(line)
            if m:
                out.append((ln_no, f"function {m.group(1)} [L{ln_no}]"))
    return out


def _file_symbols(p: Path, include_imports: bool = False):
    try:
        if p.stat().st_size > 1_000_000:
            return []
        text = p.read_text(encoding="utf-8", errors="strict")
    except (UnicodeDecodeError, OSError):
        return []
    if p.suffix.lower() == ".py":
        return _py_outline(text, include_imports=include_imports)
    if p.suffix.lower() in CODE_EXTS:
        return _regex_outline(p, text)
    return []


def code_symbols(path: str = "", query: str = "") -> str:
    root = _root()
    if not root:
        return "Önce open_project ile bir proje aç."
    target = root
    if path.strip():
        target, err = _file(path)
        if err:
            return err
        if not target.exists():
            return f"Bulunamadı: {path}"
    rx = None
    if query.strip():
        try:
            rx = re.compile(query.strip(), re.I)
        except re.error:
            rx = re.compile(re.escape(query.strip()), re.I)

    if target.is_file():
        items = _file_symbols(target, include_imports=not rx)
        rel = target.relative_to(root).as_posix()
        lines = []
        for item in items:
            if isinstance(item, str):
                lines.append(item)
            else:
                ln_no, sig = item
                if not rx or rx.search(sig):
                    lines.append(f"{rel}:{ln_no}: {sig}" if rx else sig)
        return f"{rel}\n" + "\n".join(lines) if lines else f"Sembol bulunamadı: {rel}"

    files = [f for f in _project_files(root) if f.suffix.lower() in CODE_EXTS and _under(f, target)]
    if rx:
        hits = []
        for f in files:
            rel = f.relative_to(root).as_posix()
            for item in _file_symbols(f):
                if isinstance(item, tuple):
                    ln_no, sig = item
                    if rx.search(sig):
                        hits.append(f"{rel}:{ln_no}: {sig.strip()}")
                        if len(hits) >= 80:
                            return "\n".join(hits) + "\n(80 sembolde kesildi)"
        return "\n".join(hits) if hits else f"Eşleşen sembol yok: {query}"

    chunks, total, shown_files = [], 0, 0
    for f in files:
        items = [x for x in _file_symbols(f) if isinstance(x, tuple)]
        if not items:
            continue
        rel = f.relative_to(root).as_posix()
        block = f"{rel}:\n" + "\n".join(f"  {sig}" for _, sig in items[:25])
        if len(items) > 25:
            block += f"\n  ... (+{len(items) - 25} sembol)"
        if total + len(block) > 6500 and chunks:
            remaining = len(files) - shown_files
            chunks.append(f"... (+{remaining} dosya daha; daraltmak için path veya query ver)")
            break
        chunks.append(block)
        total += len(block) + 1
        shown_files += 1
    return "\n".join(chunks) if chunks else "Projede kod sembolü bulunamadı."


def code_search(pattern: str, glob: str = "", context: int = 0, max_hits: int = 80) -> str:
    root = _root()
    if not root:
        return "Önce open_project ile bir proje aç."
    try:
        rx = re.compile(pattern, re.I)
    except re.error:
        rx = re.compile(re.escape(pattern), re.I)
    try:
        ctx = max(0, min(3, int(context)))
    except (TypeError, ValueError):
        ctx = 0
    try:
        limit = max(1, min(200, int(max_hits)))
    except (TypeError, ValueError):
        limit = 80
    hits, count = [], 0
    for f in _project_files(root):
        rel = f.relative_to(root).as_posix()
        if glob and not (fnmatch.fnmatch(rel, glob) or fnmatch.fnmatch(f.name, glob)):
            continue
        try:
            if f.stat().st_size > 2_000_000:
                continue
            with open(f, encoding="utf-8", errors="strict") as fh:
                lines = fh.read().splitlines()
        except (UnicodeDecodeError, OSError):
            continue
        for idx, line in enumerate(lines):
            if rx.search(line):
                count += 1
                if ctx > 0:
                    lo = max(0, idx - ctx)
                    hi = min(len(lines), idx + ctx + 1)
                    if hits:
                        hits.append("--")
                    for j in range(lo, hi):
                        sep = ":" if j == idx else "-"
                        hits.append(f"{rel}{sep}{j + 1}{sep} {lines[j].rstrip()[:160]}")
                else:
                    hits.append(f"{rel}:{idx + 1}: {line.strip()[:160]}")
                if count >= limit:
                    return "\n".join(hits) + f"\n({limit} sonuçta kesildi)"
    return "\n".join(hits) or "Eşleşme yok."


def code_read(file: str, start: int = 1, end: int = 200) -> str:
    p, err = _file(file)
    if err:
        return err
    if not p.is_file():
        return f"Dosya yok: {file}"
    text, rerr = _read_checked(p)
    if text is None:
        return rerr
    lines = text.splitlines()
    start, end = max(1, int(start)), min(len(lines), int(end), int(start) + 799)
    body = "\n".join(f"{i}: {lines[i - 1]}" for i in range(start, end + 1))
    more = f"\n... ({len(lines)} satır; devamı için start={end + 1})" if end < len(lines) else ""
    return f"{p.relative_to(_root()).as_posix()} [{start}-{end}]\n{body}{more}"


def code_edit(file: str, old: str, new: str) -> str:
    p, err = _file(file, write=True)
    if err:
        return err
    if not p.exists():
        if old:
            return f"Dosya yok: {file}"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(new)
        syn = _check_syntax(p, new)
        return f"Oluşturuldu: {p.relative_to(_root()).as_posix()} ({len(new.splitlines())} satır){syn}"
    text, rerr = _read_checked(p)
    if text is None:
        return rerr
    updated, rerr = _replace_crlf_safe(text, old, new)
    if updated is None:
        return rerr
    note = _backup_file(_root(), p)
    with open(p, "w", encoding="utf-8", newline="") as fh:
        fh.write(updated)
    rel = p.relative_to(_root()).as_posix()
    diff = list(difflib.unified_diff(text.splitlines(), updated.splitlines(), rel, rel, n=1, lineterm=""))
    syn = _check_syntax(p, updated)
    return "\n".join(diff[:60]) + ("\n..." if len(diff) > 60 else "") + note + syn


def code_patch(edits: str) -> str:
    """Atomik çoklu dosya / çoklu blok yama: tüm adımlar bellekte doğrulanır; biri bile uymazsa diske hiç yazılmaz."""
    root = _root()
    if not root:
        return "Önce open_project ile bir proje aç."
    if STATE["readonly"]:
        return "Bu proje (FRIDAY'in kendi kodu) salt okunur açıldı; düzenlemiyorum."
    if isinstance(edits, str):
        try:
            items = json.loads(edits)
        except ValueError as e:
            return f"Geçersiz JSON edits listesi: {e}"
    elif isinstance(edits, list):
        items = edits
    else:
        return "edits bir JSON listesi olmalı: [{\"file\": ..., \"old\": ..., \"new\": ...}]"
    if not isinstance(items, list) or not items:
        return "edits boş olamaz."
    if len(items) > 50:
        return "Tek yamada en fazla 50 düzenleme yapılabilir."

    originals, staged, order = {}, {}, []
    for idx, item in enumerate(items, 1):
        if not isinstance(item, dict) or not all(k in item for k in ("file", "old", "new")):
            return f"Yama iptal (adım {idx}): her öğede file, old, new alanları olmalı."
        file_arg, old, new = str(item["file"]), str(item["old"]), str(item["new"])
        p, err = _file(file_arg, write=True)
        if err:
            return f"Yama iptal (adım {idx}, {file_arg}): {err}"
        if p not in staged:
            if p.exists():
                raw_t, rerr = _read_checked(p)
                if raw_t is None:
                    return f"Yama iptal (adım {idx}, {file_arg}): {rerr}"
                originals[p] = raw_t
            else:
                originals[p] = None
            staged[p] = originals[p]
            order.append(p)
        cur = staged[p]
        if cur is None:
            if old:
                return f"Yama iptal (adım {idx}, {file_arg}): dosya yok."
            staged[p] = new
        else:
            updated, rerr = _replace_crlf_safe(cur, old, new)
            if updated is None:
                return f"Yama iptal (adım {idx}, {file_arg}): {rerr}"
            staged[p] = updated

    diffs, notes, warns = [], [], []
    for i, p in enumerate(order, 1):
        orig, final = originals[p], staged[p]
        if orig == final:
            continue
        if orig is not None:
            b = _backup_file(root, p, tag=f"p{i}")
            if b:
                notes.append(b.strip())
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(final)
        rel = p.relative_to(root).as_posix()
        if orig is None:
            diffs.append(f"+++ {rel} (oluşturuldu, {len(final.splitlines())} satır)")
        else:
            diffs.extend(difflib.unified_diff(orig.splitlines(), final.splitlines(), rel, rel, n=1, lineterm=""))
        syn = _check_syntax(p, final).strip()
        if syn:
            warns.append(syn)
    head = f"Atomik yama uygulandı ({len(order)} dosya, {len(items)} işlem):"
    body = "\n".join(diffs[:120]) + ("\n..." if len(diffs) > 120 else "")
    tail = "".join("\n" + x for x in notes + warns)
    return f"{head}\n{body}{tail}".strip()


def _is_link_or_junction(p: Path) -> bool:
    if p.is_symlink():
        return True
    is_junc = getattr(os.path, "isjunction", None)
    return bool(callable(is_junc) and is_junc(str(p)))


def _check_copy_tree(src: Path, resolved_root: Path) -> str:
    if _is_link_or_junction(src) or not _under(src.resolve(), resolved_root):
        return "Symlink veya proje dışı bağlantı kopyalanamaz."
    if src.is_dir():
        for dp, dns, fns in os.walk(src):
            dp_p = Path(dp)
            for name in list(dns) + list(fns):
                child = dp_p / name
                try:
                    if _is_link_or_junction(child) or not _under(child.resolve(), resolved_root):
                        return f"Symlink veya proje dışı bağlantı kopyalanamaz: {name}"
                except OSError:
                    return f"Kopyalanamayan bağlantı: {name}"
    return ""


def code_file_op(action: str, path: str, dest: str = "") -> str:
    """Proje içinde klasör oluşturma, taşıma, kopyalama ve geri alınabilir silme (.friday_trash)."""
    root = _root()
    if not root:
        return "Önce open_project ile bir proje aç."
    if STATE["readonly"]:
        return "Bu proje (FRIDAY'in kendi kodu) salt okunur açıldı; düzenlemiyorum."
    act = (action or "").strip().lower()
    if act not in ("mkdir", "move", "copy", "delete"):
        return "Geçersiz işlem. Seçenekler: mkdir, move, copy, delete."
    p, err = _file(path, write=True)
    if err:
        return err
    resolved_root = root.resolve()
    if p == resolved_root or ".git" in p.relative_to(resolved_root).parts:
        return "Proje kökü veya .git üzerinde dosya işlemi yapılamaz."
    rel_p = p.relative_to(resolved_root).as_posix()

    if act == "mkdir":
        p.mkdir(parents=True, exist_ok=True)
        return f"Klasör hazır: {rel_p}"

    if not p.exists():
        return f"Bulunamadı: {rel_p}"

    if act == "delete":
        if p.is_dir() and any(p.iterdir()):
            if CONFIRM and not CONFIRM("klasör silme", rel_p):
                return "Kullanıcı reddetti."
        tdir = resolved_root / TRASH_DIR
        tdir.mkdir(exist_ok=True)
        ts = time.strftime("%Y%m%d-%H%M%S")
        target = tdir / f"{ts}_{p.name}"
        n = 1
        while target.exists():
            n += 1
            target = tdir / f"{ts}_{n}_{p.name}"
        shutil.move(str(p), str(target))
        return f"Silindi (çöp yedeği: {target.relative_to(resolved_root).as_posix()}): {rel_p}"

    if not dest.strip():
        return f"{act} için dest hedef yolu gerekli."
    d, derr = _file(dest, write=True)
    if derr:
        return derr
    if d == resolved_root or ".git" in d.relative_to(resolved_root).parts:
        return "Hedef proje kökü veya .git olamaz."
    rel_d = d.relative_to(resolved_root).as_posix()
    d.parent.mkdir(parents=True, exist_ok=True)
    if act == "copy":
        cerr = _check_copy_tree(p, resolved_root)
        if cerr:
            return cerr
        if p.is_dir():
            if d.exists():
                return f"Hedef klasör zaten var: {rel_d}"
            shutil.copytree(p, d, symlinks=True)
        else:
            shutil.copy2(p, d)
        return f"Kopyalandı: {rel_p} -> {rel_d}"
    shutil.move(str(p), str(d))
    return f"Taşındı: {rel_p} -> {rel_d}"


def _ckpt_path(root: Path) -> Path:
    return root / CKPT_FILE


def _load_ckpts(root: Path) -> list:
    f = _ckpt_path(root)
    if not f.is_file():
        return []
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def code_git(action: str, arg: str = "") -> str:
    """Güvenli yerel git araçları: status, diff, log, branch, checkpoint, rollback, restore, commit."""
    root = _root()
    if not root:
        return "Önce open_project ile bir proje aç."
    if not (root / ".git").exists():
        return "Bu projede .git deposu yok."
    act = (action or "").strip().lower()
    a = (arg or "").strip()
    if a.startswith("-") or "\x00" in a:
        return "Geçersiz argüman ('-' ile başlayamaz)."

    if act == "status":
        code, out, err = _git(root, "status", "-sb")
        return (out or err).strip() if code == 0 else f"Git hatası: {err.strip()}"

    if act == "diff":
        if a:
            p, err = _file(a)
            if err:
                return err
            rel = p.relative_to(root.resolve()).as_posix()
            code, out, err = _git(root, "diff", "--", rel)
        else:
            code, out, err = _git(root, "diff")
        if code != 0:
            return f"Git hatası: {err.strip()}"
        txt = out.strip()
        if not txt:
            return "Çalışma ağacında fark yok."
        return txt if len(txt) <= 6000 else txt[:6000] + "\n...(kısaltıldı)"

    if act == "log":
        code, out, err = _git(root, "log", "-n", "15", "--oneline", "--decorate")
        return out.strip() if code == 0 else f"Git hatası: {err.strip()}"

    if act == "branch":
        if not a:
            code, out, err = _git(root, "branch", "--list")
            return out.strip() if code == 0 else f"Git hatası: {err.strip()}"
        if STATE["readonly"]:
            return "Bu proje (FRIDAY'in kendi kodu) salt okunur açıldı; düzenlemiyorum."
        if ".." in a or not re.fullmatch(r"[A-Za-z0-9._/-]+", a):
            return f"Geçersiz dal adı: {a}"
        chk, _, _ = _git(root, "show-ref", "--verify", f"refs/heads/{a}")
        cmd = ("checkout", a) if chk == 0 else ("checkout", "-b", a)
        code, out, err = _git(root, *cmd)
        return (out + "\n" + err).strip() if code == 0 else f"Git hatası: {err.strip()}"

    if act == "checkpoint":
        if STATE["readonly"]:
            return "Bu proje (FRIDAY'in kendi kodu) salt okunur açıldı; düzenlemiyorum."
        resolved_root = root.resolve()
        tmp_dir = Path(tempfile.mkdtemp(prefix="friday_ckpt_"))
        tmp_idx = tmp_dir / "idx"
        env = dict(os.environ, GIT_INDEX_FILE=str(tmp_idx))
        try:
            r1 = subprocess.run(
                ["git", "-C", str(resolved_root), "add", "-A"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=30, stdin=subprocess.DEVNULL, env=env, creationflags=NOWIN,
            )
            if r1.returncode != 0:
                return f"Git hatası: {(r1.stderr or r1.stdout).strip()}"
            existing_scratch = [n for n in SCRATCH_NAMES if (resolved_root / n).exists()]
            if existing_scratch:
                subprocess.run(
                    ["git", "-C", str(resolved_root), "rm", "-q", "-r", "--cached", "--ignore-unmatch", "--", *existing_scratch],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=30, stdin=subprocess.DEVNULL, env=env, creationflags=NOWIN,
                )
            r2 = subprocess.run(
                ["git", "-C", str(resolved_root), "write-tree"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=30, stdin=subprocess.DEVNULL, env=env, creationflags=NOWIN,
            )
            if r2.returncode != 0:
                return f"Checkpoint alınamadı: {(r2.stderr or r2.stdout).strip()}"
            ref = r2.stdout.strip()
            kind = "tree"
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        ckpts = _load_ckpts(root)
        cid = f"c{len(ckpts) + 1}"
        ckpts.append({"id": cid, "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                      "label": a or "checkpoint", "ref": ref, "kind": kind})
        _ckpt_path(root).write_text(json.dumps(ckpts, ensure_ascii=False, indent=2), encoding="utf-8")
        return f"Checkpoint oluşturuldu: {cid} ({kind}, ref={ref[:10]})"

    if act == "rollback":
        if STATE["readonly"]:
            return "Bu proje (FRIDAY'in kendi kodu) salt okunur açıldı; düzenlemiyorum."
        ckpts = _load_ckpts(root)
        if not ckpts:
            return "Kayıtlı checkpoint yok."
        target_id = a or "last"
        entry = ckpts[-1] if target_id == "last" else next((c for c in ckpts if c["id"] == target_id), None)
        if not entry:
            return f"Checkpoint bulunamadı: {target_id}"
        if CONFIRM and not CONFIRM("git geri alma", f"{entry['id']} ({entry['ref'][:10]})"):
            return "Kullanıcı reddetti."
        resolved_root = root.resolve()
        ref = entry["ref"]
        rt = subprocess.run(
            ["git", "-C", str(resolved_root), "ls-tree", "-r", "-z", "--name-only", ref],
            capture_output=True, timeout=30, stdin=subprocess.DEVNULL, creationflags=NOWIN,
        )
        if rt.returncode != 0:
            return f"Geri alma hatası: {rt.stderr.decode('utf-8', 'replace').strip()}"
        ckpt_files = {x.decode("utf-8", "replace") for x in rt.stdout.split(b"\x00") if x}
        rc = subprocess.run(
            ["git", "-C", str(resolved_root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True, timeout=30, stdin=subprocess.DEVNULL, creationflags=NOWIN,
        )
        if rc.returncode == 0:
            for raw_rel in rc.stdout.split(b"\x00"):
                if not raw_rel:
                    continue
                rel_s = raw_rel.decode("utf-8", "replace")
                top = Path(rel_s).parts[0] if Path(rel_s).parts else ""
                if top in SCRATCH_NAMES or rel_s in ckpt_files:
                    continue
                fp = (resolved_root / rel_s).resolve()
                if _under(fp, resolved_root) and fp.is_file():
                    fp.unlink(missing_ok=True)
        tmp_dir = Path(tempfile.mkdtemp(prefix="friday_rb_"))
        tmp_idx = tmp_dir / "idx"
        env = dict(os.environ, GIT_INDEX_FILE=str(tmp_idx))
        try:
            r_rt = subprocess.run(
                ["git", "-C", str(resolved_root), "read-tree", ref],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=30, stdin=subprocess.DEVNULL, env=env, creationflags=NOWIN,
            )
            if r_rt.returncode != 0:
                return f"Geri alma hatası: {(r_rt.stderr or r_rt.stdout).strip()}"
            r_co = subprocess.run(
                ["git", "-C", str(resolved_root), "checkout-index", "-a", "-f"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=30, stdin=subprocess.DEVNULL, env=env, creationflags=NOWIN,
            )
            if r_co.returncode != 0:
                return f"Geri alma hatası: {(r_co.stderr or r_co.stdout).strip()}"
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        c_head, _, _ = _git(resolved_root, "rev-parse", "--verify", "HEAD")
        if c_head == 0:
            _git(resolved_root, "reset", "--quiet")
        return f"Geri alındı: {entry['id']} ({entry['label']}, ref={entry['ref'][:10]})"

    if act == "restore":
        if STATE["readonly"]:
            return "Bu proje (FRIDAY'in kendi kodu) salt okunur açıldı; düzenlemiyorum."
        if not a:
            return "restore için dosya yolu gerekli."
        p, err = _file(a, write=True)
        if err:
            return err
        rel = p.relative_to(root.resolve()).as_posix()
        if CONFIRM and not CONFIRM("git dosya geri yükleme", rel):
            return "Kullanıcı reddetti."
        code, out, err = _git(root, "checkout", "--", rel)
        return f"Geri yüklendi: {rel}" if code == 0 else f"Git hatası: {err.strip()}"

    if act == "commit":
        if STATE["readonly"]:
            return "Bu proje (FRIDAY'in kendi kodu) salt okunur açıldı; düzenlemiyorum."
        if not a:
            return "commit için mesaj gerekli."
        add_args = ["add", "-A", "--", "."] + [f":!{name}" for name in SCRATCH_NAMES if (root / name).exists()]
        code, _, err = _git(root, *add_args)
        if code != 0:
            return f"Git add hatası: {err.strip()}"
        c2, out2, err2 = _git(root, "commit", "-m", a)
        if c2 != 0:
            msg = (out2 + "\n" + err2).strip()
            return f"Commit yapılamadı: {msg}"
        return out2.strip() or "Commit oluşturuldu."

    return "Geçersiz git işlemi. Seçenekler: status, diff, log, branch, checkpoint, rollback, restore, commit."


def _summary(out, code):
    tail = out.strip().splitlines()
    summ = next((ln for ln in reversed(tail)
                 if re.search(r"\b(Ran \d+|passed|failed|OK|FAILED|error|Test Files|Tests:|test result:)", ln, re.I)), "")
    res = f"{'GEÇTİ' if code == 0 else 'BAŞARISIZ'} (çıkış {code}). {summ.strip()}"
    if code != 0:
        m = re.search(r"(?ms)^(=+\n(?:FAIL|ERROR):.*?)(?=^=+\n|^-+\nRan |\Z)", out) or \
            re.search(r"(?ms)^(_{3,} .*?)(?=^_{3,} |^=+ short test summary|\Z)", out) or \
            re.search(r"(?ms)(FAIL\s+\S+.*)", out) or \
            re.search(r"(?ms)(error\[E\d+\]:.*)", out) or \
            re.search(r"(?ms)(error TS\d+:.*)", out) or \
            re.search(r"(?ms)(Traceback \(most recent call last\):.*)", out)
        tb = (m.group(1) if m else out[-2500:]).strip()
        res += "\nİlk hata:\n" + (tb if len(tb) <= 3000 else tb[:900] + "\n...\n" + tb[-1900:])
    return res


def _unquote_arg(a: str) -> str:
    if len(a) >= 2 and a[0] == a[-1] and a[0] in ('"', "'"):
        return a[1:-1]
    return a


def run_tests(cmd: str = "") -> str:
    root = _root()
    if not root:
        return "Önce open_project ile bir proje aç."
    if cmd.strip():
        if re.search(r"[;&|`<>]|\$\(", cmd):
            return "Tek bir komut ver (; & | > gibi zincir/yönlendirme yok)."
        args = [x for x in (_unquote_arg(a) for a in shlex.split(cmd, posix=os.name != "nt")) if x]
        if not args:
            return "Geçersiz veya boş komut."
        if args[0].lower() in ("python", "python3", "py"):
            args[0] = sys.executable
    else:
        args = _guess_test(root)
    line = " ".join(args)
    if DESTRUCTIVE.search(line) and not (CONFIRM and CONFIRM("proje komutu", line)):
        return "Bu komut dosya silebilir/geri alınamaz; onay olmadan çalıştırmıyorum."
    exe = shutil.which(args[0]) or args[0]
    # .pyc yazılmaz: code_edit'ten hemen sonraki koşu, bir önceki koşunun bayt kodunu (aynı saniye + aynı boyut)
    # güncel sanıp düzeltilmiş dosyanın eski halini test ediyordu
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = None
    try:
        proc = subprocess.Popen(
            [exe, *args[1:]],
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            env=env,
            creationflags=NOWIN,
        )
        stdout, stderr = proc.communicate(timeout=TIMEOUT)
    except FileNotFoundError:
        return f"Komut bulunamadı: {args[0]}"
    except subprocess.TimeoutExpired:
        if proc is not None:
            if os.name == "nt":
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        capture_output=True, timeout=10, creationflags=NOWIN,
                    )
                except (OSError, subprocess.SubprocessError):
                    pass
            try:
                proc.kill()
            except OSError:
                pass
            for pipe in (proc.stdout, proc.stderr):
                try:
                    if pipe:
                        pipe.close()
                except OSError:
                    pass
            try:
                proc.wait(timeout=3)
            except (OSError, subprocess.SubprocessError):
                pass
        return f"Zaman aşımı ({TIMEOUT} s): {line}"
    except OSError as e:
        return f"Komut çalıştırılamadı ({args[0]}): {e}"
    return f"$ {line}\n" + _summary((stdout or "") + "\n" + (stderr or ""), proc.returncode)


def code_task(goal: str = "", done: str = "", note: str = "") -> str:
    """goal: yeni plan (satır başına bir adım ya da tek hedef); done: biten adım numarası(ları) '1,2'; note: ilerleme notu."""
    root = _root()
    if not root:
        return "Önce open_project ile bir proje aç."
    f = root / TASK_FILE
    if goal.strip() and not STATE["readonly"]:
        steps = [s.strip(" -*0123456789.)") for s in goal.strip().splitlines() if s.strip()]
        title = steps[0]
        steps = steps[1:] or ["Kodu incele (code_search/code_read)", "Değişikliği yap (code_edit)",
                              "run_tests ile doğrula", "Özetle"]
        f.write_text(f"# Görev: {title}\n" + "".join(f"- [ ] {s}\n" for s in steps), encoding="utf-8")
    if note.strip() and not STATE["readonly"]:
        if not f.is_file():
            f.write_text("# Görev: Genel\n- [ ] İlerle\n", encoding="utf-8")
        cur = _read_text(f).rstrip()
        entry = f"- [{time.strftime('%H:%M')}] {note.strip()}"
        if "## Notlar" in cur:
            cur = cur + "\n" + entry + "\n"
        else:
            cur = cur + "\n\n## Notlar\n" + entry + "\n"
        f.write_text(cur, encoding="utf-8")
    if not f.is_file():
        return "Açık görev yok; code_task(goal) ile başlat."
    lines = _read_text(f).splitlines()
    if done.strip() and not STATE["readonly"]:
        nums = {int(n) for n in re.findall(r"\d+", done)}
        k = 0
        for i, ln in enumerate(lines):
            if ln.startswith("- [") and not re.match(r"^- \[\d\d:\d\d\]", ln):
                k += 1
                if k in nums:
                    lines[i] = "- [x]" + ln[5:]
        f.write_text("\n".join(lines) + "\n", encoding="utf-8")
    items = [ln for ln in lines if ln.startswith("- [") and not re.match(r"^- \[\d\d:\d\d\]", ln)]
    notes = [ln for ln in lines if re.match(r"^- \[\d\d:\d\d\]", ln)][-8:]
    plan = [lines[0]] + [f"{i}. {ln[2:]}" for i, ln in enumerate(items, 1)]
    nxt = next((f"{i}. {ln[6:]}" for i, ln in enumerate(items, 1) if ln.startswith("- [ ]")), None)
    if notes:
        plan.append("Notlar:")
        plan.extend(notes)
    return "\n".join(plan) + (f"\nSıradaki adım: {nxt}" if nxt else "\nTüm adımlar bitti.")


def project_snapshot(max_symbols_chars: int = 4000) -> str:
    """Aktif proje hakkında codeagent / ask_coder için kısa teknik özet."""
    root = _root()
    if not root:
        return "Aktif proje yok."
    parts = [open_project(str(root), depth=2)]
    syms = code_symbols()
    if syms:
        parts.append("Sembol Haritası:\n" + (syms[:max_symbols_chars] + ("\n..." if len(syms) > max_symbols_chars else "")))
    if (root / TASK_FILE).is_file():
        parts.append("Mevcut Görev:\n" + code_task())
    return "\n\n".join(parts)


def code_autopilot(goal: str, verify_cmd: str = "", background: bool = False) -> str:
    """Büyük çok-adımlı kodlama görevlerini planla-uygula-doğrula-onar döngüsüyle yerel olarak yürütür."""
    import codeagent
    return codeagent.run_autopilot(goal, verify_cmd=verify_cmd, background=bool(background))


TOOLS = {
    "open_project": open_project, "code_symbols": code_symbols, "code_search": code_search,
    "code_read": code_read, "code_edit": code_edit, "code_patch": code_patch,
    "code_file_op": code_file_op, "code_git": code_git, "run_tests": run_tests,
    "code_task": code_task, "code_autopilot": code_autopilot,
}
_S, _I, _B = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}


def _spec(name, desc, props, req):
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": props, "required": req}}}


TOOL_SPECS = [
    _spec("open_project", "Kod projesini aç ve haritasını çıkar", {"path": _S, "depth": _I}, ["path"]),
    _spec("code_symbols", "AST/sembol haritası ve tanım arama (dosya:satır)", {"path": _S, "query": _S}, []),
    _spec("code_search", "Projede regex ara (gitignore uyumlu, bağlam satırlı)",
          {"pattern": _S, "glob": _S, "context": _I, "max_hits": _I}, ["pattern"]),
    _spec("code_read", "Proje dosyası oku (800 satıra kadar)", {"file": _S, "start": _I, "end": _I}, ["file"]),
    _spec("code_edit", "Dosyada birebir old->new değiştir (sözdizimi + diff)", {"file": _S, "old": _S, "new": _S},
          ["file", "old", "new"]),
    _spec("code_patch", "Atomik çoklu dosya/blok JSON yaması: [{file, old, new}]", {"edits": _S}, ["edits"]),
    _spec("code_file_op", "Dosya/klasör işlemi (mkdir|move|copy|delete -> çöp yedeği)",
          {"action": {"type": "string", "enum": ["mkdir", "move", "copy", "delete"]}, "path": _S, "dest": _S},
          ["action", "path"]),
    _spec("code_git", "Git işlemi (status|diff|log|branch|checkpoint|rollback|restore|commit)",
          {"action": {"type": "string", "enum": ["status", "diff", "log", "branch", "checkpoint", "rollback", "restore", "commit"]},
           "arg": _S}, ["action"]),
    _spec("run_tests", "Proje testlerini çalıştır", {"cmd": _S}, []),
    _spec("code_task", "Görev planı/notları: goal=plan, done=biten no, note=not ekle",
          {"goal": _S, "done": _S, "note": _S}, []),
    _spec("code_autopilot", "Büyük çok dosyalı görev için yerel otonom plan-kod-test-onarım döngüsü",
          {"goal": _S, "verify_cmd": _S, "background": _B}, ["goal"]),
]
