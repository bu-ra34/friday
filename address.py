"""Söz FRIDAY'e mi söylendi, yoksa FRIDAY'den mi söz ediliyor?

Adı cümlede geçince hemen cevap vermek yerine cümlenin yapısına bakar: "Friday, ışığı kapat" ona söylenmiştir;
"Friday'i güncelledim", "Friday ile uğraştın", "Friday çok yavaş çalışıyor" ondan söz eder. Modelsiz, yalnızca metin
kuralı (mikrosaniyeler): uyanma hızını etkilemez. Emin olamazsa "bana değil" der, FRIDAY susar.

    check("Friday'e yeni bir model ekleyelim") -> (False, "")
    check("ışığı kapat Friday")                -> (True, "ışığı kapat")
    check("bugün hava güzel")                  -> (None, "")      # adı geçmiyor

Kurallar sırayla: (1) ad çekim eki aldıysa ya da ardından ile/için/gibi/projesi ... geliyorsa söz konusudur;
(2) emir, "-r mısın", 2. kişi, soru, selam varsa seslenmedir; (3) cümle 3. kişiyle bitiyorsa ("uyandı", "çalışmıyor")
ve başka öznesi yoksa söz konusudur. Örnekler ve başarı oranı: eval/address_cases.py, eval/test_address.py.
"""
import re

# Harf sayısı değişmeden küçült ve Türkçe harfleri sadeleştir: tiny Whisper noktaları sık düşürür, eşleşen yerler
# de özgün metinle aynı kalmalı (komut oradan kesilir).
_FOLD = str.maketrans("İIŞĞÜÖÇÂÎÛışğüöçâîû’‘`´", "iisguocaiuisguocaiu''''")


def fold(text):
    return "".join(c if len(c) == 1 else c[0] for c in (ch.lower() for ch in (text or "").translate(_FOLD)))


# Adın Whisper'ın yazabildiği biçimleri (voice.WAKE ile aynı, sadeleştirilmiş harflerle) + isteğe bağlı çekim eki
_CORE = (r"(?:[fp]h?[rl][aeiy]{1,3}\s*-?\s*d[aei]y?|fir[ae]y\s*-?\s*d[aei]y?|fire\s*day|fr[ae]d+[iy]e?)")
_SUFFIX = (r"(?:'\s?(?P<apo>[a-z]+)"
           r"|(?P<sfx>(?<=y)(?:[iu]|[ea]|[iu]n)|y[iuea]|n[iu]n|[dt][ea]n?(?:ki\w*)?|y?l[ea]|l[ea]r\w*|c[iu]))?")
NAME = re.compile(r"\b" + _CORE + _SUFFIX + r"(?![a-z0-9]|'[a-z])")
_FOND = re.compile(r"(?:c[iu][mk]|c[iu]g[iu]m|[iu]?m)$")  # "Friday'cim": seslenme


def _set(words):
    return frozenset(words.split())


# Adın hemen ardından gelince FRIDAY'i cümlenin konusu yapan sözcükler (Whisper araya virgül koysa bile)
_ABOUT_NEXT = re.compile(
    r"(?:ile|icin|gibi|kadar|hakkinda\w*|adl[iu]|isimli|denen|denilen|yerine|uzerin\w+|tarafindan|sayesinde|yuzunden|"
    r"disinda|m[iu]|m[iu]yd[iu]|"
    r"de(?:d[iu](?:m|n|k|g\w+|l[ea]r)?|rken|yince|yip|mek\w*|meden|nen|mis\w*|sem)|di(?:ye|yen\w*|yor\w*|yince)|"
    r"(?:proje|uygulama|depo|repo|pencere|dosya|logo|site|sayfa|guncelleme)s[iu]\w*|"
    r"(?:program|kod|surum|klasor|gorev|asistan|oturum|versiyon)[iu]n\w+)$")
