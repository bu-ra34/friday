"""Sunucu modunda uygulamadaki her sohbet Claude Code'da kendi ayrı oturumuyla sürer.

- Aynı sohbete dönünce onun oturumu devam eder, "Yeni" sıfırdan oturum açar, sohbet silinince oturum dosyası da silinir.
- Claude'a yalnız yeni satırlar gider. Öncesi oturumdadır: her istekte baştan yazılmaz, istem önbelleğinden okunur.
- Oturum yaklaşık 50 bin belirteci bulunca eski kısmı Claude Code kendisi özetler (otomatik özet, aşağıdaki ORTAM).
- Tur yarıda kalırsa (Durdur, sınır, ağ hatası) oturum son tamamlanan cevaba geri alınır.
- Oturum dosyası yoksa ya da açılmıyorsa sohbet, FRIDAY'in kayıtlı geçmişinden yeni bir oturumla sürer: son SON_TUR
  konuşma olduğu gibi, daha eskisi kısa özet olarak.

Oturum dosyaları FRIDAY'in veri klasöründedir (sohbet kayıtlarıyla aynı yer, yalnız FRIDAY'in kullanıcısı okur).
Windows'taki FRIDAY bu dosyayı hiç yüklemez.
"""
import hashlib
import os
import re
import shutil
import uuid
from pathlib import Path

import sunucu_ekler

