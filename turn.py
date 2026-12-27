"""Tur döngüsü: kullanıcı mesajı -> model + araç adımları -> temiz cevap (respond), akışlı cevap (ReplyStream),
bağlam sığdırma (fit_context) ve "yaptım" iddiası korumaları.

friday.py'den ayrıldı. F = friday modülü (friday.py bağlar): beyin (F.chat_once), araçlar (F.TOOLS), olay kancası
(F.UI_EMIT) ve tur durumu (F.last_user_message, F.mouse_sticky) orada durur ve çağrı anında F üzerinden okunur;
testlerin `f.chat_once = ...` gibi ek yerleri aynen çalışır.
"""
import ast
import json
import os
import re
import threading
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor

import claudebrain
import desktop
import guard
import longmem
import perf
import uibridge

F = None  # friday modülü; friday.py içe aktarırken bind() ile bağlar


def bind(friday):
    global F
    F = friday


RETRY = "(Cevabın boş geldi. Gerekirse bir araç kullan ve Türkçe cevap ver.)"
CLAIM_RETRY = ("(Sistem: Bu turda hiçbir araç çağırmadın ama bir işlemi yaptığını söyledin; bu kullanıcıya gösterilmedi. "
               "İşlemi gerçekten yapmak için ilgili aracı şimdi çağır. Uygun araç yoksa yapamadığını dürüstçe söyle.)")
# İddianın kanıtı model cümlesi değil araç sonucudur: araç çağrıldı ama hiçbiri başarılı olmadıysa "yaptım" tutulur
CLAIM_FAILED = ("(Sistem: Bu turda çağırdığın araçların hiçbiri başarılı olmadı ama bir işlemi yaptığını söyledin; bu "
                "kullanıcıya gösterilmedi. Araç sonuçlarını oku: işlemi doğru araçla ve doğru argümanlarla tekrar dene "
                "ya da yapılamadığını dürüstçe söyle.)")
SUMMARY_PREFIX = "(Önceki konuşma özeti:"
NUDGES = (RETRY, CLAIM_RETRY, CLAIM_FAILED)  # kullanıcı rolüyle eklenen sistem dürtmeleri: gerçek tur sayılmaz
# Kullanıcı bir işi fareyle istediğinde model talimata rağmen Start-Process / Spotify araçlarıyla "kolaya kaçıyordu"
MOUSE_REQUEST = re.compile(r"\b(fare\w*|mouse\w*|mause\w*|tıkla\w*|kenar çubu\w*|sol panel\w*|sol bar\w*|"
                           r"ekrandan)\b", re.I)
MOUSE_ONLY = ("ENGELLENDİ: Kullanıcı bunu FAREYLE (ekranda tıklayarak) yapmanı istedi. Program başlatma, medya "
              "kısayolu ya da Spotify aracı kullanma. click_on_screen(target, window=...) ile tıkla; olmuyorsa "
              "dürüstçe yapamadığını söyle.")


RETRY_WORDS = re.compile(r"\b(bi\s*daha|bir\s*daha|tekrar|dene\w*|olmadı|yine|yanlış|devam)\b", re.I)


def mouse_bypass(name, args):
    """Fareyle istenen işi fare olmadan yapmaya çalışan araç çağrıları."""
    if name in ("media", "spotify_play", "spotify_queue", "spotify_mix", "focus_window"):
        return True
    return name == "run_shell" and bool(re.search(r"Start-Process|\bstart\s|\bsaps\b|explorer|\.exe\b|"
                                                  r"^\s*&?\s*['\"]?(spotify|opera|chrome)\b",
                                                  str(args.get("command", "")), re.I | re.M))


CLICK_CLAIM = re.compile(r"\b(tıkladım|tıklandı|bastım)\b", re.I)
CLICK_TOOLS = {"click", "click_on_screen", "press_keys", "media"}
FAKE_CLICK = ("(Sistem: 'tıkladım' dedin ama bu turda hiçbir tıklama aracı çağırmadın; tıklama YAPILMADI. "
              "Gerçekten tıklamak için click_on_screen çağır ya da yapamadığını dürüstçe söyle.)")
# Araç çağrılmadan söylenirse sahte başarı olan ifadeler (geçmiş zaman / sonuç bildiren)
ACTION_CLAIM = re.compile(r"\b(aç|kapat|ayarla|başlat|oluştur|sil|değiştir|düzenle|düzelt|güncelle|ekle|gönder|"
                          r"kaydet|yükle|indir|kur|taşı|durdur|çalıştır|yaz)"
                          r"(t|d)[ıiuü][mk]\b|\b(açıldı|kapatıldı|ayarlandı|başlatıldı|oluşturuldu|silindi|"
                          r"değiştirildi|düzenlendi|düzeltildi|güncellendi|eklendi|gönderildi|kaydedildi|"
                          r"yüklendi|indirildi|kuruldu|durduruldu|çalıştırıldı|yazıldı)\b|\bçalıyor\b", re.I)


OWNER_WORD = re.compile(r"\befendim\b", re.I)


def with_efendim(text, address="Efendim"):
    """Model hitabı unutursa cevabın başına hitabı ekler (ölçümde kural ~%40 tutuyordu). Tanıştırılmış biriyle
    konuşurken hitap onunkidir; model alışkanlıkla 'Efendim' derse o da kişinin hitabıyla değiştirilir."""
    if address != "Efendim":
        text = OWNER_WORD.sub(address, text)
    if not text or text.startswith("```") or re.search(re.escape(address), text.split("\n")[0][:80], re.I):
        return text
    return f"{address}. " + text