# Bunlar emirle birlikteyse seslenmedir: "Friday programı kapat", "Friday adımı söyle"
_ABOUT_SOFT = re.compile(
    r"(?:ve|veya|yahut|ad[iu](?!m)\w*|ism[iu]\w*|olan\w*|olarak|olsun|olsa|degil\w*|ise|bile|haric|dahil|var|"
    r"(?:program|kod|surum|klasor|gorev|asistan|oturum|versiyon)[iu])$")
# Tiny Whisper eki ayrı sözcük yazar: "Friday e yeni bir model". Virgülle ayrılmışsa ek sayılmaz.
_LOOSE_SUFFIX = _set("i e u in un yi yu ye ya nin nun de da den dan le la ler lar mi mu")

_FILLER = _set("hey hay hei ya ee eee e a aa ah oh sey hadi haydi peki tamam bak bi evet hayir yok simdi ok okey "
               "merhaba selam gunaydin alo pardon lutfen bakar misin")
_LINK = _set("bir de o zaman ama mesela yani cunku iste abi abla kanka hocam")  # başta olabilir ama seslenme kanıtı değildir
_GREET = _set("merhaba selam gunaydin tesekkur tesekkurler sagol sag eyvallah aferin bravo gorusuruz hoscakal "
              "gunler geceler aksamlar tunaydin alo pardon affedersin")
_TAIL = _set("lutfen hemen artik bakalim ya yine bence simdi bana bir bi de da suna sunu bunu buna onu ona biraz hadi "
             "tekrar gene ama iste sen az once "
             "galiba sanirim herhalde aslinda gercekten bugun yarin dun su an turlu")

_IMPERATIVE = _set(
    "ac kapat kapa cal soyle goster bul yaz gonder ara oku hatirlat kur ayarla sil kaydet baslat durdur dur sus bak "
    "anlat ekle yap ver al getir indir yukle calistir kilitle uyu uyan dinle gec sor duzelt cevir ozetle hesapla "
    "listele et tekrarla hazirla olustur kis artir arttir azalt cik gir yolla at tasi kopyala yapistir kes degistir "
    "guncelle bekle gel git don birak basla bitir iptal devam vazgec sec tikla bagla baglan paylas yazdir say konus "
    "acikla kontrol temizle tara coz planla ogren unut not duzenle yanit cevapla kal buyut kucult yukselt alcalt "
    "kisalt uzat karistir atla sustur incele karsilastir tamamla onayla reddet dene hesapla arastir oner fulle sondur siradaki "
    "sonraki uyandir bildir hallet")
# Bunlar cümlenin ortasında da emirdir ("listemi aç karışık modda"); "al", "yaz", "geç" gibi çok anlamlılar değil
_IMPERATIVE_ANY = _set("ac kapat cal soyle goster gonder hatirlat ayarla kaydet baslat durdur anlat calistir kilitle "
                       "duzelt cevir ozetle hesapla listele sustur kes oner fulle")
_IMPERATIVE_SFX = re.compile(r"\w{2,}(?:s[ae]n[ae]|[iu]ver)$")
_YOU = re.compile(
    r"\b(?:m[iu]s[iu]n(?:[iu]z)?|m[iu]yd[iu]n|(?:nasil|neredey?|kim|ne|iyi|guzel|harika|super|tatli|akilli|zeki|haklis?i?)"
    r"s[iu]n(?:[iu]z)?|\w+(?:yor|[ae]c[ae]k|[aeiu]r|m[ae]z)s[iu]n(?:[iu]z)?|\w+[dt][iu]n m[iu]|"
    r"\w+[aeiu]r m[iu]y[iu]m|cok \w+s[iu]n)\b")
