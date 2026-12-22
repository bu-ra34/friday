"""Yerel Beceri (Skill) sistemi, SOUL.md kişilik/kural dosyası ve Çalışma Alanları (Workspaces).

%100 yerel ve standart Python kütüphanesiyle çalışır:
- `SOUL.md`: Kullanıcının asistan kişiliği, üslup ve iş kurallarını tanımladığı dosya (opsiyonel).
- `skills/<slug>/SKILL.md`: İsteğe bağlı YAML ön-bilgili (`---`) yeniden kullanılabilir talimat modülleri.
- `data/workspace.json`: Aktif çalışma alanı (`genel`, `muhasebe`, `satis`, `kodlama`, `kisisel` veya özel).
"""
import json
import re
import unicodedata
from pathlib import Path

BASE = Path(__file__).parent
SKILLS_DIR = BASE / "skills"
SOUL_FILE = BASE / "SOUL.md"
WORKSPACE_FILE = BASE / "data" / "workspace.json"
PRESET_WORKSPACES = ("genel", "muhasebe", "satis", "kodlama", "kisisel")

SECTION = "skills"
HINTS = (
    r"beceri\w*|skill\w*|çalışma alan\w*|calisma alan\w*|workspace\w*|"
    r"mod(?:a|una) geç\w*|alan(?:a|ına) geç\w*|soul\.md|talimat kaydet|"
    r"kural kaydet|muhasebe modu|satış modu|kodlama modu|kişisel mod"
)
GUIDE = (
    "Beceriler ve Çalışma Alanı: kayıtlı becerileri görmek için skill_list, yeni beceri/talimat "
    "kaydetmek için skill_save, çalışma alanını (genel/muhasebe/satis/kodlama/kisisel) "
    "değiştirmek için workspace_switch kullan."
)

_FOLD = str.maketrans("çğıöşüâîû", "cgiosuaiu")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_MEM_WORKSPACES: dict[str, str] = {}
MAX_SOUL_CHARS = 4000


def _fold_tr(text: str) -> str:
    s = unicodedata.normalize("NFC", text or "")
    s = s.replace("İ", "i").replace("I", "ı").casefold().replace("i\u0307", "i")
    s = s.translate(_FOLD).replace("ı", "i")
    return "".join(ch for ch in unicodedata.normalize("NFKD", s) if unicodedata.category(ch) != "Mn")


def _normalize_workspace(name: str) -> str:
    folded = _fold_tr(str(name or "").strip())
    slug = re.sub(r"[^a-z0-9_-]+", "-", folded).strip("_-")
    slug = slug[:32].strip("_-")
    return slug or "genel"