class Stopped(KeyboardInterrupt):
    """Arayüzün Durdur düğmesi: süren cevap Ctrl+C gibi kesilir. args[0] = o ana kadar yazılan metin."""


CANCEL = threading.Event()  # Durdur'a basıldı: respond() bir sonraki parçada / araçtan önce Stopped fırlatır


class ReplyStream:
    """Akışlı cevabı cümle cümle temizler, ekrana yazar ve (sesli modda) seslendirir."""
    END = re.compile(r"[.!?…\n](?=\s)")
    FILLER = re.compile(r"^\s*(?:[^.!?]*(?:istersin(?:iz)?|ister\s*mi(?:sin|siniz)|[Yy]ardımcı olabilir(?:\s*mi(?:yim|yiz)|im)|yapabilirim|deneyelim mi|"
                        r"(?:isteğin|istediğin)(?:iz)?\s+(?:bir\s+şey\s+)?var\s*mı)[^.!?]*\?|(?:İsterseniz|Dilerseniz|İstersen)\b.*)\s*$", re.S)

    SPOKEN_MAX = 3

    def __init__(self, speaker=None, address="Efendim", who=None, brain=None):
        self.speaker, self.buf, self.text, self.started, self.in_code = speaker, "", "", False, False
        self.address = address  # sahip için "Efendim", tanıştırılmış biri için onun hitabı
        self.who = who  # arayüzde kime verilen cevap (None = sahip)
        self.tag = {"brain": brain} if brain else {}  # arayüz cevabın yanında kimin yazdığını göstersin (Claude)
        self.spoken = 0
        self.names = F.known_names()
        self.tools_used = False  # respond() bu turda bir araç BAŞARIYLA çalışınca True yapar (iddianın kanıtı)
        self.held = None  # araçsız "yaptım" iddiası doğrulanana kadar bekletilen cümleler
        self.stops = getattr(speaker, "stops", 0)  # arayüzden susturulunca (Speaker.stop) kalan cümleler okunmaz

    def _say(self, text):
        if getattr(self.speaker, "stops", 0) == self.stops:
            self.speaker.say(text)

    def ui_end(self, text):
        """Arayüze cevabın son, temizlenmiş halini yollar (hiç cümle akmadıysa önce başlangıcını)."""
        if not self.started:
            F.UI_EMIT({"type": "assistant_start", "who": self.who, **self.tag})
        F.UI_EMIT({"type": "assistant_end", "text": text, "who": self.who, **self.tag})

    def flush(self):
        """Model cevabı bittiğinde tamponda kalan yarım cümleyi işler."""
        if self.buf:
            sentence, self.buf = self.buf, ""
            self._emit(sentence)

    def release(self):
        held, self.held = self.held or [], None
        for s in held:
            self._emit(s)

    def discard(self):
        self.held, self.buf = None, ""

    def feed(self, delta):
        if CANCEL.is_set():  # akış içinden çıkmak bağlantıyı kapatır, beyin de üretmeyi bırakır
            raise Stopped(self.text)
        self.buf += delta
        while (m := self.END.search(self.buf)):
            sentence, self.buf = self.buf[:m.end()], self.buf[m.end():]
            self._emit(sentence)

    def _emit(self, sentence):
        if self.held is not None:
            self.held.append(sentence)
            return
        if not self.started and not self.tools_used and ACTION_CLAIM.search(sentence):
            self.held = [sentence]
            return
        sentence = F.fix_names(EMOJI.sub("", sentence), self.names, 0.85)
        # Kalıp kapanış sorularını at ("Ne yapmak istersiniz?"), ama cevabın ilk cümlesiyse bırak
        if self.started and self.FILLER.match(sentence) and not self.in_code:
            return
        if not sentence.strip() and not self.started:
            return
        if not self.started:
            print("FRIDAY: ", end="")
            sentence = with_efendim(sentence.lstrip(), self.address)
            self.started = True
            getattr(F, "FIRST_TOKEN", threading.Event()).set()
            F.UI_EMIT({"type": "assistant_start", "who": self.who, **self.tag})
        elif self.address != "Efendim":
            sentence = OWNER_WORD.sub(self.address, sentence)
        print(sentence, end="", flush=True)
        self.text += sentence
        F.UI_EMIT({"type": "assistant_delta", "text": sentence})
        if self.speaker:
            if sentence.count("```") % 2:  # kod bloğu açıldı ya da kapandı
                self.in_code = not self.in_code
                if self.in_code:
                    self._say("Kodu ekrana yazdım.")
            elif not self.in_code and "```" not in sentence and sentence.strip():
                # Sesli modda uzun cevap/listeler dakikalarca okunmasın: 3 cümleden sonrası sadece ekranda
                self.spoken += 1
                if self.spoken <= self.SPOKEN_MAX:
                    self._say(sentence.replace("**", "").lstrip("-* "))
                elif self.spoken == self.SPOKEN_MAX + 1:
                    self._say("Devamını ekrana yazdım.")

    def finish(self):
        self.flush()
        self.release()
        if self.started:
            print("\n")
        return self.text.strip()


TEXT_CALL = re.compile(r"""(\w+)\(\s*(\w+)\s*=\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\s*\)""", re.S)


def _content_text(val) -> str:
    """Mesaj içeriğini (None, str veya multimodal list) güvenle metne çevirir."""
    if val is None:
        return ""
    if isinstance(val, str):
        return val
    if isinstance(val, list):
        return "".join(str(b.get("text", "") or "") for b in val if isinstance(b, dict))
    return str(val)


