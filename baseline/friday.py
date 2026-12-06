"""FRIDAY - yerel kişisel asistan (adım 1: sohbet + hafıza + araçlar).

Sadece Python standart kütüphanesi kullanır. Ollama'nın çalışıyor olması gerekir.
"""
import ast
import difflib
import html
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

import desktop
import spotify

# "localhost" Windows'ta önce IPv6'yı (::1) deniyor ve her istekte ~2 sn kaybettiriyordu
OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
# Beyin: "ollama" (varsayılan, qwen3:8b) ya da "llamacpp" (llama-server, büyük MoE model; uzmanlar RAM'de)
BACKEND = os.environ.get("FRIDAY_BACKEND", "ollama")
LLAMA_URL = "http://127.0.0.1:8080"
LLAMA_DIR = Path(__file__).parent / "llama"
LLAMA_MODEL_FILE = Path(__file__).parent / "models" / "Qwen3.6-35B-A3B-UD-IQ3_XXS.gguf"
# Dikkat/ortak katmanlar GPU'da, ilk 23 katmanın MoE uzmanları sistem RAM'inde (VRAM ~7.1/8 GB, ~1 GB boş kalır).
# -ub 2048: istem işleme ~2 kat hızlı. --load-mode none: ilk cevap 22 sn yerine ~3.5 sn, RAM kullanımı daha az.
# -np 1 / -cram 512: tek kullanıcı; varsayılan 8 GB'lık istem önbelleği RAM'i tüketiyordu.
LLAMA_ARGS = ["-m", str(LLAMA_MODEL_FILE), "--host", "127.0.0.1", "--port", "8080", "--jinja", "-ngl", "99",
              "--n-cpu-moe", "23", "-fa", "on", "-c", "8192", "-ctk", "q8_0", "-ctv", "q8_0", "-ub", "2048",
              "-np", "1", "-cram", "512", "--load-mode", "none", "--chat-template-kwargs", '{"enable_thinking":false}',
              "--temp", "0.7", "--top-p", "0.8", "--top-k", "20", "--min-p", "0"]
MODEL = os.environ.get("FRIDAY_MODEL", "Qwen3.6-35B-A3B" if BACKEND == "llamacpp" else "qwen3:8b")
AUTO_RUN = True  # True: terminal komutları ve Python kodu onay sormadan çalışır. False: her seferinde sorar.
CODER_MODEL = "qwen2.5-coder:7b"  # kod yazma görevleri için (her zaman Ollama'da)
PARAMS = {"qwen3:8b": "8.2", "qwen2.5:7b": "7.6", "qwen2.5-coder:7b": "7.6",
          "Qwen3.6-35B-A3B": "35 (MoE, her token için ~3)"}  # milyar parametre
QUANT = {"Qwen3.6-35B-A3B": "IQ3_XXS (~3 bit)"}  # varsayılan Q4
THINK = MODEL.lower().startswith("qwen3")  # düşünme modu destekleyen modeller
# Düşünme ~10 sn ekler; sadece akıl yürütme isteyen mesajlarda açılır (sohbet/komut ~3 sn)
THINK_WORDS = re.compile(r"araştır|hesapla|neden|niçin|nasıl yap|kod|fonksiyon|program|analiz|karşılaştır|"
                         r"açıkla|düşün|plan|hata|çöz|özetle|öner|tavsiye|kur\b|kurulum|adım", re.I)
# Müzik komutları modele hiç gitmez, anında uygulanır
MEDIA_COMMANDS = [(re.compile(p, re.I), a) for p, a in [
    (r"(sonraki|diğer|bir sonraki|geç).*şarkı|şarkı.*(geç|atla|değiştir)|^(geç|atla)$", "next"),
    (r"(önceki|bir önceki|geri).*şarkı|şarkı.*geri", "previous"),
    (r"(durdur|duraklat|devam et|başlat)\b", "playpause"),
    (r"ses(i)?\s*(aç|yükselt|artır)", "volume_up"),
    (r"ses(i)?\s*(kıs|azalt|düşür)", "volume_down"),
    (r"sessize al|sesi kapat", "mute")]]
