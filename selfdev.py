"""FRIDAY'in kendini geliştirme hattı (idle.py "proposal" işi kullanır).

Sabit bir boru hattı: beyin sadece metin (diff) üretir; git ve testleri BU modül çalıştırır, beyne kabuk/araç verilmez.
  1) repo_index / sources: beyne gerçek kodu gösterir (dosya listesi + üst düzey def/class, seçilen fonksiyon kaynağı).
  2) check_diff: yolları denetler (sadece izlenen dosyalar; .gitignore, gizli dosyalar, repo dışı yasak) + git apply --check.
  3) sandbox_test: canlı ağacın DIŞINDA bir git worktree'de diff uygulanır, test paketi geçici FRIDAY_DB ile koşar.
     Ortama bağlı (model dosyası yok vb.) hatalar sayılmasın diye aynı commit'in temiz hali de koşulur; sadece YENİ
     bozulan test varsa başarısız.
  4) apply: sahip "Onayla"ya basınca canlı ağaca tek commit. revert: "Geri al" -> git revert. Push, yeniden başlatma yok.
"""
import ast
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).parent
TEST_TIMEOUT = int(os.environ.get("FRIDAY_SELFDEV_TIMEOUT", "600"))
TEST_CMD = [sys.executable, "-m", "unittest", "discover", "-s", "eval", "-p", "test_*.py"]
FORBIDDEN = re.compile(r"(^|/)\.git(ignore|attributes|modules)?(/|$)|token|credential|secret|\.env|\.db$|\.npy$|"
                       r"\.pem$|\.key$", re.I)
NOWIN = 0x08000000 if os.name == "nt" else 0
_baseline = {}  # HEAD sha -> temiz koşunun bozuk test kümesi


def git(repo, *args, input=None, timeout=60):
    # stdin bayt olarak verilir: Windows'ta metin kipi \n'yi \r\n'ye çevirip diff'i bozar.
    r = subprocess.run(["git", "-C", str(repo), "-c", "core.quotePath=false", *args],
                       input=input.encode("utf-8") if input else None,
                       capture_output=True, timeout=timeout, creationflags=NOWIN)
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace").strip()


def tracked(repo):
    code, out = git(repo, "ls-files")
    return set(out.splitlines()) if code == 0 else set()


# --- 1) beyne kod göstermek ------------------------------------------------------------------------------------
def _defs(path):
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError, OSError):
        return []
    return [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]


def repo_index(repo=None, limit=6000):
    """Kısa kod haritası: her izlenen .py dosyası ve üst düzey def/class adları (testler hariç)."""
    repo = Path(repo or REPO)
    lines = []
    for f in sorted(tracked(repo)):
        if f.endswith(".py") and "/" not in f:
            lines.append(f"{f}: " + ", ".join(_defs(repo / f)))
    return "\n".join(lines)[:limit]


def sources(repo, picks, limit=3500):
    """picks: [(dosya, fonksiyon)] -> en çok 2 gerçek fonksiyonun kaynağı (satır numarası başlığıyla)."""
    repo = Path(repo or REPO)
    names, out = tracked(repo), []
    for f, name in picks[:2]:
        if f not in names or not f.endswith(".py"):
            continue
        text = (repo / f).read_text(encoding="utf-8")
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name:
                seg = "\n".join(text.splitlines()[n.lineno - 1 - len(n.decorator_list):n.end_lineno])
                out.append(f"### {f} (satır {n.lineno}-{n.end_lineno}) {name}\n{seg[:limit]}")
                break
    return out


def parse_picks(text, repo=None):
    """Beyin cevabındaki 'dosya.py:fonksiyon' çiftleri (sadece gerçekten var olanlar, en çok 2)."""
    repo = Path(repo or REPO)
    names, picks = tracked(repo), []
    for f, name in re.findall(r"([\w/]+\.py)\s*[:#]\s*(\w+)", text):
        if f in names and name in _defs(repo / f) and (f, name) not in picks:
            picks.append((f, name))
    return picks[:2]


_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_META_RE = re.compile(r"(?:rename|copy) (?:from|to) |new file mode|deleted file mode|old mode|new mode|GIT binary|index [0-9a-f]+\.\.")


def _parse_diff_git(line: str) -> tuple[str, ...]:
    rest = line[len("diff --git "):]
    if rest.startswith("a/") and " b/" in rest:
        n = len(rest)
        if n % 2 == 1:
            mid = n // 2
            if rest[mid] == " " and rest[:mid].startswith("a/") and rest[mid + 1:].startswith("b/"):
                p1, p2 = rest[2:mid], rest[mid + 3:]
                if p1 == p2:
                    return (p1,)
        idx = rest.rfind(" b/")
        if idx != -1:
            return (rest[2:idx], rest[idx + 3:])
    return ()