def extract_text_tool_calls(msg):
    """Küçük modeller bazen aracı çağırmak yerine `remember(fact="...")` diye düz metin yazar.
    Bunu gerçek araç çağrısına çevirir ve metinden siler."""
    calls = []
    content = _content_text(msg.get("content"))
    for m in TEXT_CALL.finditer(content):
        name, arg, value = m.groups()
        if name in F.TOOLS:
            try:
                parsed = ast.literal_eval(value)
            except (ValueError, SyntaxError):
                continue
            calls.append({"function": {"name": name, "arguments": {arg: parsed}}})
    if calls:
        msg["tool_calls"] = calls
        msg["content"] = TEXT_CALL.sub(lambda m: "" if m.group(1) in F.TOOLS else m.group(0), content).strip()


# Model talimata rağmen cevabı "Ne yapmak istersiniz? 😊" gibi kalıp bir soruyla bitiriyor; sondan silinir
FILLER_QUESTION = re.compile(
    r"(?:[^.!?\n]*(?:istersin(?:iz)?|ister\s*mi(?:sin|siniz)|[Yy]ardımcı olabilir(?:\s*mi(?:yim|yiz)|im)|yapabilirim|deneyelim mi|"
    r"(?:isteğin|istediğin)(?:iz)?\s+(?:bir\s+şey\s+)?var\s*mı)[^.!?\n]*[?!]"
    r"|(?:İsterseniz|Dilerseniz|İstersen)[^.!?\n]*[.!?])\s*$")
EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿️]")


def clean_reply(text):
    """Emojileri ve sondaki kalıp soruları ('Ne yapmak istersiniz?') siler."""
    text = EMOJI.sub("", _content_text(text)).rstrip()
    while True:
        cut = FILLER_QUESTION.sub("", text).rstrip()
        if cut == text or not cut:
            return text
        text = cut


def est(m):
    n = len(_content_text(m.get("content"))) / (2 if m.get("role") == "tool" else 3) + 8
    for c in m.get("tool_calls") or []:
        n += len(json.dumps(c.get("function", {}).get("arguments", {}), ensure_ascii=False)) / 3
    return n


PROTECTED_TOOLS = {"code_task", "open_project", "code_symbols"}


def _clip_tool(m, lim, protect=True):
    if protect and m.get("tool_name") in PROTECTED_TOOLS:
        lim = max(lim, 2400)
    note = " ...(eski çıktı kısaltıldı)"
    c = _content_text(m.get("content"))
    if m.get("role") == "tool" and len(c) > lim:
        m["content"] = c[:max(0, lim - len(note))] + note


def _user_idxs(messages):
    return [i for i, m in enumerate(messages)
            if m.get("role") == "user" and not _content_text(m.get("content")).startswith(NUDGES)
            and not _content_text(m.get("content")).startswith(SUMMARY_PREFIX)]


def _summarize_turn_slice(chunk: list) -> str:
    u_txt = ""
    a_txt = ""
    for m in chunk:
        role = m.get("role")
        txt = _content_text(m.get("content")).split("\n\n[Şu an:")[0].split("\n\n[Efor:")[0].strip()
        txt = " ".join(txt.split())
        if role == "user" and not u_txt and txt:
            u_txt = txt[:75]
        elif role == "assistant" and txt:
            a_txt = txt[:85]
    if not u_txt and not a_txt:
        return ""
    return f"K:{u_txt} -> F:{a_txt}" if (u_txt and a_txt) else (u_txt or a_txt)


def _append_rolling_summary(messages: list, note: str):
    if not note or len(messages) < 1:
        return
    if len(messages) > 1 and _content_text(messages[1].get("content")).startswith(SUMMARY_PREFIX):
        cur = _content_text(messages[1].get("content"))
        if cur.endswith(")"):
            cur = cur[:-1]
        lines = [ln for ln in cur.splitlines()[1:] if ln.strip()]
        lines.append("- " + note)
        body = "\n".join(lines)[-1500:]
        messages[1]["content"] = f"{SUMMARY_PREFIX}\n{body})"
    else:
        messages.insert(1, {"role": "user", "content": f"{SUMMARY_PREFIX}\n- {note})"})