# Pencere en az 100 bin olabiliyor; 20 bini cevaba ayrılıyor, kalan 80 binin %62'si = 49,6 bin (Claude Code 2.1.358'de denendi)
ORTAM = {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "100000", "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "62"}
SON_TUR = 6          # yeni oturuma olduğu gibi aktarılan son konuşma sayısı
ARAC_KIRP = 1500     # yeni oturuma aktarılan eski araç çıktısı (karakter)
OZET_EN_COK = 3000   # daha eskisinin özeti (karakter)
DOSYA = "oturumlar.json"  # sohbet no -> {"sid", "uuid": son cevabın kimliği, "son": son cevabın özeti, ...}

ACIKLAMA = """- Bu sohbet bir oturumda sürer: önceki mesajlar ve senin cevapların yukarıdadır, her mesajda yalnız yeni satırlar gelir. "sen" satırı gelirse o cevabın kullanıcıya gösterilen hâlidir. Çok eski konuşmalar özetlenmiş olabilir; eksik bir ayrıntı gerekirse search_history ile ara, uydurma.
"""


def _oz(metin):
    return hashlib.sha256(" ".join(str(metin or "").split()).encode()).hexdigest()[:32]


def _harfler(metin):
    return re.sub(r"[\W_]+|efendim", "", str(metin or "").lower())


class Oturumlar:
    def __init__(self, F, turn, oku, yaz):
        self.F, self.turn, self.cb, self._oku, self._yaz = F, turn, F.claudebrain, oku, yaz
        self.tur = None
        self.asil_chat, self.asil_respond = self.cb.chat, F.respond
        self.cb.chat, F.respond = self.chat, self.respond

    # --- kayıtlar ve dosyalar ---
    def kayitlar(self):
        v = self._oku(DOSYA, {})
        return v if isinstance(v, dict) else {}

    def klasor(self):
        """Claude Code'un FRIDAY oturumlarını yazdığı klasör (çalışma klasörünün adından türer)."""
        kok = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        return kok / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(self.cb.WORK.resolve()))

    def _dosya_sil(self, sid):
        try:
            uuid.UUID(str(sid))
        except ValueError:
            return
        (self.klasor() / f"{sid}.jsonl").unlink(missing_ok=True)
        shutil.rmtree(self.klasor() / sid, ignore_errors=True)

    def sil(self, cid):
        """Sohbet silindi: Claude oturumu da silinir."""
        k = self.kayitlar()
        if (e := k.pop(cid, None)):
            self._yaz(DOSYA, k)
            self._dosya_sil(e.get("sid"))

    def _sohbet_var(self, cid):
        with self.F.DB_LOCK:
            return self.F.DB.execute("SELECT 1 FROM chats WHERE id=?", (cid,)).fetchone() is not None

    def temizle(self):
        """Açılışta: silinmiş sohbetlerin kaydı ve hiçbir sohbete ait olmayan (yarıda kalmış) oturum dosyaları silinir."""
        k = self.kayitlar()
        for cid in [c for c in k if not self._sohbet_var(c)]:
            self.sil(cid)
        bilinen = {e.get("sid") for e in self.kayitlar().values()}
        for d in list(self.klasor().glob("*.jsonl")):
            if d.stem not in bilinen:
                self._dosya_sil(d.stem)

    # --- tur ---
    def respond(self, user, messages, speaker=None, person=None, brain=None):
        s = self.F.LIVE.get("session")
        cid = getattr(s, "chat_id", None)
        if person or not cid or messages is not s.messages:
            return self.asil_respond(user, messages, speaker, person=person, brain=brain)
        t = self.tur = {"cid": cid, "messages": messages, "sid": None, "uuid": None, "yeni": False, "tamam": False,
                        "nesne": [], "ham": "", "model": None}
        try:
            cevap = self.asil_respond(user, messages, speaker, brain=brain)
            if t["tamam"] and self._sohbet_var(cid):
                k = self.kayitlar()
                k.pop(cid, None)  # en son kullanılan sona
                k[cid] = {"sid": t["sid"], "uuid": t["uuid"], "son": _oz(cevap), "model": t["model"],
                          # FRIDAY cevabı değiştirdiyse (ör. "yaptım" dedi ama araç başarısızdı) sonraki turda doğrusu gider
                          "duzelt": _harfler(cevap) not in _harfler(t["ham"])}
                self._yaz(DOSYA, k)
                t["yeni"] = False
            return cevap
        finally:
            self.tur = None
            if t["yeni"]:  # ilk turu tamamlanmayan oturum
                self._dosya_sil(t["sid"])

    def chat(self, messages, tools=None, **kw):
        t = self.tur
        if t is None or messages is not t["messages"]:  # arka plan işi, özet: oturumsuz, eskisi gibi
            return self.asil_chat(messages, tools, **kw)
        ilk = t["sid"] is None
        if ilk:
            self._bagla(t)
        akan, on_text = [], kw.pop("on_text", None)

        def yaz(metin):
            akan.append(1)
            if on_text:
                on_text(metin)
        kw["on_text"] = yaz
        try:
            return self._sor(t, messages, tools, kw)
        except self.cb.ClaudeError as e:
            if e.code != "failed" or not ilk or t["yeni"] or akan:
                raise
        # kayıtlı oturum açılmadı (dosya bozuk, sürüm değişti...): sohbet kayıtlı geçmişten yeni oturumla sürer
        eski = t["sid"]
        self._ac(t)
        msg = self._sor(t, messages, tools, kw)
        self._dosya_sil(eski)
        return msg

    def _ac(self, t):
        t.update(sid=str(uuid.uuid4()), uuid=None, yeni=True, nesne=[])

    def _bagla(self, t):
        """Turun ilk isteği: sohbetin oturumu ya da (yoksa, dosyası kayıpsa, geçmişle uyuşmuyorsa) yeni oturum."""
        e = self.kayitlar().get(t["cid"]) or {}
        m = t["messages"]
        i = next((i for i in range(len(m) - 1, 0, -1)
                  if m[i].get("role") == "assistant" and _oz(m[i].get("content")) == e.get("son")), None)
        if i is None or not e.get("uuid") or not (self.klasor() / f"{e.get('sid')}.jsonl").is_file():
            if e.get("sid"):
                self._dosya_sil(e["sid"])
            return self._ac(t)
        t.update(sid=e["sid"], uuid=e["uuid"], nesne=[m[i - 1] if e.get("duzelt") else m[i]])

    def _yeni_satirlar(self, t):
        m, bilinen = t["messages"], {id(x) for x in t["nesne"]}
        i = next((i for i in range(len(m) - 1, -1, -1) if id(m[i]) in bilinen), len(m) - 2)
        return m[i + 1:] or m[-1:]

    def _sor(self, t, messages, tools, kw):
        if t["uuid"]:
            s = {"rows": self._yeni_satirlar(t), "args": ("--resume", t["sid"], "--resume-session-at", t["uuid"])}
        else:
            s = {"rows": self.baslangic(messages), "args": ("--session-id", t["sid"])}
        s["ekler"] = sunucu_ekler.bloklar(s["rows"])
        son = messages[-1]
        t["tamam"] = False
        try:
            msg = self.asil_chat(messages, tools, session=s, **kw)
        finally:
            if s["ekler"]:  # Claude Code gönderilen resmin bir kopyasını geçici klasöre yazar; asıl kopya oturum dosyasında
                shutil.rmtree(os.environ.get("CLAUDE_CODE_TMPDIR") or "", ignore_errors=True)
        if s.get("uuid"):
            t.update(uuid=s["uuid"], model=s.get("model"), nesne=[son, msg], ham=t["ham"] + (msg.get("content") or ""), tamam=True)
        return msg

    def baslangic(self, messages):
        """Yeni oturumun ilk satırları: son SON_TUR konuşma olduğu gibi (eski araç çıktıları kırpılır), öncesi kısa özet."""
        T = self.turn
        m = [dict(x) for x in messages if x.get("role") != "system"]
        ozet = [ln for x in m if T._content_text(x.get("content")).startswith(T.SUMMARY_PREFIX)
                for ln in T._content_text(x["content"]).rstrip(")").splitlines()[1:]]
        m = [x for x in m if not T._content_text(x.get("content")).startswith(T.SUMMARY_PREFIX)]
        bas = T._user_idxs(m)
        for x in m[:bas[-1] if bas else 0]:
            T._clip_tool(x, ARAC_KIRP, protect=False)
        kes = bas[-SON_TUR - 1] if len(bas) > SON_TUR else 0  # + şu anki istek
        eski, kalan = m[:kes], m[kes:]
        sinir = [*T._user_idxs(eski), len(eski)]
        ozet += ["- " + n for a, b in zip(sinir, sinir[1:]) if (n := T._summarize_turn_slice(eski[a:b]))]
        if ozet:
            govde = "\n".join(ozet)[-OZET_EN_COK:]
            kalan = [{"role": "user", "content": f"{T.SUMMARY_PREFIX}\n{govde})"}, *kalan]
        return kalan


def kur(F, turn, oku, yaz):
    """Claude beynini oturumlu ve 50 binde özetleyen hâle getirir. Etiket kalıcı olur: oturumda kalan eski araç çağrıları
    yeniden başlatmadan sonra da aynı biçimdedir ve sistem metni (istem önbelleği) değişmez."""
    cb = F.claudebrain
    e = oku("etiket.json", None)
    if not isinstance(e, str) or not re.fullmatch(r"arac-[0-9a-f]{8}", e):
        e = cb.TAG
        yaz("etiket.json", e)
    cb.TAG, cb.OPEN, cb.CLOSE = e, f"<{e}>", f"</{e}>"
    cb.CALL = re.compile(re.escape(cb.OPEN) + r"(.*?)" + re.escape(cb.CLOSE), re.S)
    cb.SYSTEM += ACIKLAMA
    ortam = cb._env
    cb._env = lambda: {k: v for k, v in ortam().items() if k not in ("DISABLE_AUTO_COMPACT", "DISABLE_COMPACT")} | ORTAM
    return Oturumlar(F, turn, oku, yaz)