# FRIDAY'in kendi sesini aç/kapat (bilgisayarın ses düzeyiyle karışmasın diye medya komutlarından önce bakılır).
# Model "ses çıkarma" isteğini terminalden SAPI ile konuşarak "yerine getiriyordu"; bu yüzden modele hiç gitmez.
VOICE_OFF = re.compile(r"ses\s*çıkarma|sessiz ol|\bsus\b|\bkonuşma\b|sesli (konuşma|cevap verme|okuma)|"
                       r"yaz(ı|arak|ıyla)\s*(cevap|konuş)|sesini kapat", re.I)
VOICE_ON = re.compile(r"sesli (konuş(?!ma)|cevap ver(?!me)|oku(?!ma))|konuşabilirsin|sesini aç|tekrar konuş(?!ma)", re.I)
BASE = Path(__file__).parent
DB = sqlite3.connect(os.environ.get("FRIDAY_DB", BASE / "memory.db"))  # testler ayrı DB kullanır
DB.execute("CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, ts TEXT, text TEXT, source TEXT)")
if "source" not in [c[1] for c in DB.execute("PRAGMA table_info(facts)")]:
    DB.execute("ALTER TABLE facts ADD COLUMN source TEXT")
last_user_message = ""  # remember() bilginin kaynağı olarak kullanıcının kendi sözlerini de saklar
STATS = {}    # son chat_once isteğinin sunucu istatistikleri (token sayıları, süreler); ölçüm için
OPTIONS = {}  # isteğe eklenen ek ayarlar (ör. eval'de seed, en fazla token); normal kullanımda boş
DB.execute("CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, ts TEXT, role TEXT, text TEXT, rating INTEGER)")

SYSTEM = """You are FRIDAY, the user's personal assistant. The user is your creator.
Current date and time: {now}. Your training data is older than this; use web_search for anything recent.
LANGUAGE RULE: Always reply ONLY in Turkish. Never use English words or sentences.

ABOUT YOURSELF (answer from this when asked who/what you are):
- You run fully locally on the user's own computer (RTX 4060 Laptop GPU, 8 GB VRAM) via {runtime}.
- Your brain is the {model} language model (about {model_params} billion parameters, {quant} quantized).
- For code you can consult {coder_model} (about {coder_params} billion parameters).
- Your source code is {source}; your memory is an SQLite database next to it.

STYLE:
- Be short and direct, like a capable human assistant. No emojis. No long bullet lists unless asked.
- Do not end every reply with a question like "Ne yapmak istersiniz?". Just answer and stop.
- Be honest and critical when evaluating anything, including yourself. Never give 10/10 to something with flaws.
- Never tell the user to do something you can do yourself with your tools. Never say you lack terminal
  or internet access: you have both. Act first, then report briefly what you did.

PREFERENCES: Known facts about how the user wants to be addressed or treated are absolute rules.
If a fact says how to address the user, use exactly that form in every reply and never use their name instead.

TOOL RULES:
- When the user tells you anything lasting about themselves (name, job, preferences, projects, habits),
  you MUST call `remember` first, with a short Turkish sentence. Example: user says
  "Benim adım Ali, öğretmenim" -> call remember(fact="Kullanıcının adı Ali, öğretmen.")
  Save each distinct preference as its own fact, e.g. remember(fact="Kullanıcıya sadece 'Efendim' diye hitap et, ismini kullanma.")
- Only call `remember` for NEW information. Never re-save something already in the known facts below.
- When the user asks a question about themselves, answer directly from the known facts. Do not call tools.
- Never write tool calls as plain text.
- For writing non-trivial code, call `ask_coder`.
- To calculate or test something, call `run_python`. The code MUST print() its result.
- You have full terminal access to the user's Windows PC through `run_shell` (PowerShell). Use it whenever
  the answer can be found or the task can be done on the computer (files, system info, programs,
  `ollama list`, `ollama show <model>`, etc.). Do it yourself instead of telling the user to do it.
- To read a file, ALWAYS call `read_file` with its full path (your own source is {source}). Do not use run_shell for reading files.
- The shell is Windows PowerShell 5.1: chain commands with `;`, never `&&`.
- NEVER invent tool results. If a tool returned an error, say it failed. Only report facts you actually saw in tool output.
- RESEARCH: For current or unknown information (news, events, prices, versions, documentation):
  1. call `web_search`; 2. call `read_url` on the 1-2 most relevant and recent results;
  3. answer ONLY the user's latest question, using ONLY facts you read, and name the sources.
  Search snippets alone are not enough for news or facts. "Güncel"/"son" means close to today's date.
  Never repeat a previous answer for a new question.
- "Masaüstü"/"masaüstümdeki dosyalar" means FILES in the Desktop folder: use run_shell
  `Get-ChildItem ([Environment]::GetFolderPath('Desktop'))`, not list_windows.
- DESKTOP CONTROL: You can see and use the user's open windows.
  To open a program use run_shell (e.g. `Start-Process notepad`, `Start-Process chrome "https://..."`);
  to close one use run_shell `Stop-Process -Name <name>` or press_keys("alt+f4") on the focused window.
  To interact: list_windows -> read_window(title) -> click(number) / type_text / press_keys.
  Always read_window before clicking, and read it again after the window changes.
  Before type_text, make sure the right window AND tab is focused: some programs (Notepad, browsers) open
  a new tab inside an existing window, so typing could go into one of the user's own documents.
  MUSIC (Spotify, connected to the user's account):
  - "listelerim" / user's playlists: spotify_playlists, then spotify_play(query=<exact list name>, kind="playlist").
    Choose a list yourself when asked (e.g. a Turkish one) by reading the names.
  - Play a song/artist/album: spotify_play(query, kind="track"|"artist"|"album"). Add to queue: spotify_queue.
  - Current song: spotify_now. Skip/pause/volume: media.
  Report only what the tool result says. If it failed, say so honestly.
  This is Windows 11: Notepad HAS tabs. Do not guess what is inside a window, read_window it.
- Be careful with destructive commands (deleting, formatting, overwriting): only run them when the user
  clearly asked for exactly that.

Known facts about the user (if a summary conflicts with the user's exact words, the exact words are correct;
copy names exactly as the user wrote them, only capitalizing the first letter):
{facts}"""