def get_active_workspace() -> str:
    """Aktif çalışma alanını döndürür; dosya yoksa veya bozuksa 'genel'e düşer."""
    wf = Path(WORKSPACE_FILE)
    key = str(wf)
    try:
        if wf.is_file():
            data = json.loads(wf.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("active"):
                return _normalize_workspace(str(data["active"]))
            if isinstance(data, str) and data.strip():
                return _normalize_workspace(data)
    except (OSError, ValueError, TypeError):
        pass
    return _MEM_WORKSPACES.get(key, "genel")


def set_active_workspace(name: str) -> str:
    """Çalışma alanını normalize edip workspace.json'a yazar; yazılamazsa bellekte tutar."""
    slug = _normalize_workspace(name)
    wf = Path(WORKSPACE_FILE)
    key = str(wf)
    _MEM_WORKSPACES[key] = slug
    try:
        wf.parent.mkdir(parents=True, exist_ok=True)
        wf.write_text(json.dumps({"active": slug}, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return slug


def list_workspaces() -> dict:
    """Aktif çalışma alanını ve hazır çalışma alanı listesini döndürür."""
    return {
        "active": get_active_workspace(),
        "presets": list(PRESET_WORKSPACES),
    }


def read_soul(max_chars: int = 1200) -> str:
    """SOUL.md içeriğini okur; dosya yoksa veya okunamazsa boş metin döndürür."""
    sf = Path(SOUL_FILE)
    try:
        if not sf.is_file():
            return ""
        text = sf.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""
    if not text:
        return ""
    lim = int(max_chars or 0)
    if lim > 0 and len(text) > lim:
        if lim > 3:
            return text[:lim - 3].rstrip() + "..."
        return text[:lim]
    return text


def write_soul(text: str) -> str:
    """SOUL.md dosyasını yazar ve kısa durum/özet döndürür."""
    sf = Path(SOUL_FILE)
    content = str(text or "").strip()
    if len(content) > MAX_SOUL_CHARS:
        content = content[:MAX_SOUL_CHARS].rstrip()
    sf.parent.mkdir(parents=True, exist_ok=True)
    sf.write_text(content + ("\n" if content else ""), encoding="utf-8")
    if not content:
        return "SOUL.md temizlendi (boş)."
    excerpt = " ".join(content.split())[:140]
    return f"SOUL.md kaydedildi ({len(content)} karakter): {excerpt}"


def _unquote(val: str) -> str:
    s = str(val or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("\"", "'"):
        return s[1:-1]
    return s


def _parse_triggers(raw) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        items = [_unquote(str(x)) for x in raw]
    else:
        s = str(raw or "").strip()
        if s.lower() in ("null", "~", "none"):
            return []
        if s.startswith("[") and s.endswith("]"):
            s = s[1:-1]
        items = [_unquote(part) for part in s.split(",")]
    return [x for x in items if x]


def parse_skill_md(path: Path) -> dict:
    """SKILL.md dosyasını isteğe bağlı YAML frontmatter (---) ile ayrıştırır."""
    p = Path(path)
    raw = p.read_text(encoding="utf-8").lstrip("\ufeff").replace("\r\n", "\n")
    slug = p.parent.name
    meta: dict[str, object] = {}
    body = raw.strip()

    lines = raw.split("\n")
    if lines and lines[0].strip() == "---":
        end_idx = None
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                end_idx = i
                break
        if end_idx is not None:
            fm_lines = lines[1:end_idx]
            body = "\n".join(lines[end_idx + 1:]).strip()
            cur_list_key = None
            cur_block_key = None
            for line in fm_lines:
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                if cur_block_key is not None and line[:1] in (" ", "\t"):
                    prev = str(meta.get(cur_block_key) or "")
                    meta[cur_block_key] = f"{prev} {stripped}".strip() if prev else stripped
                    continue
                if cur_list_key and stripped.startswith("- "):
                    meta.setdefault(cur_list_key, [])
                    if isinstance(meta[cur_list_key], list):
                        meta[cur_list_key].append(_unquote(stripped[2:]))
                    continue
                if line[:1] in (" ", "\t"):
                    continue
                cur_list_key = None
                cur_block_key = None
                if ":" in line:
                    k, v = line.split(":", 1)
                    key = k.strip().lower()
                    val = v.strip()
                    if val in ("|", "|-", ">", ">-"):
                        meta[key] = ""
                        cur_block_key = key
                    elif not val:
                        meta[key] = []
                        cur_list_key = key
                    elif val.lower() in ("null", "~"):
                        meta[key] = ""
                    else:
                        meta[key] = _unquote(val)

    name = str(meta.get("name") or slug).strip()
    desc = str(meta.get("description") or "").strip()
    if not desc and body:
        for bl in body.splitlines():
            cand = bl.strip().lstrip("#").strip()
            if cand:
                desc = cand[:160]
                break
    triggers = _parse_triggers(meta.get("triggers", ""))
    ws_raw = str(meta.get("workspace") or "").strip()
    workspace = _normalize_workspace(ws_raw) if ws_raw else ""

    return {
        "slug": slug,
        "name": name,
        "description": desc,
        "triggers": triggers,
        "workspace": workspace,
        "body": body,
        "path": str(p),
    }


def list_skills_data(workspace: str = "") -> list[dict]:
    """SKILLS_DIR/*/SKILL.md dosyalarını slug sırasıyla okur."""
    sdir = Path(SKILLS_DIR)
    if not sdir.is_dir():
        return []
    ws_raw = str(workspace or "").strip()
    ws_filter = "" if not ws_raw or _fold_tr(ws_raw) in ("tumu", "all") else _normalize_workspace(ws_raw)

    items: list[dict] = []
    candidates = sorted(
        (p / "SKILL.md" for p in sdir.iterdir() if p.is_dir() and (p / "SKILL.md").is_file()),
        key=lambda p: p.parent.name,
    )
    for skill_file in candidates:
        try:
            parsed = parse_skill_md(skill_file)
        except (OSError, UnicodeDecodeError):
            continue
        if ws_filter:
            sws = parsed.get("workspace") or ""
            if ws_filter == "genel":
                if sws not in ("", "genel"):
                    continue
            elif sws != ws_filter:
                continue
        items.append(parsed)
    return items


def _single_line(val) -> str:
    return " ".join(str(val or "").replace("\r", " ").replace("\n", " ").split())


def save_skill_data(slug: str, title: str, instructions: str, triggers: str = "", workspace: str = "") -> dict:
    """Slug doğrulaması yapar ve SKILLS_DIR/<slug>/SKILL.md dosyasını yazar."""
    clean_slug = str(slug or "").strip()
    if not _SLUG_RE.fullmatch(clean_slug):
        raise ValueError(
            "Geçersiz beceri slug'ı: yalnızca küçük harf, rakam, '-' ve '_' içerebilir (1-48 karakter)."
        )
    clean_title = _single_line(title) or clean_slug
    clean_body = str(instructions or "").strip()
    if not clean_body:
        raise ValueError("Beceri talimatları boş olamaz.")

    if isinstance(triggers, list):
        trig_list = [_single_line(x) for x in triggers]
    else:
        trig_list = [_single_line(t) for t in _parse_triggers(_single_line(triggers))]
    trig_list = [t for t in trig_list if t]
    ws_input = _single_line(workspace)
    ws_clean = _normalize_workspace(ws_input) if ws_input else "genel"
    first_desc = ""
    for line in clean_body.splitlines():
        cand = _single_line(line.strip().lstrip("#"))
        if cand:
            first_desc = cand[:160]
            break

    fm_lines = [
        "---",
        f"name: {clean_title}",
        f"description: {first_desc or clean_title}",
        f"triggers: {', '.join(trig_list)}",
        f"workspace: {ws_clean}",
        "---",
        "",
        clean_body,
        "",
    ]
    target = Path(SKILLS_DIR) / clean_slug / "SKILL.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(fm_lines), encoding="utf-8")
    return parse_skill_md(target)


def prompt_context(user_text: str = "", workspace: str = "") -> str:
    """Sistem istemi için kompakt bağlam üretir (en fazla 1800 karakter)."""
    ws = _normalize_workspace(workspace) if str(workspace or "").strip() else get_active_workspace()
    parts: list[str] = []

    if ws != "genel":
        parts.append(f"[Aktif Çalışma Alanı: {ws}]")

    soul = read_soul(max_chars=1200)
    if soul:
        parts.append(f"[SOUL.md]\n{soul}")

    all_skills = list_skills_data()
    if all_skills:
        folded_user = _fold_tr(user_text)
        trig_hits: list[dict] = []
        ws_hits: list[dict] = []
        for sk in all_skills:
            triggers = sk.get("triggers") or []
            matched_trig = bool(
                folded_user and any((ft := _fold_tr(t)) and ft in folded_user for t in triggers if str(t).strip())
            )
            sws = sk.get("workspace") or ""
            matched_ws = ws != "genel" and sws == ws
            if matched_trig:
                trig_hits.append(sk)
            elif matched_ws:
                ws_hits.append(sk)

        selected = trig_hits + ws_hits
        if selected:
            skill_lines = ["[Aktif Beceriler]"]
            for sk in selected[:5]:
                snippet = " ".join((sk.get("body") or sk.get("description") or "").split())[:260]
                skill_lines.append(f"- {sk['name']} ({sk['slug']}): {snippet}")
            parts.append("\n".join(skill_lines))

    if not parts:
        return ""

    out = "\n\n".join(parts).strip()
    if len(out) > 1800:
        out = out[:1797].rstrip() + "..."
    return out


def triggered_context(user_text: str, workspace: str = "") -> str:
    """Bu mesajın tetiklediği beceriler (çalışma alanından zaten gelenler hariç), en fazla 5 ve 900 karakter.
    Sistem istemine değil kullanıcı mesajına eklenir: sistem istemi turdan tura değişirse sunucu araç tanımlarını
    ve bütün geçmişi baştan okur (istem önbelleği). Tetik yoksa boş metin."""
    folded_user = _fold_tr(user_text)
    if not folded_user:
        return ""
    ws = _normalize_workspace(workspace) if str(workspace or "").strip() else get_active_workspace()
    lines = []
    for sk in list_skills_data():
        if ws != "genel" and (sk.get("workspace") or "") == ws:
            continue  # sistem isteminde zaten var
        if any((ft := _fold_tr(t)) and ft in folded_user for t in (sk.get("triggers") or []) if str(t).strip()):
            snippet = " ".join((sk.get("body") or sk.get("description") or "").split())[:260]
            lines.append(f"- {sk['name']} ({sk['slug']}): {snippet}")
        if len(lines) >= 5:
            break
    if not lines:
        return ""
    out = "[Bu mesaja uyan beceriler]\n" + "\n".join(lines)
    return out if len(out) <= 900 else out[:897].rstrip() + "..."


# --- FRIDAY Araçları ---
def skill_list() -> str:
    """Kayıtlı yerel becerileri (SKILL.md) ve aktif çalışma alanını listeler."""
    ws = get_active_workspace()
    items = list_skills_data()
    if not items:
        return f"Aktif çalışma alanı: {ws}. Henüz kayıtlı beceri (SKILL.md) yok."
    lines = [f"Aktif çalışma alanı: {ws}", "Kayıtlı beceriler:"]
    for sk in items:
        trig = ", ".join(sk.get("triggers") or []) or "-"
        sws = sk.get("workspace") or "genel"
        lines.append(f"- [{sk['slug']}] {sk['name']} (alan={sws}, tetik={trig}): {sk['description']}")
    return "\n".join(lines)


def skill_save(slug: str, title: str, instructions: str, triggers: str = "", workspace: str = "") -> str:
    """Yeni bir yerel beceri (SKILL.md) oluşturur veya günceller."""
    try:
        saved = save_skill_data(slug, title, instructions, triggers=triggers, workspace=workspace)
        return (
            f"Beceri kaydedildi: {saved['name']} (slug={saved['slug']}, "
            f"alan={saved['workspace'] or 'genel'})."
        )
    except Exception as e:
        return f"Hata: {e}"


def workspace_switch(name: str) -> str:
    """Aktif çalışma alanını değiştirir (ör. genel, muhasebe, satis, kodlama, kisisel)."""
    slug = set_active_workspace(name)
    return f"Çalışma alanı değiştirildi: {slug}"


TOOLS = {f.__name__: f for f in (skill_list, skill_save, workspace_switch)}
TOOL_SPECS = [
    {"type": "function", "function": {
        "name": "skill_list",
        "description": "Kayıtlı yerel becerileri (SKILL.md) ve aktif çalışma alanını listele",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "skill_save",
        "description": "Tekrarlanan işler için yeni bir beceri dosyası (SKILL.md) kaydet veya güncelle",
        "parameters": {"type": "object", "properties": {
            "slug": {"type": "string", "description": "Kısa dosya adı (küçük harf, rakam, tire; ör. fatura-kontrol)"},
            "title": {"type": "string", "description": "Beceri başlığı"},
            "instructions": {"type": "string", "description": "Adım adım Türkçe talimatlar"},
            "triggers": {"type": "string", "description": "Virgülle ayrılmış tetikleyici kelimeler (isteğe bağlı)"},
            "workspace": {"type": "string", "description": "Çalışma alanı (genel, muhasebe, satis, kodlama, kisisel)"}},
            "required": ["slug", "title", "instructions"]},
    }},
    {"type": "function", "function": {
        "name": "workspace_switch",
        "description": "Aktif çalışma alanını değiştir (genel, muhasebe, satis, kodlama, kisisel veya özel ad)",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "Hedef çalışma alanı adı"}},
            "required": ["name"]},
    }},
]