def _parse_header_path(line: str) -> str:
    raw = line[4:].split("\t", 1)[0].strip()
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        raw = raw[1:-1]
    if raw == "/dev/null":
        return raw
    if raw.startswith(("a/", "b/")):
        return raw[2:]
    return raw


# --- 2) diff denetimi -----------------------------------------------------------------------------------------
def diff_paths(diff):
    paths = set()
    lines = diff.splitlines()
    in_hunk = False
    old_rem = new_rem = 0
    for i, line in enumerate(lines):
        if in_hunk:
            if line.startswith("diff --git ") or _META_RE.match(line):
                in_hunk = False
            elif old_rem <= 0 and new_rem <= 0 and line.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
                in_hunk = False
            elif line.startswith(" "):
                old_rem -= 1
                new_rem -= 1
                continue
            elif line.startswith("-"):
                old_rem -= 1
                continue
            elif line.startswith("+"):
                new_rem -= 1
                continue
            elif line.startswith("\\"):
                continue
            else:
                in_hunk = False
        hm = _HUNK_RE.match(line)
        if hm:
            old_rem = int(hm.group(2) if hm.group(2) is not None else 1)
            new_rem = int(hm.group(4) if hm.group(4) is not None else 1)
            in_hunk = True
            continue
        if line.startswith("diff --git "):
            paths.update(p for p in _parse_diff_git(line) if p)
        elif line.startswith(("--- ", "+++ ")):
            p = _parse_header_path(line)
            if p:
                paths.add(p)
        if re.match(r"(rename|copy) (from|to) |new file mode|deleted file mode|old mode|new mode|GIT binary", line):
            paths.add("\0özel")
    return paths


def check_diff(repo, diff):
    """Hata metni ya da None. Sadece izlenen, var olan, yasak olmayan dosyalara dokunan ve uygulanabilen diff geçer."""
    repo = Path(repo or REPO)
    if not diff or not diff.strip():
        return "Diff boş."
    paths = diff_paths(diff)
    if not paths:
        return "Diff'te dosya yolu yok."
    names = tracked(repo)
    for p in paths:
        if p == "\0özel":
            return "Yeni dosya/silme/yeniden adlandırma/mod değişikliği kabul edilmez."
        if p == "/dev/null" or p.startswith(("/", "\\")) or ":" in p or ".." in p.split("/") or FORBIDDEN.search(p):
            return f"Yasak yol: {p}"
        if p not in names:
            return f"Var olmayan ya da izlenmeyen dosya: {p}"
    code, out = git(repo, "apply", "--check", "--recount", "-", input=_nl(repo, diff))
    return None if code == 0 else "git apply --check başarısız: " + out[:500]


def _nl(repo, diff):
    """Diff'in gövde satırlarını hedef dosyanın satır sonuna uydurur (FRIDAY dosyaları CRLF, beyin LF yazar)."""
    out, crlf = [], False
    lines = diff.replace("\r\n", "\n").split("\n")
    in_hunk = False
    old_rem = new_rem = 0
    for i, line in enumerate(lines):
        if in_hunk:
            if line.startswith("diff --git ") or _META_RE.match(line):
                in_hunk = False
            elif old_rem <= 0 and new_rem <= 0 and line.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
                in_hunk = False
            elif line.startswith(" "):
                old_rem -= 1
                new_rem -= 1
                if crlf:
                    line += "\r"
                out.append(line)
                continue
            elif line.startswith("-"):
                old_rem -= 1
                if crlf:
                    line += "\r"
                out.append(line)
                continue
            elif line.startswith("+"):
                new_rem -= 1
                if crlf:
                    line += "\r"
                out.append(line)
                continue
            elif line.startswith("\\"):
                out.append(line)
                continue
            else:
                in_hunk = False
        hm = _HUNK_RE.match(line)
        if hm:
            old_rem = int(hm.group(2) if hm.group(2) is not None else 1)
            new_rem = int(hm.group(4) if hm.group(4) is not None else 1)
            in_hunk = True
        elif line.startswith("+++ "):
            p = _parse_header_path(line)
            try:
                crlf = b"\r\n" in (Path(repo) / p).read_bytes()[:4096]
            except OSError:
                crlf = False
        out.append(line)
    text = "\n".join(out)
    return text if text.endswith("\n") else text + "\n"