_ASK = re.compile(r"\b(?:ne|neler|nedir|neydi|neyi|kac\w*|nasil|nere\w*|kim\w*|hangi\w*)\b")
_ASK_ALONE = _set("nerede nasil kim")
_ASK_WHY = re.compile(r"\b(?:niye|neden|nicin)\b")
_ME = re.compile(r"\w+(?:[dt][iu]m|[dt][iu]k|yorum|yoruz|c[ae]g[iu]m|c[ae]g[iu]z|[ae]y[iu]m|[ae]l[iu]m|[aeiu]r[iu]m)$")
_ME_NOT = _set("yardim adim kadim")
# 1. kişiyle, nesnesiz: "Friday kullanıyorum", "Friday yaptım" -> FRIDAY nesne
_ME_OBJ = re.compile(r"(?:kullan|yap|gelistir|yaz|guncelle|duzelt|kur|indir|anlat|goster|sil|kapat|sev|dene|calistir)"
                     r"(?:i|u|iy|[dt]|m|ec|ac|e|a|y)\w*$|ac(?:t|iyor|ac)\w*$")
_THIRD = re.compile(
    r"\w{2,}(?:[iu]yor(?:du|mus|lar)?|[dt][iu]|[dt][iu]l[ea]r|m[iu]s(?:t[iu])?|[ae]c[ae]k(?:t[iu])?|m[ae]z|"
    r"m[iu]yor|s[iu]n(?:l[ea]r)?)$")
_THIRD_NOT = _set("simdi hadi haydi kendi yedi adi tadi kedi butun uzun gelecek yemek icecek neydi")
# Aktarılan söz: "Friday emin misiniz dedi"
_SAID = re.compile(r"(?:de(?:di|mis|di ki)|diyor\w*|sor(?:du|mus|uyor)|soyle(?:di|mis))$")
_STATE = re.compile(
    r"(?:var|yok|degil|yavas|hizli|iyi|kotu|guzel|kapali|acik|hazir|bozuk|aptal|akilli|zeki|salak|harika|super|sacma|"
    r"yeni|eski|benim|bizim|baska|boyle|oyle|burada|orada|nerede|asistan\w*|lazim|gerek)$")
# Öznesi olmayan 3. kişi cümlede özne FRIDAY'dir; bunlar özne sayılmaz (zarf, zamir, FRIDAY'in yaptığı işin adı)
_NOT_SUBJECT = _set(
    "cok daha en bugun dun yarin simdi su an hala henuz yine gene hep bazen artik sonunda nihayet gercekten galiba "
    "sanirim bence sence az once biraz iyi kotu guzel yavas hizli yanlis dogru kendi kendine kendini kendisi beni seni "
    "onu bizi bana sana ona bize bunu sunu bir sey seyi bile gece sabah aksam gun gecen neden niye nicin ne nasil "
    "zaman nerede kim cevap yanit ses hata komutu adini adimi sesimi hic tam birden aniden mi mu degil de da ki sen ben "
    "o gibi kadar bu demeden her surekli tekrar hemen kac kere defa ayni")
_OBLIQUE = re.compile(r"\w{2,}(?:'?[dt][ae]n?|'l[ae]|'[iyuea]\w*|[iu]nc[ae]|s[ae]m|m[ae]d[ae]n|ken|d[iu]g[iu]m?d[ae]|"
                      r"[iu]p|'n[iu]n|\w[iu]n[iu]|\w+y[iu])$")
_BEFORE_ABOUT = re.compile(
    r"(?:bu|su|o|ad[iu]\w*|ism[iu]\w*|nerede|kim|hani|ne|black|blek|kara|degil|yani|mi|mu|ben|sen|ve|ile|"
    r"\w{2,}(?:y?[ae]n|d[iu]g[iu]m?))$")
_BEFORE_OK = _set("lutfen neden zaten hemen aslinda yeniden birden")
_OTHERS = _set("claude klod siri alexa jarvis anne baba ben biz")
_WORD = re.compile(r"[a-z0-9][a-z0-9']*")
_SENT = re.compile(r"[.!?…]+(?=\s|$)")


_TRIM = " ,.!?…'\"“”‘’"


def _words(s):
    return _WORD.findall(s)