# --- İsim düzeltme -------------------------------------------------------------
# Küçük modeller Türkçe isimleri bozabiliyor (ör. "buğra" -> "Bürge", "Bügra"). İsimler modelin
# yazdığından değil, kullanıcının kendi yazdığından alınır.
TR = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
WORD = re.compile(r"\w+")


def norm(word):
    return word.translate(TR).lower()


def fix_names(text, names, cutoff, skip_sentence_start=False):
    """`text` içindeki büyük harfli kelimeler `names` içindeki bir isme çok benziyorsa onunla değiştirilir."""
    by_norm = {norm(n): n for n in names if len(n) >= 4}

    def repl(m):
        w = m.group(0)
        sentence_start = m.start() == 0 or text[:m.start()].rstrip().endswith((".", "!", "?"))
        if len(w) < 4 or not w[0].isupper() or w in names or (skip_sentence_start and sentence_start):
            return w
        hit = difflib.get_close_matches(norm(w), by_norm, 1, cutoff)
        return by_norm[hit[0]] if hit and hit[0][0] == norm(w)[0] else w

    return WORD.sub(repl, text)


def known_names():
    """Kayıtlı bilgilerde cümle ortasında büyük harfle geçen kelimeler (isimler)."""
    names = set()
    for (t,) in DB.execute("SELECT text FROM facts"):
        for m in WORD.finditer(t):
            if m.start() > 0 and m.group(0)[0].isupper() and not t[:m.start()].rstrip().endswith("."):
                names.add(m.group(0))
    return names


# --- Araçlar -----------------------------------------------------------------
def remember(fact: str) -> str:
    source_words = {w[0].upper() + w[1:] for w in WORD.findall(last_user_message)}
    fact = fix_names(fact, source_words, 0.6, skip_sentence_start=True)
    DB.execute("INSERT INTO facts (ts, text, source) VALUES (?, ?, ?)",
               (datetime.now().isoformat(), fact, last_user_message))
    DB.commit()
    return "Kaydedildi."


# Sistemi değiştiren / geri alınması zor komutlar AUTO_RUN açıkken bile onay ister
RISKY = re.compile(r"""\b(dism|reg\s+(add|delete|import)|bcdedit|diskpart|format(\.com)?\s+[a-z]:|
    (Enable|Disable)-WindowsOptionalFeature|Set-ExecutionPolicy|Restart-Computer|Stop-Computer|shutdown|
    netsh|sc(\.exe)?\s+(delete|config)|takeown|icacls|cipher|Clear-RecycleBin|Uninstall-|
    wsl\s+--(unregister|uninstall)|Remove-Item\b.*-Recurse|rm\s+-r|rmdir|rd\s+/s|del\s+/[sq]|
    shutil\.rmtree|os\.remove|os\.unlink|\.unlink\(|os\.system|subprocess)\b""", re.I | re.X)