# --- 3) kum havuzu testi --------------------------------------------------------------------------------------
def _run_tests(tree, tmp, timeout):
    env = {k: v for k, v in os.environ.items() if not k.startswith("FRIDAY_")}
    env["FRIDAY_DB"] = str(Path(tmp) / "sandbox.db")  # ASLA gerçek memory.db değil
    env["FRIDAY_IDLE"] = "0"
    env["PYTHONIOENCODING"] = "utf-8"
    # .pyc yazılmaz: temiz koşunun bıraktığı bayt kodu, aynı saniyede uygulanan ve dosya boyutunu değiştirmeyen bir
    # diff'ten sonra hâlâ "güncel" sayılıyor (pyc sadece mtime saniyesi + boyuta bakar), bozuk diff "geçti" çıkıyordu
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        r = subprocess.run(TEST_CMD, cwd=tree, env=env, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, creationflags=NOWIN)
    except subprocess.TimeoutExpired:
        return None, f"Testler {timeout} sn içinde bitmedi."
    out = r.stdout + r.stderr
    bad = set(re.findall(r"^(?:ERROR|FAIL): (.+)$", out, re.M))
    if r.returncode != 0 and not bad:
        bad.add(f"exit_code_{r.returncode}")
    ran = re.search(r"^Ran \d+ tests?.*$", out, re.M)
    status = re.search(r"^(OK|FAILED).*$", out, re.M)
    summary = " ".join(x.group(0) for x in (ran, status) if x) or out[-300:]
    return bad, summary


def sandbox_test(repo, diff, timeout=None):
    """(geçti_mi, özet). Canlı ağaca dokunmaz: geçici dizinde worktree açar, orada uygular ve test eder."""
    repo, timeout = Path(repo or REPO), timeout or TEST_TIMEOUT
    tmp = tempfile.mkdtemp(prefix="friday_sandbox_")
    tree = Path(tmp) / "wt"
    try:
        code, out = git(repo, "worktree", "add", "--detach", str(tree), "HEAD")
        if code:
            return False, "Kum havuzu açılamadı: " + out[:300]
        _, head = git(repo, "rev-parse", "HEAD")
        if head not in _baseline:
            base, _ = _run_tests(tree, tmp, timeout)
            if base is None:
                return False, "Temiz testler zaman aşımına uğradı."
            _baseline[head] = base
        code, out = git(tree, "apply", "--recount", "-", input=_nl(repo, diff))
        if code:
            return False, "Kum havuzunda uygulanamadı: " + out[:300]
        bad, summary = _run_tests(tree, tmp, timeout)
        if bad is None:
            return False, summary
        new = sorted(bad - _baseline[head])
        if new:
            return False, "Yeni bozulan testler: " + "; ".join(new[:5]) + f" ({summary})"
        old = len(bad & _baseline[head])
        return True, summary + (f" (yeni bozulan yok; {old} test temiz halde de ortam yüzünden bozuk)" if old else "")
    finally:
        git(repo, "worktree", "remove", "--force", str(tree))
        git(repo, "worktree", "prune")
        shutil.rmtree(tmp, ignore_errors=True)


# --- 4) uygula / geri al --------------------------------------------------------------------------------------
def apply(repo, diff, message):
    """(sha, None) ya da (None, hata). Sadece diff'in dosyalarını commit'ler; başka bekleyen değişikliğe dokunmaz."""
    repo = Path(repo or REPO)
    err = check_diff(repo, diff)
    if err:
        return None, err
    files = sorted(diff_paths(diff))
    code, out = git(repo, "diff", "--quiet", "HEAD", "--", *files)
    if code:
        return None, "Bu dosyalarda commit'lenmemiş değişiklik var, uygulamadım: " + ", ".join(files)
    code, out = git(repo, "apply", "--recount", "-", input=_nl(repo, diff))
    if code:
        return None, "Uygulanamadı: " + out[:300]
    code, out = git(repo, "commit", "-m", message, "--", *files)
    if code:
        git(repo, "checkout", "HEAD", "--", *files)
        return None, "Commit başarısız: " + out[:300]
    return git(repo, "rev-parse", "HEAD")[1], None


def revert(repo, sha):
    """None ya da hata metni. Uygulanmış öneriyi yeni bir geri alma commit'iyle geri alır."""
    repo = Path(repo or REPO)
    if not re.fullmatch(r"[0-9a-f]{7,40}", sha or ""):
        return "Geçersiz commit."
    code, out = git(repo, "revert", "--no-edit", sha)
    if code:
        git(repo, "revert", "--abort")
        return "Geri alınamadı: " + out[:300]
    return None