def _core_end(words):
    """Cümle sonundaki dolgu sözcükleri atar: "bir baksana şuna" -> [..., "baksana"]."""
    w = list(words)
    while len(w) > 1 and w[-1] in _TAIL:
        w.pop()
    return w


def _calls(clause):
    """Cümlecikte seslenme kanıtı: emir, 2. kişi ya da selam/teşekkür."""
    words = _words(clause)
    end = _core_end(words)
    if not end:
        return False
    if _third(words) is None and any(w in _IMPERATIVE_ANY or w in _GREET for w in words):
        return True
    last = end[-1]
    return bool(last in _IMPERATIVE or last[-2:] in ("ma", "me") and last[:-2] in _IMPERATIVE  # "unutma"
                or _IMPERATIVE_SFX.match(last) or _YOU.search(clause))


def _third(words):
    """Cümlecik 3. kişi yüklemle mi bitiyor? (yüklemin yeri) ya da None."""
    w = _core_end(words)
    if w and w[-1] in ("mi", "mu"):
        w = w[:-1]
    if w and _THIRD.match(w[-1]) and w[-1] not in _THIRD_NOT:
        return len(w) - 1
    return None


def _has_subject(words):
    return any(w not in _NOT_SUBJECT and not _OBLIQUE.match(w) and words[i + 1:i + 2] != ["ile"]
               for i, w in enumerate(words))


def _after(post, comma, strict):
    """Addan sonrası `post` iken seslenme mi: True / False (ondan söz ediliyor) / None (belirsiz)."""
    words = _words(post)
    if not words:
        return None
    first = words[0]
    if _ABOUT_NEXT.match(first) or re.match(r"\s*ya da ", post):
        return False
    if _ABOUT_SOFT.match(first) and not comma and not _calls(post):
        return False
    if not comma and first in _LOOSE_SUFFIX and not re.match(r"\s*\w+\s*,", post):
        return False
    clauses = [c for c in re.split(r"[,;:]", post) if _words(c)]
    head = clauses[0]
    hw = _words(head)
    end = _core_end(hw)
    if _SAID.match(end[-1]):
        return False if not comma else None
    if _calls(head):
        return True
    verdict = None
    asks = end[-1] in ("mi", "mu")
    t = _third(hw)
    if t is not None:
        subject = _has_subject(hw[:t])
        if not subject and not (re.search(r"\b(?:ne|kim|kac) \w+$", " ".join(end)) and
                                any(re.match(r"\w+[dt][ae]$", w) for w in hw[:t])):  # "ekranda ne yazıyor"
            return False  # "Friday (bugün) çalışmıyor": özne FRIDAY
        if "canim" in hw or comma or (_ASK.search(head) or asks) and not _ASK_WHY.search(head):
            verdict = True  # "Friday yağmur yağacak mı", "Friday toplantım ne zaman başlıyor"
    elif hw[0] == "bir" or "yasinda" in hw and not comma:  # "Friday bir yapay zeka", "Friday kaç yaşında"
        verdict = True if comma and not strict else None
    elif _ASK.search(head):  # "Friday nerede", "Friday nasıl" ona sorulmaz
        verdict = True if len(hw) > 1 or comma and hw[0] not in _ASK_ALONE else None
    elif end[-1] not in _ME_NOT and _ME.match(end[-1]):
        obj = _ME_OBJ.match(end[-1]) and not comma and not _has_subject(hw[:len(end) - 1])
        verdict = False if obj else None if strict else True
    elif asks and _has_subject(end[:-2]):  # "Friday bugün hava güzel mi"
        verdict = None if strict else True
    elif end[-1].startswith("asistan") or any(w in ("bence", "sence", "benim") for w in hw):
        verdict = None
    elif asks or _STATE.match(end[-1]):  # "Friday, hava çok güzel" / "Friday, artık daha hızlı"
        verdict = True if comma and not strict and (len(hw) == 1 or _has_subject(end[:-1])) else None
    elif comma or len(hw) <= 3:
        verdict = None if strict else True  # "Friday, sonraki şarkı"
    if verdict is None and any(_calls(c) for c in clauses[1:]):
        return True
    return verdict