def confirm(kind, text):
    print(f"\n--- FRIDAY {kind} çalıştırıyor ---\n{text}\n---")
    if AUTO_RUN and not RISKY.search(text):
        return True
    if AUTO_RUN:
        print("(!) Bu komut sistemi değiştirebilir veya dosya silebilir.")
    return input("Çalıştırılsın mı? (e/h): ").strip().lower() == "e"


def run_shell(command: str) -> str:
    if re.search(r"friday\.py", command, re.I) and re.search(r"\bpython", command, re.I):
        return "FRIDAY kendi kopyasını başlatamaz (donmaya yol açar)."
    if re.search(r"SpVoice|System\.Speech|SAPI", command, re.I):
        return ("Terminalden ses çalınmaz; FRIDAY'in sesi kendi ses sistemiyle yönetilir. "
                "Kullanıcı sessizlik istediyse sadece yazıyla cevap ver.")
    if not confirm("terminal komutu", command):
        return "Kullanıcı reddetti."
    try:
        # PATH'i her seferinde yeniden oku, sonradan kurulan programlar (ör. ollama) da bulunsun
        refresh = ("$env:Path = [Environment]::GetEnvironmentVariable('Path','Machine') + ';' + "
                   "[Environment]::GetEnvironmentVariable('Path','User'); "
                   "[Console]::OutputEncoding = [Text.Encoding]::UTF8; ")
        r = subprocess.run(["powershell", "-NoProfile", "-Command", refresh + command], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=120)
    except subprocess.TimeoutExpired:
        return ("Komut 120 saniyede bitmedi, beklemeyi bıraktım. Başlattığı işlem (ör. bir kurulum) arka planda "
                "sürüyor olabilir; başarısız oldu deme, durumunu bir komutla kontrol et.")
    return clip(r.stdout + r.stderr) or f"(çıktı yok, çıkış kodu {r.returncode})"