def fit_context(messages, tools, high=None):
    """Bağlam sınırını (CTX: 8k ya da 64k) aşmasın diye eski araç çıktılarını kısaltır, gerekirse eski turları özetleyerek siler."""
    def size():
        return sum(est(m) for m in messages) + len(json.dumps(tools or [], ensure_ascii=False)) / 2.5
    if high is None:
        high = F.CTX - F.GEN_RESERVE
    if size() <= high:
        return False
    low = high - 1500
    users = _user_idxs(messages)
    cur = users[-1] if users else 1
    prev = users[-2] if len(users) > 1 else cur
    for m in messages[1:prev]:
        _clip_tool(m, 300)
    if size() > high:
        for m in messages[prev:cur]:
            _clip_tool(m, 1500)
    while size() > low:
        users = _user_idxs(messages)
        if len(users) < 2:
            break
        prev = users[-2]
        if users[1] >= prev:
            break
        note = _summarize_turn_slice(messages[users[0]:users[1]])
        del messages[users[0]:users[1]]
        if note:
            _append_rolling_summary(messages, note)
    users = _user_idxs(messages)
    cur = users[-1] if users else 1
    if size() > high:
        for m in messages[cur:-1]:
            _clip_tool(m, 1500)
    while size() > high:  # aynı turda çok araç çağrısı birikirse: en büyük araç çıktısını yarıya indir
        tools_ = [m for m in messages if m.get("role") == "tool" and len(_content_text(m.get("content"))) > 400]
        if not tools_:
            break
        big = max(tools_, key=lambda m: len(_content_text(m.get("content"))))
        _clip_tool(big, len(_content_text(big.get("content"))) // 2, protect=False)
    # Hâlâ sınırı aşıyorsa (dev kullanıcı/asistan mesajı veya özet): sistem istemi ve son kullanıcı mesajını koruyarak kırp
    latest_user = users[-1] if users else None
    note = "...(kısaltıldı)"
    while size() > high:
        cands = [
            (i, m, _content_text(m.get("content")))
            for i, m in enumerate(messages)
            if not (i == 0 and m.get("role") == "system")
            and i != latest_user
            and m.get("role") in ("user", "assistant", "tool")
            and len(_content_text(m.get("content"))) > 80
        ]
        # Önce özet olmayan mesajları ve araç çıktılarını kısalt; en son rolling summary'ye dokun
        non_sum = [c for c in cands if not c[2].startswith(SUMMARY_PREFIX)]
        pool = non_sum or cands
        if not pool:
            break
        _, big_m, big_txt = max(pool, key=lambda c: len(c[2]))
        if big_m.get("role") == "tool":
            _clip_tool(big_m, max(40, len(big_txt) // 2), protect=False)
        else:
            cut = max(40, min(len(big_txt) - len(note) - 1, len(big_txt) // 2))
            big_m["content"] = big_txt[:cut] + note
    if size() > high and latest_user is not None and latest_user < len(messages):
        lm = messages[latest_user]
        while size() > high:
            ltxt = _content_text(lm.get("content"))
            if len(ltxt) <= 80:
                break
            cut = max(40, min(len(ltxt) - len(note) - 1, len(ltxt) // 2))
            lm["content"] = ltxt[:cut] + note
    return True


MAX_STEPS = 15  # bir turda en fazla araç adımı
CODE_MAX_STEPS = int(os.environ.get("FRIDAY_CODE_STEPS", "45"))
CODE_TOOLS = {
    "open_project", "code_symbols", "code_search", "code_read", "code_edit",
    "code_patch", "code_file_op", "code_git", "run_tests", "code_task", "code_autopilot",
}
STEP_LIMIT = ("(Sistem: Bu turda çok fazla adım attın. Artık araç çağıramazsın. Ne yaptığını, neyin olup neyin "
              "olmadığını kullanıcıya kısaca ve dürüstçe söyle.)")
TURN = [None]  # bu turun kullanıcı mesajı (fit_context baştan sildikçe sırası kayar, kimliğiyle bulunur)


def drop_turn(messages):
    """Yarıda kalan turu (kullanıcı mesajı ve sonrası) geçmişten siler."""
    i = next((i for i in range(len(messages) - 1, 0, -1) if messages[i] is TURN[0]), None)
    if i is not None:
        del messages[i:]


def tool_params(name):
    """Aracın JSON şeması ("parameters"); şeması olmayan araç (ör. testte eklenen) için None: denetlenmez."""
    for spec in (*F.ALL_TOOL_SPECS, F.FLAG_SPEC):
        if spec["function"]["name"] == name:
            return spec["function"].get("parameters") or {"type": "object", "properties": {}}
    return None


def call_tool(name, args, messages, person=None, mouse_mode=False):
    """Tek bir araç çağrısını bütün korumalarla çalıştırır. Dönüş: (modele gidecek metin, sınıf, ham sonuç); sınıf
    guard.outcome ile aynı ("ok" / "fail" / "blocked" / "denied"). Sıra: kişinin izni (check_call) -> araç adı ve
    şema (guard.validate) -> fare kuralı -> güvenilmez içerik onayı (guard.sink + F.confirm) -> araç -> güvenilmez
    çıktının işaretlenmesi (guard.wrap). Araç hiç çalışmadıysa sonuç işaretlenmez (leke sayılmaz)."""
    impl = F.TOOLS.get(name)
    try:
        args, bad = guard.validate(name, args, tool_params(name) if impl is not None else None, impl)
        blocked = person and F.check_call(person, name, args)
        if blocked:  # izinsiz ya da kötüye kullanım: hiç çalıştırılmaz
            return blocked, guard.outcome(name, blocked), blocked
        if impl is None:
            bad = guard.suggest(name, F.TOOLS)
        if bad:  # model düzeltip tekrar çağırabilsin diye neyin yanlış olduğu ve doğru kullanım döner
            return bad, "fail", bad
        if mouse_mode and mouse_bypass(name, args):
            return MOUSE_ONLY, "blocked", MOUSE_ONLY
        bg = getattr(F, "BACKGROUND", None)
        if bg is not None and bg.is_set():  # başka kullanıcı bilgisayarda: ekran/kamera yok, dosya yalnız sahibin klasöründe
            why = background_block(name, args)
            if why:
                return why, "blocked", why
        # Son turlarda web/mail içeriği okunduysa: kabuk araçları kendi confirm'lerinde (F.TAINT), diğer hassas
        # araçlar burada sahibin onayını ister. Onay yoksa araç çalışmaz.
        F.TAINT.on = guard.tainted(messages, NUDGES)
        try:
            gate = guard.sink(name, args) if F.TAINT.on else None
            if gate and not F.confirm(*gate):
                denied = guard.DENIED.format(kind=gate[0])
                return denied, "blocked", denied
            raw = impl(**args)
        finally:
            F.TAINT.on = False
    except Exception as e:  # tek bir aracın hatası (ör. ask_coder'ın Ollama'ya ulaşamaması) FRIDAY'i çökertmesin
        raw = f"Araç hatası: {e}"
        return guard.wrap(name, raw), "fail", raw  # güvenilmez aracın hata metni de sayfadan gelmiş olabilir
    if not str(raw).startswith(F.TOOL_FAILED):
        F.ui_panel_for(name, raw)
    return guard.wrap(name, raw), guard.outcome(name, raw), raw


BG_SCREEN_TOOLS = {"look_at_screen", "look_at_camera", "take_photo", "click_on_screen", "scroll_screen",
                   "get_clipboard", "set_clipboard"}
BG_PATH_KEYS = re.compile(r"(path|file|folder|dir|src|source|dest|target|root)", re.I)
BG_SCREEN_MSG = ("Engellendi: bilgisayarda şu an başka bir kullanıcı var; FRIDAY arka planda sessiz çalışıyor ve "
                 "ekran/kamera/pano araçlarını kullanmaz. Kullanıcıya bunu kısaca söyle.")
BG_PATH_MSG = ("Engellendi: arka plan modunda dosya işlemleri yalnız sahibin kullanıcı klasöründe yapılır ({path}). "
               "Kullanıcıya bunu söyle; başka bir yolla deneme.")


def background_block(name, args):
    """Arka plan (sessiz) modunda engellenen çağrı için açıklama, serbestse None."""
    import winsession
    if name in BG_SCREEN_TOOLS or name in getattr(desktop, "TOOLS", {}) and name not in ("media", "now_playing", "set_volume"):
        return BG_SCREEN_MSG
    for k, v in (args or {}).items():
        if isinstance(v, str) and v.strip() and BG_PATH_KEYS.search(k) and not winsession.in_owner_area(v):
            return BG_PATH_MSG.format(path=v[:120])
    return None


_SKILL_TAG_RE = re.compile(r"\n?\[BAGLAM_BECERILER\].*?\[/BAGLAM_BECERILER\]", re.S)


def _refresh_system_skills(messages, user_text, person):
    """Tur başında aktif çalışma alanı / SOUL.md / tetiklenen becerileri sistem mesajında günceller."""
    if person or not messages or messages[0].get("role") != "system":
        return
    if not (callable(getattr(F, "build_system", None)) and getattr(F, "skills", None) is not None):
        return
    sys_txt = messages[0].get("content")
    if not isinstance(sys_txt, str):
        return
    try:
        # user_text="": tetiklenen beceriler sistem istemine girmez (istem önbelleği bozulmasın); onlar bu turun
        # kullanıcı mesajına eklenir (skill_turn_note). Sistemde yalnız çalışma alanı, SOUL.md ve alan becerileri kalır.
        ctx = F.skills.prompt_context(user_text="")
    except Exception:
        return
    base = _SKILL_TAG_RE.sub("", sys_txt)
    if not ctx:
        if base != sys_txt:
            messages[0]["content"] = base
        return
    tag = f"\n[BAGLAM_BECERILER]\n{ctx}\n[/BAGLAM_BECERILER]"
    voice_marker = "\nVOICE MODE:"
    if voice_marker in base:
        head, tail = base.split(voice_marker, 1)
        messages[0]["content"] = f"{head}{tag}{voice_marker}{tail}"
    else:
        messages[0]["content"] = f"{base}{tag}"


def skill_turn_note(user_text, person):
    """Bu mesajın tetiklediği becerilerin notu (kullanıcı mesajının sonuna eklenir) ya da boş metin."""
    fn = getattr(getattr(F, "skills", None), "triggered_context", None)
    if person or not callable(fn):
        return ""
    try:
        note = fn(user_text)
    except Exception:
        return ""
    return f"\n\n{note}" if note else ""


# Aynı anda çalışabilen araçlar: yalnız okur, ekranı/fareyi/tarayıcıyı/modeli kullanmaz (birbirini beklemesi gereksiz)
PARALLEL_SAFE = frozenset({
    "web_search", "read_url", "read_file", "find_files", "search_code", "search_documents", "search_history",
    "recall", "list_reminders", "list_events", "google_events", "read_mail", "open_mail", "read_doc", "find_docs",
    "code_symbols", "code_search", "code_read", "rag_search", "rag_list", "list_invoices", "workflow_list",
    "skill_list", "goal_status", "who_what", "list_tasks", "list_routines", "watch_list", "spotify_now",
    "spotify_playlists", "spotify_taste", "spotify_playlist_tracks",
})
PARALLEL_MAX = 4


def parallel_ok(calls):
    """Birden çok çağrının hepsi güvenli okuma aracıysa True. Paralel çalışma FRIDAY_PARALLEL=0 ile kapanır."""
    if len(calls) < 2 or os.environ.get("FRIDAY_PARALLEL", "1") == "0":
        return False
    return all((c.get("function") or {}).get("name") in PARALLEL_SAFE for c in calls)


def _thread_context():
    """İş parçacığına özel durum (threading.local): arayüz turu mu (onay kartı), arka plan işi mi (soru sorulamaz,
    Gmail/Spotify girişi tarayıcı açmaz). Paralel araç işçileri bunları görmezse onay konsola düşer ya da arka plan
    işinde tarayıcı açılabilir: bu yüzden kopyalanıp işçide yeniden kurulur."""
    import sys
    out = []
    for mod, name in (("friday", "UI_THREAD"), ("friday", "BG"), ("gmail", "QUIET"), ("spotify", "QUIET")):
        m = F if mod == "friday" else sys.modules.get(mod)
        loc = getattr(m, name, None) if m is not None else None
        if loc is not None:
            out.append((loc, dict(getattr(loc, "__dict__", {}))))
    return out


def _in_context(ctx, fn, *args, **kw):
    for loc, values in ctx:
        loc.__dict__.update(values)
    try:
        return fn(*args, **kw)
    finally:
        for loc, values in ctx:  # havuz iş parçacığı yeniden kullanılır: durumu temizle
            for k in values:
                loc.__dict__.pop(k, None)


def _run_call(call, messages, person, mouse_mode, live=True):
    """Tek araç çağrısı: ekrana yazar, arayüze olay yollar, call_tool ile çalıştırır. live=False (paralel): canlı
    çıktı akışı kapalı, çünkü F.LIVE_OUT tek araç içindir. Dönüş: (fn, sonuç, sınıf, ham, ms)."""
    fn = call["function"]
    if fn["name"] not in ("run_shell", "run_python", *desktop.TOOLS):
        shown = fn.get("arguments")  # model argümanları nesne yerine metin de yollayabilir
        print(f"  [{fn['name']}] "
              + ", ".join(str(v)[:80] for v in (shown.values() if isinstance(shown, dict) else [shown or ""])))
    ev = {"type": "tool", "name": fn["name"], "detail": F.tool_detail(fn.get("arguments"))}
    if not person:  # canlı akış paneli: tam argümanlar (komut, kod...) yalnız sahibe
        ev["args"] = uibridge.live_args(fn.get("arguments"))
    F.UI_EMIT(ev)
    getattr(F, "FIRST_TOKEN", threading.Event()).set()
    result, raw, status, t0 = None, None, "fail", time.monotonic()
    F.PANELS.on = not person  # paneller (fotoğraf, mail...) sadece sahibin turunda
    try:
        if not person and live:
            F.LIVE_OUT = lambda t, _n=fn["name"]: F.UI_EMIT(
                {"type": "tool_output", "name": _n, "text": uibridge.live_text(t, 4000)})
        result, status, raw = call_tool(fn["name"], fn.get("arguments"), messages, person, mouse_mode)
    finally:  # raw None: araç yarıda kesildi (Durdur / Ctrl+C)
        if live:
            F.LIVE_OUT = None
            F.PANELS.on = False
        ms = int((time.monotonic() - t0) * 1000)
        F.UI_EMIT(F.tool_done(fn["name"], raw, ms, owner=not person))
    return fn, result, status, raw, ms


def respond(user, messages, speaker=None, person=None, brain=None):
    """Tur profili (perf.py) ile sarılmış asıl tur: her aşamanın süresi kaydedilir, ölçüm hiçbir zaman turu bozmaz."""
    perf.begin("kişi" if person else "sahip", user)
    kind = "model"
    try:
        return _respond(user, messages, speaker, person, brain)
    except Stopped:
        kind = "durduruldu"
        raise
    except BaseException:
        kind = "hata"
        raise
    finally:
        perf.end(kind)


def _respond(user, messages, speaker=None, person=None, brain=None):
    """Kullanıcı mesajını geçmişe ekler, model + araç döngüsünü çalıştırır, temiz cevabı döndürür.
    person: sahip değil tanıştırılmış biri konuşuyor (people() kaydı): hitap onunki, yan yuva (sohbet yuvası sahibin
    istem önbelleğini tutar), araçlar seviyesine göre süzülür ve her çağrı önce check_call'dan geçer.
    brain="claude": model adımını yerel beyin yerine claudebrain yapar (yalnız sahip); döngünün kalanı
    (araçlar, onaylar, güvenilmez içerik kuralı, Durdur) aynıdır."""
    claude = brain == "claude" and not person
    _refresh_system_skills(messages, user, person)
    address = person["address"] if person else "Efendim"
    # 1-2. seviyenin araç seti zaten küçük: yönlendirme sadece sahip ve 3. seviye için
    specs = F.person_specs(person) if person and person["level"] < 3 else F.route_specs(
        user, messages, F.person_specs(person) if person else F.TOOL_SPECS)
    effort_profiles = getattr(F, "EFFORT_PROFILES", None) or {}
    effort_key = getattr(F, "EFFORT", "medium")
    eprof = effort_profiles.get(effort_key) or {}
    think_mode = eprof.get("think_mode", "auto")
    if not F.THINK:
        think = False
    elif think_mode == "off":
        think = False
    elif think_mode == "on":
        think = True
    else:
        think = bool(F.THINK_WORDS.search(user)) and len(user.split()) >= F.THINK_MIN_WORDS
    # "fareyle yap" isteği sadece "bidaha dene", "yine olmadı" gibi kısa tekrar mesajlarında sürer.
    # Fare kuralı sahibin: başkasının konuşması sahibin "tekrar dene" durumunu değiştirmez.
    mouse_mode = not person and (bool(MOUSE_REQUEST.search(user)) or (F.mouse_sticky and len(user.split()) <= 8
                                                                       and bool(RETRY_WORDS.search(user))))
    if not person:
        F.mouse_sticky = mouse_mode
    # Saat sistem talimatında değil mesajın sonunda: talimat hiç değişmez (istem önbelleği bozulmaz) ve saat hep güncel
    hint = (eprof.get("hint") or "") if not person else ""
    suffix = f"\n\n{hint}\n[Şu an: {F.now_str()}]" if hint else f"\n\n[Şu an: {F.now_str()}]"
    suffix = skill_turn_note(user, person) + suffix
    messages.append({"role": "user", "content": f"{user}{suffix}"})
    F.last_user_message = user
    lm = longmem.note_user(user)  # düzeltme cümlesi ve araç hataları hata defterine (asla istisna atmaz)
    overflowed = claimed = restarted = False
    called = set()  # bu turda çağrılan araçlar
    retries = 0
    stream = ReplyStream(speaker, address, who=person["name"] if person else None, brain="claude" if claude else None)
    turn_start = len(messages)
    TURN[0] = messages[-1]
    F.TURN_CLICKS.clear()
    CANCEL.clear()
    code_mode = (bool(getattr(F, "CODE_MODE", False)) or bool(getattr(F, "codews", None) and F.codews.STATE.get("root"))) and any(
        s["function"]["name"] in CODE_TOOLS for s in specs)
    recent_calls = []
    steps = 0
    while True:
        if CANCEL.is_set():
            raise Stopped(stream.text)
        if think:
            print("(düşünüyor...)", end="\r", flush=True)
        t_prep = time.monotonic()
        fit_context(messages, specs, high=max(F.CTX - F.GEN_RESERVE, claudebrain.CONTEXT) if claude else None)
        prep_ms = (time.monotonic() - t_prep) * 1000
        # Adım sınırı: testte model doğru düğmeye bastığını anlamayıp aynı tıklamayı sonsuza dek tekrarladı
        base_steps = eprof.get("step_limit", MAX_STEPS) if MAX_STEPS == 15 else MAX_STEPS
        code_steps = eprof.get("code_steps", CODE_MAX_STEPS) if CODE_MAX_STEPS == 45 else CODE_MAX_STEPS
        step_limit = code_steps if (code_mode or (called & CODE_TOOLS)) else base_steps
        tools = specs if steps < step_limit else None
        # canlı akış paneli: modelin düşünceleri yalnız sahibin turunda arayüze akar (friday.chat_once okur)
        F.ON_THINK = None if person else (lambda t: F.UI_EMIT({"type": "think_delta", "text": t}))
        t_llm, first_tok = time.monotonic(), [None]

        def feed(text, _feed=stream.feed):
            if first_tok[0] is None and text:
                first_tok[0] = time.monotonic()
            _feed(text)
        try:
            if claude:
                msg = claudebrain.chat(messages, tools, on_text=feed, on_think=F.ON_THINK, cancelled=CANCEL.is_set,
                                       effort=effort_key)
            else:
                msg = F.chat_once(F.MODEL, messages, tools, think=False if not F.THINK else think, on_text=feed,
                                  slot=F.SIDE_SLOT if person else F.CHAT_SLOT)
            perf.llm(t_llm, first_tok[0], None if claude else getattr(F, "STATS", None), prep_ms)
        except claudebrain.ClaudeError as e:  # kurulu değil / giriş yok / sınır doldu...: yerel modele gizlice düşülmez
            err = f"{address}, {e}"
            print(("\n" if stream.started else "") + f"FRIDAY: {err}\n")
            stream.tag = {}  # bu cümle Claude'un değil FRIDAY'in
            stream.ui_end(err)
            if speaker:
                speaker.say(str(e).split(". ")[0].replace("`", "") + ".")
            drop_turn(messages)
            return err
        except OSError as e:
            body = ""
            if isinstance(e, urllib.error.HTTPError):
                try:
                    body = e.read().decode("utf-8", "replace")
                except Exception:
                    pass
            if "context" in (body + str(e)).lower() and not overflowed:
                overflowed = True
                fit_context(messages, specs, high=F.CTX // 2)
                continue
            # Beyin süreci kapanmışsa (çökme, dışarıdan kapatılma) kendisi yeniden açar: kullanıcı elle uğraşmasın
            if F.BACKEND == "llamacpp" and not restarted and not F.llama_up() and not F.port_busy():
                restarted = True
                print("\n(Beyin kapanmış, yeniden açıyorum, ~30 sn...)", flush=True)
                if speaker:
                    speaker.say(f"Bir saniye {address}, beynimi yeniden başlatıyorum.")
                F.ARGS_FILE.unlink(missing_ok=True)
                try:
                    F.start_brain()
                except (SystemExit, OSError, RuntimeError):
                    pass
                else:
                    continue
            err = f"{address}, beyne ulaşamadım: {getattr(e, 'reason', e)}"
            print(("\n" if stream.started else "") + f"FRIDAY: {err}\n")
            stream.ui_end(err)
            if speaker:
                speaker.say(err)
            drop_turn(messages)
            return err
        finally:
            F.ON_THINK = None
        if CANCEL.is_set():
            raise Stopped(stream.text)
        msg.pop("thinking", None)  # düşünce metnini geçmişe ekleme, bağlamı şişirir
        msg["content"] = _content_text(msg.get("content"))
        if not msg.get("tool_calls") and not msg["content"].strip() and retries < 2:
            retries += 1  # araçlardan sonra da boş cevap gelebiliyor (Bluetooth vakası)
            messages.append({"role": "user", "content": RETRY})
            continue
        if not msg.get("tool_calls"):
            stream.flush()
            has_claim = (stream.held is not None) or (
                not stream.tools_used and bool(ACTION_CLAIM.search(msg["content"]))
            )
            if has_claim and not claimed:  # başarılı bir araç olmadan "açtım/çalıyor" dedi
                claimed = True
                longmem.note_claim(lm, msg["content"])
                stream.discard()
                messages += [msg, {"role": "user", "content": CLAIM_FAILED if called else CLAIM_RETRY}]
                continue
            if (has_claim and claimed and not stream.tools_used and lm is not None
                    and (lm.failed or lm.fail_log or lm.stopped)):
                # Yeniden denemeden sonra da "yaptım" diyor ama hiçbir eylem aracı başarılı olmadı: modelin cümlesi
                # ne gösterilir ne seslendirilir, yerine araç sonucuna dayanan dürüst cevap konur
                stream.discard()
                msg["content"] = longmem.honest_text(lm, address) or msg["content"]
                stream.feed(msg["content"])
                stream.flush()
        stream.release()
        messages.append(msg)
        if not msg.get("tool_calls"):
            break
        called.update(c["function"]["name"] for c in msg["tool_calls"])
        fake_click = bool(CLICK_CLAIM.search(msg["content"])) and not called & CLICK_TOOLS
        calls = msg["tool_calls"]
        if CANCEL.is_set():  # sıradaki araç çalışmasın; yarım tur geçmişten silinir (drop_turn)
            raise Stopped(stream.text)
        def record(fn, result, status, raw, ms, par=False):
            perf.tool(fn["name"], ms, parallel=par)
            stream.tools_used = stream.tools_used or (status == "ok" and guard.is_action(fn["name"]))
            longmem.note_tool(lm, fn["name"], raw, status)
            messages.append({"role": "tool", "tool_name": fn["name"], "content": str(result)})
        # Paralel yalnız sahibin turunda: misafirde bir çağrı engel koyarsa (ban) sonraki çağrılar hemen durmalı
        if not person and parallel_ok(calls):  # birbirinden bağımsız okuma araçları aynı anda: en yavaşı kadar
            ctx = _thread_context()  # arayüz turu / arka plan işi bilgisi iş parçacığına özel: işçilere taşınır
            def one(c):  # Durdur'a basıldıysa henüz başlamamış çağrılar hiç çalışmaz
                return None if CANCEL.is_set() else _in_context(ctx, _run_call, c, messages, person, mouse_mode,
                                                                live=False)
            with ThreadPoolExecutor(max_workers=min(len(calls), PARALLEL_MAX)) as pool:
                done = list(pool.map(one, calls))
            F.PANELS.on = False
            if CANCEL.is_set():
                raise Stopped(stream.text)
            for item in done:
                record(*item, par=True)
        else:
            # Sırayla: her sonuç hemen geçmişe girer; sonraki araç güvenilmez içerik onayında (taint) onu görür
            for call in calls:
                if CANCEL.is_set():
                    raise Stopped(stream.text)
                record(*_run_call(call, messages, person, mouse_mode))
        if len(msg["tool_calls"]) == 1:
            c0 = msg["tool_calls"][0]["function"]
            sig = (c0["name"], json.dumps(c0.get("arguments") or {}, sort_keys=True, ensure_ascii=False, default=str))
            recent_calls.append(sig)
            if len(recent_calls) > 3:
                recent_calls.pop(0)
            if len(recent_calls) == 3 and len(set(recent_calls)) == 1:
                messages[-1]["content"] = _content_text(messages[-1].get("content")) + (
                    "\n(Sistem: Aynı aracı aynı argümanlarla 3 kez üst üste çağırdın. "
                    "Farklı bir yaklaşım dene veya kullanıcıya durumu özetle.)")
        else:
            recent_calls.clear()
        if fake_click:  # "tıkladım" dedi ama tıklama aracı hiç çağrılmadı: model bunu bir sonraki adımda görsün
            messages[-1]["content"] = _content_text(messages[-1].get("content")) + "\n" + FAKE_CLICK
        steps += 1
        step_limit = code_steps if (code_mode or (called & CODE_TOOLS)) else base_steps
        if steps == step_limit:
            messages[-1]["content"] = _content_text(messages[-1].get("content")) + "\n" + STEP_LIMIT
    msg["content"] = stream.finish() or with_efendim(clean_reply(_content_text(msg.get("content"))), address)
    if not msg["content"].strip():  # iki denemede de boş: en azından son aracın sonucunu dürüstçe söyle
        last = guard.unwrap(next((_content_text(m.get("content")) for m in reversed(messages[turn_start:]) if m.get("role") == "tool"), ""))
        msg["content"] = f"{address}. Son işlemin sonucu: {last[:300]}" if last else f"{address}, cevap üretemedim."
        print(f"FRIDAY: {msg['content']}\n")
        if speaker:
            speaker.say(msg["content"])
    honest = longmem.guard_reply(lm, msg["content"], ACTION_CLAIM)  # araç işi yapamadı ama cevap söylemiyor: dürüst cümle ekle
    if honest:
        msg["content"] += " " + honest
        print(f"FRIDAY: {honest}" + chr(10))
        if speaker:
            speaker.say(honest)
    stream.ui_end(msg["content"])
    if lm is not None and (lm.failed or lm.stopped):  # tur başarısız/engelli araçla bitti: arayüz uyarı + "Tekrar dene" gösterebilsin
        try:
            F.UI_EMIT({"type": "turn_issue", "tools_failed": [*lm.failed, *(n for n in lm.stopped if n not in lm.failed)],
                       "text": longmem.honest_text(lm, address), "retry": user, "who": stream.who})
        except Exception:
            pass
    return msg["content"]