def _before(pre, comma):
    """Ad cümlenin sonundayken öncesi `pre`: "ışığı kapat Friday" / "projemin adı Friday"."""
    words = _words(pre)
    if words[0] in _OTHERS and not _calls(pre):
        return False
    if words[-1] not in _BEFORE_OK | _IMPERATIVE and _BEFORE_ABOUT.match(words[-1]) and not _YOU.search(pre):
        if not (words[-1] in ("mi", "mu") and _third(words) is not None):
            return False
    if _calls(pre) or _ASK.search(pre):
        return True
    if words[-1] in ("mi", "mu") and _third(words) is not None:
        return True
    return True if comma else None


def _mention(text, low, m):
    """Tek bir ad geçişi: (seslenme mi, komut)."""
    sfx = m.group("apo") or m.group("sfx")
    if sfx and not (m.group("apo") and _FOND.match(sfx)):
        return False, ""
    start = 0
    for s in _SENT.finditer(low, 0, m.start()):
        start = s.end()
    stop = _SENT.search(low, m.end())
    end = stop.start() if stop else len(low)
    pre, post = low[start:m.start()], low[m.end():end]
    comma_before, comma = pre.rstrip().endswith(","), post.lstrip().startswith(",")
    rest = text[m.end():]
    if not _words(post) and not _words(pre):  # ad tek başına cümle: "Friday." / "Friday. Işığı kapat."
        if _words(low[end:]):
            nxt = next(c for c in _SENT.split(low[end:]) if _words(c))
            return _after(nxt, True, False), rest
        if not _words(low[:start]):
            return True, ""
        prev = [c for c in _SENT.split(low[:start]) if _words(c)][-1]  # "Işığı kapat. Friday."
        at = low.rfind(prev, 0, start)
        return _before(prev, False), text[at:at + len(prev)]
    pw = _words(pre)
    if not _words(post):
        if all(w in _FILLER for w in pw):
            greet = any(w in _GREET or w == "tamam" for w in pw)
            return True, text[start:m.start()] if greet else rest
        return _before(pre, comma_before), text[start:m.start()] + (" " + rest if _words(low[end:]) else "")
    if all(w in _FILLER for w in pw):
        return _after(post, comma, False), rest
    if all(w in _FILLER or w in _LINK for w in pw):
        return _after(post, comma, not comma), rest
    if pw[0] in _OTHERS or pw[-1] in ("black", "blek", "bu", "su", "o") \
            or re.match(r"(?:ad|ism)[iu]n?[iu]?$", pw[-1]):  # "adını Friday koydum"
        return False, ""
    verdict = _after(post, comma, True)
    if verdict is None and (comma or comma_before) and _calls(pre):
        verdict = True
    return verdict, text[start:m.start()] + " " + rest


def check(text):
    """(seslenme mi, komut). None: adı hiç geçmiyor. False: adı geçiyor ama ona söylenmedi ya da belirsiz.
    True'da komut, addan arındırılmış sözdür; yalnızca adı söylendiyse "" ("Efendim?" denir)."""
    text = " ".join((text or "").split())
    low = fold(text)
    found = False
    for m in NAME.finditer(low):
        found = True
        verdict, command = _mention(text, low, m)
        if verdict:
            command = re.sub(r"\s+", " ", re.sub(r"\s*,\s*,?\s*", ", ", command)).strip(_TRIM)
            again = NAME.match(fold(command))  # "Friday, Friday" / "Friday Friday ışığı kapat"
            while again and not (again.group("apo") or again.group("sfx")):
                command = command[again.end():].strip(_TRIM)
                again = NAME.match(fold(command))
            return True, command
    return (False if found else None), ""