def clip(text, limit=12000):
    """Uzun çıktının başını ve sonunu tutar, ortayı atar."""
    if len(text) <= limit:
        return text
    return text[:limit // 2] + f"\n... ({len(text) - limit} karakter atlandı) ...\n" + text[-limit // 2:]


def read_file(path: str) -> str:
    try:
        return clip(Path(path).read_text(encoding="utf-8", errors="replace"))
    except Exception as e:
        return f"Dosya okunamadı: {e}"


def run_python(code: str) -> str:
    if not confirm("Python kodu", code):
        return "Kullanıcı reddetti."
    # Python konsolu gibi: son satır bir ifadeyse sonucunu yazdır
    try:
        tree = ast.parse(code)
        if tree.body and isinstance(tree.body[-1], ast.Expr):
            last = tree.body[-1].value
            if not (isinstance(last, ast.Call) and getattr(last.func, "id", None) == "print"):
                tree.body[-1] = ast.Expr(ast.Call(ast.Name("print", ast.Load()), [last], []))
                code = ast.unparse(ast.fix_missing_locations(tree))
    except SyntaxError:
        pass
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    return (r.stdout + r.stderr)[-4000:] or "(çıktı yok - sonucu görmek için print() kullan ve tekrar dene)"


def http_get(url, data=None):
    req = urllib.request.Request(url, data, {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode(r.headers.get_content_charset() or "utf-8", errors="replace")


def strip_html(page):
    page = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", page)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page))).strip()


def web_search(query: str) -> str:
    try:
        page = http_get("https://html.duckduckgo.com/html/", urllib.parse.urlencode({"q": query}).encode())
    except Exception as e:
        return f"Arama başarısız: {e}"
    results = []
    for m in re.finditer(r'class="result__a" href="([^"]+)"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</a>',
                         page, re.S):
        url = urllib.parse.unquote(re.sub(r"^.*?uddg=([^&]+).*$", r"\1", m.group(1)))
        results.append(f"- {strip_html(m.group(2))}\n  {url}\n  {strip_html(m.group(3))}")
        if len(results) == 6:
            break
    return "\n".join(results) or "Sonuç bulunamadı."


def read_url(url: str) -> str:
    try:
        return strip_html(http_get(url))[:6000]
    except Exception as e:
        return f"Sayfa okunamadı: {e}"


def ask_coder(task: str) -> str:
    return chat_once(CODER_MODEL, [{"role": "user", "content": task}])["content"]


TOOLS = {"remember": remember, "run_shell": run_shell, "read_file": read_file, "run_python": run_python, "ask_coder": ask_coder,
         "web_search": web_search, "read_url": read_url}
TOOL_SPECS = [
    {"type": "function", "function": {"name": "remember", "description": "Kullanıcı hakkında kalıcı bir bilgiyi kaydet",
     "parameters": {"type": "object", "properties": {"fact": {"type": "string"}}, "required": ["fact"]}}},
    {"type": "function", "function": {"name": "run_shell",
     "description": "Kullanıcının Windows bilgisayarında PowerShell komutu çalıştır ve çıktısını al",
     "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}},
    {"type": "function", "function": {"name": "read_file", "description": "Bir metin/kod dosyasını oku (tam yol ver)",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "web_search", "description": "İnternette ara, başlık/link/özet döndürür",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "read_url", "description": "Bir web sayfasının metnini oku",
     "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}}},
    {"type": "function", "function": {"name": "run_python", "description": "Python kodu çalıştır",
     "parameters": {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]}}},
    {"type": "function", "function": {"name": "ask_coder", "description": "Kod yazma görevini kod uzmanı modele sor",
     "parameters": {"type": "object", "properties": {"task": {"type": "string"}}, "required": ["task"]}}},
]
TOOLS.update(desktop.TOOLS)
TOOL_SPECS += desktop.TOOL_SPECS
TOOLS.update(spotify.TOOLS)
TOOL_SPECS += spotify.TOOL_SPECS


# --- Model --------------------------------------------------------------------
RUNTIME = {"ollama": "Ollama", "llamacpp": "llama.cpp (llama-server; MoE experts in system RAM, the rest on the GPU)"}


def llama_up():
    try:
        with urllib.request.urlopen(LLAMA_URL + "/health", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def start_brain():
    """llama-server çalışmıyorsa başlatır. Önce Ollama'daki modeli VRAM'den boşaltır (ikisi birden sığmaz)."""
    if llama_up():
        return
    try:
        body = json.dumps({"model": "qwen3:8b", "keep_alive": 0}).encode()
        urllib.request.urlopen(urllib.request.Request(OLLAMA_URL.replace("/chat", "/generate"), body), timeout=10).close()
    except Exception:
        pass  # Ollama kapalıysa sorun değil
    print("Beyin (llama-server) başlatılıyor, model RAM'e yükleniyor...", flush=True)
    logf = open(LLAMA_DIR / "server.log", "w", encoding="utf-8")
    subprocess.Popen([str(LLAMA_DIR / "llama-server.exe"), *LLAMA_ARGS], stdout=logf, stderr=subprocess.STDOUT,
                     creationflags=subprocess.CREATE_NO_WINDOW)
    for _ in range(300):
        if llama_up():
            return
        time.sleep(1)
    sys.exit(f"llama-server açılmadı, ayrıntılar: {LLAMA_DIR / 'server.log'}")


def to_openai(messages):
    """Ollama biçimindeki geçmişi OpenAI biçimine çevirir (argümanlar JSON metni, araç sonuçları id ile eşleşir)."""
    out, pending = [], []
    for m in messages:
        if m["role"] == "assistant" and m.get("tool_calls"):
            calls = [{"id": c.get("id") or f"call_{len(out)}_{i}", "type": "function",
                      "function": {"name": c["function"]["name"],
                                   "arguments": json.dumps(c["function"]["arguments"], ensure_ascii=False)}}
                     for i, c in enumerate(m["tool_calls"])]
            pending = [c["id"] for c in calls]
            out.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": calls})
        elif m["role"] == "tool":
            out.append({"role": "tool", "tool_call_id": pending.pop(0) if pending else "call_0", "content": m["content"]})
        else:
            out.append({"role": m["role"], "content": m.get("content") or ""})
    return out


def parse_args(text):
    try:
        args = json.loads(text or "{}")
        return args if isinstance(args, dict) else {}
    except json.JSONDecodeError:
        return {}


def chat_llama(messages, tools=None, think=None, on_text=None):
    """llama-server'ın /v1/chat/completions ucuna sorar, cevabı Ollama biçiminde döndürür."""
    body = {"messages": to_openai(messages), "stream": on_text is not None,
            "chat_template_kwargs": {"enable_thinking": bool(think)}}
    if think:  # Qwen'in düşünme modu için önerdiği ayarlar (kapalıyken sunucu varsayılanları geçerli)
        body.update(temperature=0.6, top_p=0.95)
    body.update(OPTIONS)
    if tools:
        body["tools"] = tools
    req = urllib.request.Request(LLAMA_URL + "/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    msg, calls = {"role": "assistant", "content": ""}, {}
    with urllib.request.urlopen(req, timeout=300) as r:
        if on_text is None:
            j = json.load(r)
            if j.get("timings"):
                STATS.update(j["timings"])
            m = j["choices"][0]["message"]
            msg["content"] = m.get("content") or ""
            for i, c in enumerate(m.get("tool_calls") or []):
                calls[i] = {"id": c.get("id"), "name": c["function"]["name"], "args": c["function"].get("arguments")}
        else:
            for line in r:  # SSE: "data: {...}" satırları, sonda "data: [DONE]"
                line = line.decode("utf-8").strip()
                if not line.startswith("data: ") or line == "data: [DONE]":
                    continue
                j = json.loads(line[6:])
                if j.get("timings"):  # son parçada gelir: prompt_n, prompt_ms, predicted_n, cache_n ...
                    STATS.update(j["timings"])
                choices = j.get("choices") or [{}]
                delta = choices[0].get("delta") or {}
                if delta.get("content"):
                    msg["content"] += delta["content"]
                    on_text(delta["content"])
                for c in delta.get("tool_calls") or []:  # araç çağrıları parça parça gelir, index ile birleşir
                    call = calls.setdefault(c.get("index", 0), {"id": None, "name": "", "args": ""})
                    call["id"] = c.get("id") or call["id"]
                    call["name"] += (c.get("function") or {}).get("name") or ""
                    call["args"] += (c.get("function") or {}).get("arguments") or ""
    if calls:
        msg["tool_calls"] = [{"id": c["id"], "function": {"name": c["name"], "arguments": parse_args(c["args"])}}
                             for _, c in sorted(calls.items())]
    return msg


def _ollama_stats(d):
    """Ollama'nın son cevap parçasındaki sayılar (süreler nanosaniye)."""
    STATS.update({k: d[k] for k in ("prompt_eval_count", "prompt_eval_duration", "eval_count", "eval_duration",
                                     "load_duration", "done_reason") if k in d})


def chat_once(model, messages, tools=None, think=None, on_text=None):
    """on_text verilirse cevap akışlı gelir: her yeni metin parçası on_text(parça) ile hemen iletilir."""
    STATS.clear()
    if BACKEND == "llamacpp" and model == MODEL:  # ask_coder (CODER_MODEL) her zaman Ollama'da kalır
        msg = chat_llama(messages, tools, think, on_text)
        if tools and not msg.get("tool_calls"):
            extract_text_tool_calls(msg)
        return msg
    # 4096 token varsayılan bağlam kod dosyaları için az; 8k tamamen 8 GB VRAM'de kalıyor (12k taşıyor)
    body = {"model": model, "messages": messages, "stream": on_text is not None, "options": {"num_ctx": 8192, **OPTIONS}}
    if tools:
        body["tools"] = tools
    if think is not None:
        body["think"] = think
    req = urllib.request.Request(OLLAMA_URL, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        if on_text is None:
            d = json.load(r)
            _ollama_stats(d)
            msg = d["message"]
        else:
            msg = {"role": "assistant", "content": ""}
            for line in r:
                d = json.loads(line)
                part = d.get("message", {})
                if d.get("done"):
                    _ollama_stats(d)
                if part.get("content"):
                    msg["content"] += part["content"]
                    on_text(part["content"])
                if part.get("tool_calls"):
                    msg.setdefault("tool_calls", []).extend(part["tool_calls"])
    if tools and not msg.get("tool_calls"):
        extract_text_tool_calls(msg)
    return msg


class ReplyStream:
    """Akışlı cevabı cümle cümle temizler, ekrana yazar ve (sesli modda) seslendirir."""
    END = re.compile(r"[.!?…\n](?=\s)")
    FILLER = re.compile(r"^\s*(?:[^.!?]*(?:istersiniz|ister misiniz|yardımcı olabilirim|yapabilirim|deneyelim mi)"
                        r"[^.!?]*\?|(?:İsterseniz|Dilerseniz|İstersen)\b.*)\s*$", re.S)

    def __init__(self, speaker=None):
        self.speaker, self.buf, self.text, self.started, self.in_code = speaker, "", "", False, False
        self.names = known_names()

    def feed(self, delta):
        self.buf += delta
        while (m := self.END.search(self.buf)):
            sentence, self.buf = self.buf[:m.end()], self.buf[m.end():]
            self._emit(sentence)

    def _emit(self, sentence):
        sentence = fix_names(EMOJI.sub("", sentence), self.names, 0.85)
        # Kalıp kapanış sorularını at ("Ne yapmak istersiniz?"), ama cevabın ilk cümlesiyse bırak
        if self.started and self.FILLER.match(sentence) and not self.in_code:
            return
        if not sentence.strip() and not self.started:
            return
        if not self.started:
            print("FRIDAY: ", end="")
            sentence = sentence.lstrip()
            self.started = True
        print(sentence, end="", flush=True)
        self.text += sentence
        if self.speaker:
            if sentence.count("```") % 2:  # kod bloğu açıldı ya da kapandı
                self.in_code = not self.in_code
                if self.in_code:
                    self.speaker.say("Kodu ekrana yazdım.")
            elif not self.in_code and "```" not in sentence and sentence.strip():
                self.speaker.say(sentence)

    def finish(self):
        if self.buf:
            self._emit(self.buf)
            self.buf = ""
        if self.started:
            print("\n")
        return self.text.strip()


TEXT_CALL = re.compile(r"""(\w+)\(\s*(\w+)\s*=\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\s*\)""", re.S)


def extract_text_tool_calls(msg):
    """Küçük modeller bazen aracı çağırmak yerine `remember(fact="...")` diye düz metin yazar.
    Bunu gerçek araç çağrısına çevirir ve metinden siler."""
    calls = []
    for m in TEXT_CALL.finditer(msg.get("content") or ""):
        name, arg, value = m.groups()
        if name in TOOLS:
            calls.append({"function": {"name": name, "arguments": {arg: ast.literal_eval(value)}}})
    if calls:
        msg["tool_calls"] = calls
        msg["content"] = TEXT_CALL.sub(lambda m: "" if m.group(1) in TOOLS else m.group(0), msg["content"]).strip()


# Model talimata rağmen cevabı "Ne yapmak istersiniz? 😊" gibi kalıp bir soruyla bitiriyor; sondan silinir
FILLER_QUESTION = re.compile(
    r"(?:[^.!?\n]*(?:istersiniz|ister misiniz|yardımcı olabilirim|yapabilirim|deneyelim mi)[^.!?\n]*[?!]"
    r"|(?:İsterseniz|Dilerseniz|İstersen)[^.!?\n]*[.!?])\s*$")
EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿️]")


def clean_reply(text):
    """Emojileri ve sondaki kalıp soruları ('Ne yapmak istersiniz?') siler."""
    text = EMOJI.sub("", text).rstrip()
    while True:
        cut = FILLER_QUESTION.sub("", text).rstrip()
        if cut == text or not cut:
            return text
        text = cut


def log(role, text):
    cur = DB.execute("INSERT INTO log (ts, role, text) VALUES (?, ?, ?)", (datetime.now().isoformat(), role, text))
    DB.commit()
    return cur.lastrowid


def build_system(voice_mode=False):
    """Sistem mesajı: kurallar + kayıtlı bilgiler (+ sesli modda kısa cevap kuralı)."""
    facts = "\n".join(f'- {t}' + (f' (user\'s exact words: "{s}")' if s else "")
                      for t, s in DB.execute("SELECT text, source FROM facts")) or "(henüz yok)"
    system = SYSTEM.format(facts=facts, model=MODEL, coder_model=CODER_MODEL, source=Path(__file__).resolve(),
                           model_params=PARAMS.get(MODEL, "?"), coder_params=PARAMS.get(CODER_MODEL, "?"),
                           quant=QUANT.get(MODEL, "Q4"), runtime=RUNTIME[BACKEND],
                           now=datetime.now().strftime("%d.%m.%Y %H:%M, %A"))
    if voice_mode:
        system += "\nVOICE MODE: Your replies are read aloud. Keep them to 1-3 short spoken sentences, no lists."
    return system


def media_shortcut(user):
    """Kısa müzik komutlarını modele sormadan uygular. Komut değilse None döner."""
    action = next((a for p, a in MEDIA_COMMANDS if p.search(user)), None)
    if action is None or len(user.split()) > 6:
        return None
    result = desktop.media(action)
    return f"Efendim. ({result})" if action in ("next", "previous") else "Efendim."


def respond(user, messages, speaker=None):
    """Kullanıcı mesajını geçmişe ekler, model + araç döngüsünü çalıştırır, temiz cevabı döndürür."""
    global last_user_message
    think = THINK and bool(THINK_WORDS.search(user))
    messages.append({"role": "user", "content": user})
    last_user_message = user
    retried = False
    stream = ReplyStream(speaker)
    while True:
        if think:
            print("(düşünüyor...)", end="\r", flush=True)
        msg = chat_once(MODEL, messages, TOOL_SPECS, think=think if THINK else None, on_text=stream.feed)
        msg.pop("thinking", None)  # düşünce metnini geçmişe ekleme, bağlamı şişirir
        if not msg.get("tool_calls") and not msg.get("content", "").strip() and not retried:
            # Model bazen boş cevap döner; bir kez daha dene
            retried = True
            messages.append({"role": "user", "content": "(Cevabın boş geldi. Gerekirse bir araç kullan ve Türkçe cevap ver.)"})
            continue
        messages.append(msg)
        if not msg.get("tool_calls"):
            break
        for call in msg["tool_calls"]:
            fn = call["function"]
            if fn["name"] not in ("run_shell", "run_python", *desktop.TOOLS):  # bunlar kendini gösteriyor
                print(f"  [{fn['name']}] {', '.join(str(v)[:80] for v in fn['arguments'].values())}")
            result = TOOLS[fn["name"]](**fn["arguments"])
            messages.append({"role": "tool", "tool_name": fn["name"], "content": str(result)})
    msg["content"] = stream.finish() or clean_reply(msg["content"])
    return msg["content"]


def main():
    voice_mode = "--ses" in sys.argv
    speaker = None
    if BACKEND == "llamacpp":
        start_brain()
    if voice_mode:
        import voice
        print("Ses modelleri yükleniyor...")
        voice.warm_up()
        speaker = voice_speaker = voice.Speaker()
    system = build_system(voice_mode)
    messages = [{"role": "system", "content": system}]
    print("FRIDAY hazır. Çıkmak için 'çık', son cevabı puanlamak için '+' veya '-' yaz.")
    if voice_mode:
        print("Sesli mod: Enter'a bas ve konuş (ya da yazıp Enter'a bas).")
    print()
    last_id = None
    while True:
        try:
            user = input("Sen: ").strip()
        except EOFError:
            break
        if voice_mode and not user:
            print("  (dinliyorum...)", flush=True)
            user = voice.listen()
            if not user:
                print("  (bir şey duyamadım)")
                continue
            print(f"Sen (sesli): {user}")
        if user.lower().strip(" .!") in ("çık", "exit", "kapat", "görüşürüz"):
            break
        if user in ("+", "-") and last_id:
            DB.execute("UPDATE log SET rating=? WHERE id=?", (1 if user == "+" else -1, last_id))
            DB.commit()
            print("(puan kaydedildi)")
            continue
        if voice_mode and len(user.split()) <= 6 and (VOICE_OFF.search(user) or VOICE_ON.search(user)):
            muted = not VOICE_ON.search(user)
            speaker = None if muted else voice_speaker
            reply = ("Tamam Efendim, sessize geçtim; yazarak cevap vereceğim. 'Sesli konuş' derseniz tekrar konuşurum."
                     if muted else "Tamam Efendim, tekrar sesli konuşuyorum.")
            print(f"FRIDAY: {reply}\n")
            if speaker:
                speaker.say("Tamam Efendim, tekrar sesli konuşuyorum.")
                speaker.wait()
            log("user", user)
            last_id = log("assistant", reply)
            continue
        reply = media_shortcut(user)
        if reply:
            print(f"FRIDAY: {reply}\n")
            log("user", user)
            last_id = log("assistant", reply)
            continue
        log("user", user)
        reply = respond(user, messages, speaker)
        last_id = log("assistant", reply)
        if speaker:
            speaker.wait()  # FRIDAY susmadan dinlemeye başlama


if __name__ == "__main__":
    main()
