"""core.py testleri: ağ, gerçek beyin, Spotify/Google ve gerçek memory.db KULLANILMAZ (hepsi sahte/geçici).
Çalıştırma: cd mobile && python -m unittest discover -s tests"""
import contextlib
import hashlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

MOBILE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(MOBILE))
os.environ["FRIDAY_MOBILE_DB"] = os.path.join(tempfile.gettempdir(), "friday_mobile_test_unused.db")

import core  # noqa: E402

# PC'deki gerçek bilgilerin ortalaması ~94 karakter; bunlar ~90-110 (25 tane, birbirine benzemeyen)
FACTS = [
    "Kullanıcıya sadece 'Efendim' diye hitap et, ismini asla kullanma; cevaplar kısa ve net olsun.",
    "Kullanıcı yerel çalışan kişisel asistanı FRIDAY'i kendisi geliştiriyor, Python ve llama.cpp kullanıyor.",
    "Kullanıcının bilgisayarında RTX 4060 Laptop ekran kartı ve 16 GB RAM var, Windows 11 kullanıyor.",
    "Kullanıcının telefonu orta sınıf bir Android 5G; FRIDAY'in telefon sürümünü Termux üzerinde çalıştırıyor.",
    "Kullanıcı Spotify Premium kullanıyor, çalışırken genelde sakin elektronik ve lo-fi müzik dinliyor.",
    "Kullanıcı Türkçe rock seviyor; Duman, Manga ve Mor ve Ötesi en sevdiği gruplar arasında.",
    "Kullanıcı sabahları kahveyi şekersiz içiyor, akşamları ise bitki çayını tercih ediyor.",
    "Kullanıcı hafta içi genellikle saat yedi buçukta uyanıyor ve alarmların beş dakika arayla kurulmasını istiyor.",
    "Kullanıcı Opera GX tarayıcısını kullanıyor; tarayıcının RAM sınırlayıcısı açık tutuluyor.",
    "Kullanıcı Google Takvim'i telefonuyla senkron kullanıyor ve önemli işleri oraya ekletiyor.",
    "Kullanıcı Gmail kullanıyor; FRIDAY mailleri sadece okuyabilir, asla mail gönderemez.",
    "Kullanıcının annesi FRIDAY'e birinci seviye profille kayıtlı, sadece sohbet ve müzik izni var.",
    "Kullanıcı uzun açıklamalardan hoşlanmıyor, önce sonucu sonra gerekirse kısa gerekçeyi duymak istiyor.",
    "Kullanıcı yapay zekâ modellerinin hızını ölçmeyi seviyor, token/saniye değerlerini takip ediyor.",
    "Kullanıcı futbolla ilgileniyor ve Galatasaray maçlarını kaçırmamaya çalışıyor.",
    "Kullanıcı İstanbul'da yaşıyor; hava durumunu sorduğunda İstanbul için bakılmalı.",
    "Kullanıcı kod yazarken bildirimlerin sessize alınmasını, sadece acil işlerin söylenmesini istiyor.",
    "Kullanıcı yeni teknolojileri denemeyi seviyor ama sistemini bozabilecek ayarlara karşı temkinli.",
    "Kullanıcı yemekte acı sevmiyor; en sevdiği yemek mantı, haftada bir dışarıda yemek yiyor.",
    "Kullanıcı akşamları spor salonuna gidiyor; antrenman sırasında hareketli müzik açılmasını istiyor.",
    "Kullanıcının kedisi var, adı Pamuk; mama saatlerini unutmamak için hatırlatıcı kurduruyor.",
    "Kullanıcı İngilizce kaynak okuyabiliyor ama FRIDAY'in her zaman Türkçe cevap vermesini istiyor.",
    "Kullanıcı fiyatları ve döviz kurunu sık soruyor; güncel bilgi için internette aranmalı.",
    "Kullanıcı yeni bir dizüstü bilgisayar almayı düşünüyor, pil ömrü ve sessizlik onun için önemli.",
    "Kullanıcı gece yarısından sonra yüksek sesli bildirim istemiyor, sadece titreşim tercih ediyor.",
]

# phone.py'nin araçlarına benzer sahte telefon araçları (gerçek phone.py testte yüklenmez)
PHONE_FAKE = {
    "set_alarm": ("Telefonda gerçek alarm kur. Birden çok saat virgülle verilebilir",
                  {"time": {"type": "string", "description": "'07:30' ya da '07:30, 07:35'"},
                   "label": {"type": "string", "description": "alarm adı"}}, ["time"]),
    "set_timer": ("Saat uygulamasında geri sayım zamanlayıcısı kur",
                  {"minutes": {"type": "string"}, "seconds": {"type": "string"}}, []),
    "notify": ("Telefona bildirim gönder", {"title": {"type": "string"}, "text": {"type": "string"}}, ["title"]),
    "battery": ("Pil yüzdesi, şarj durumu ve sıcaklığı", {}, []),
    "flashlight": ("El fenerini aç (true) ya da kapat (false)", {"on": {"type": "string"}}, []),
    "volume": ("Ses seviyesini ayarla (0-15 ya da yüzde). Boş seviye = mevcut durum",
               {"level": {"type": "string"}, "stream": {"type": "string"}}, []),
    "open_url": ("Linki telefonun tarayıcısında aç", {"url": {"type": "string"}}, ["url"]),
    "open_app": ("Telefonda uygulama aç (spotify, whatsapp, youtube, kamera, saat, ayarlar...)",
                 {"name": {"type": "string"}}, ["name"]),
    "get_clipboard": ("Panodaki (kopyalanan) metni oku", {}, []),
    "set_clipboard": ("Metni panoya kopyala", {"text": {"type": "string"}}, ["text"]),
}


def register_fake_phone():
    for name, (desc, params, req) in PHONE_FAKE.items():
        core.tool(name, {"phone"}, desc, params, req)(lambda **kw: "tamam")


def unregister_fake_phone():
    for name in PHONE_FAKE:
        core.TOOLS.pop(name, None)


class DBCase(unittest.TestCase):
    """Her test geçici bir telefon veritabanıyla başlar."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        core.open_db(Path(self.tmp.name) / "mobile.db")
        core.STATE.update(sections=[], text="")
        core.CANCEL.clear()

    def tearDown(self):
        core._db.close()
        core._db = None
        self.tmp.cleanup()


# --- Yönlendirme -------------------------------------------------------------------------------------------
class RouterTest(unittest.TestCase):
    CASES = {
        "music": ["Tarkan'dan bir şarkı çal", "sarki cal", "MÜZİK aç", "muzik dinlemek istiyorum",
                  "spotify'da ne çalıyor", "çalma listemi aç", "playlistlerimi göster", "sonraki şarkıya geç",
                  "bir şeyler dinle", "Duman çalsana", "müziği duraklat"],
        "calendar": ["takvimime bak", "yarın ne var", "yarin ne var", "toplantım saat kaçta", "randevu ekle",
                     "bu hafta neler var", "etkinliklerimi göster", "TAKVİM"],
        "mail": ["maillerimi oku", "yeni e-posta var mı", "eposta geldi mi", "gmail'e bak", "iletilerim",
                 "okunmamış mailler", "gelen kutusunda ne var"],
        "web": ["internette ara: python 3.14 yenilikleri", "Einstein kimdir", "kuantum nedir", "son haberler",
                "hava durumu nasıl", "dolar ne kadar", "bunu araştır", "Galatasaray maçı ne zaman", "kac yasinda"],
        "phone": ["7'de alarm kur", "beni sabah uyandır", "10 dakikalık zamanlayıcı", "pil kaç", "şarj durumu",
                  "feneri aç", "fener kapat", "sesi kıs", "sesi aç", "bildirim gönder", "whatsapp'ı aç",
                  "panoya kopyala", "parlaklığı artır", "uygulamayı aç", "bana 5 dk sonra hatırlat"],
        "memory": ["bunu unutma", "benim adım Tuğra", "aklında tut: kahveyi şekersiz içerim", "hatırla bunu"],
    }

    def test_sections(self):
        for section, texts in self.CASES.items():
            for t in texts:
                with self.subTest(section=section, text=t):
                    self.assertIn(section, core.route(t))

    def test_gaps_found_by_teacher_data(self):
        """Komutlar doğru aracı almalı (öğretmen verisinde 'route_miss' çıkanlar)."""
        import phone  # noqa: F401  telefon araçlarını kaydeder
        cases = {"blok3 aç": "spotify_play", "20 ler listesini aç": "spotify_play",
                 "sıraya amo988 elveda ekle": "spotify_queue", "durdur": "spotify_control",
                 "bu parça kimin": "spotify_now", "sesi sıfırla": "volume", "sesi fulle": "volume",
                 "telefonu sessize al": "volume", "müzik sesini yarıya indir": "volume",
                 "beni 7de kaldır": "set_alarm", "yarın 3te hatırlat": "set_alarm",
                 "site aç: eksisozluk.com": "open_url", "bu siteyi aç: osym.gov.tr": "open_url",
                 "spotifydan mail gelmiş mi": "read_mail", "tiktok aç": "open_app"}
        for t, tool in cases.items():
            with self.subTest(text=t):
                self.assertIn(tool, core.fit_sections(core.route(t), t)[1])

    def test_calling_someone_is_not_web(self):
        for t in ("annemi ara", "mert'i ara", "babamı arar mısın"):
            with self.subTest(text=t):
                self.assertNotIn("web", core.route(t))
        self.assertIn("web", core.route("dolar kurunu ara"))

    def test_bir_de_is_follow_up(self):
        self.assertIn("phone", core.route("bir tane de 7:10a kur", ["phone"]))

    def test_no_false_hits(self):
        for t, wrong in [("bugün çok çalıştım", "music"), ("iletişim kurmak zor", "mail"),
                         ("saat kaç", "web"), ("arabam bozuldu", "web"), ("bana hatırlat", "memory"),
                         ("alışveriş listesi yapalım mı", "music")]:
            with self.subTest(text=t):
                self.assertNotIn(wrong, core.route(t))

    def test_chat_fallback(self):
        for t in ["merhaba", "nasılsın bugün", "bana bir fıkra anlatır mısın lütfen", "teşekkür ederim FRIDAY"]:
            self.assertEqual(core.route(t), ["chat"], t)

    def test_multi_section(self):
        r = core.route("toplantıdan önce alarm kur ve maillerimi oku")
        self.assertEqual(set(r), {"phone", "calendar", "mail"})

    def test_follow_up_keeps_previous(self):
        self.assertEqual(core.route("evet", ["music"]), ["music"])
        self.assertEqual(core.route("bir daha", ["web"]), ["web"])
        self.assertEqual(core.route("onu aç", ["mail"])[0], "phone")  # "aç" telefon, mail de korunur
        self.assertIn("mail", core.route("onu aç", ["mail"]))
        self.assertEqual(core.route("tamam o zaman ikincisini de kontrol eder misin", ["calendar"]), ["calendar"])
        # Uzun ve yeni konulu mesaj önceki bölümü taşımaz
        self.assertEqual(core.route("bana uzun bir hikaye anlatır mısın lütfen", ["music"]), ["chat"])
        self.assertEqual(core.route("evet", ["chat"]), ["chat"])

    def test_fold(self):
        self.assertEqual(core.fold("ŞARKI İSTİYORUM çağ"), "sarki istiyorum cag")


# --- Araç kaydı ve istem bütçesi -----------------------------------------------------------------------------
class SpecsTest(DBCase):
    def setUp(self):
        super().setUp()
        register_fake_phone()
        for f in FACTS:
            core.add_fact(f)

    def tearDown(self):
        unregister_fake_phone()
        super().tearDown()

    def names(self, sections, text=""):
        return [s["function"]["name"] for s in core.specs_for(sections, text)]

    def test_section_tools_plus_remember(self):
        self.assertEqual(self.names(["calendar"]), ["google_events", "google_add_event", "remember"])
        self.assertEqual(self.names(["mail"]), ["read_mail", "open_mail", "remember"])
        self.assertEqual(self.names(["web"]), ["web_search", "read_url", "remember"])
        self.assertEqual(self.names(["chat"]), ["remember"])
        self.assertEqual(self.names(["memory"]), ["remember"])
        music = self.names(["music"])
        self.assertTrue(all(n.startswith("spotify_") for n in music[:-1]) and music[-1] == "remember")

    def test_narrowing_by_hint(self):
        self.assertEqual(self.names(["phone"], "pil kaç"), ["battery", "remember"])
        self.assertEqual(self.names(["phone"], "sabah 7'de alarm kur"), ["set_alarm", "remember"])
        self.assertEqual(self.names(["music"], "sonraki şarkıya geç"), ["spotify_control", "remember"])
        self.assertIn("spotify_taste", self.names(["music"], "sakin bir şey çal"))
        # ipucu yoksa bölümün bütün araçları
        self.assertEqual(len(self.names(["phone"], "telefon")), len(PHONE_FAKE) + 1)

    def test_tool_cap(self):
        secs, names = core.fit_sections(["music", "web", "mail"], "şarkı çal, internette ara, maillerimi oku")
        self.assertLessEqual(len(names), core.MAX_TOOLS)
        self.assertIn("music", secs)
        self.assertEqual(names[-1], "remember")
        for n in names:  # her araç seçilen bir bölümden
            self.assertTrue(core.TOOLS[n]["sections"] & set(secs) or n == "remember")

    def test_prompt_budget(self):
        fl = core.facts()
        self.assertEqual(len(fl), 25)
        for s in core.SECTION_ORDER + ["chat"]:
            with self.subTest(section=s):
                self.assertLess(core.prompt_tokens_estimate([s], fl), 2000)
        self.assertLess(core.prompt_tokens_estimate(["phone"], fl, "telefon"), 2000)  # daraltılmamış telefon

    def test_stable_prefix(self):
        fl = core.facts()
        prefix = core.stable_prefix(fl)
        systems = [core.build_system([s], fl) for s in core.SECTION_ORDER + ["chat"]]
        for s in systems:
            self.assertTrue(s.startswith(prefix))
        self.assertEqual(core.build_system(["music"], fl), core.build_system(["music"], fl))
        self.assertNotIn(core.now_str()[:10], prefix)  # tarih/saat sistem mesajında değil

    def test_facts_capped(self):
        for i in range(30):
            core.add_fact(f"Çok uzun yeni bilgi numarası {i} " + hashlib.sha256(str(i).encode()).hexdigest() * 3)
        fl = core.facts()
        self.assertLessEqual(len(fl), core.FACTS_MAX)
        self.assertLessEqual(sum(len(f) + 3 for f in fl), core.FACTS_CHARS)
        self.assertIn("numarası 29", fl[-1])  # en yeni sonda


# --- Hafıza --------------------------------------------------------------------------------------------------
class MemoryTest(DBCase):
    def test_remember_dedup(self):
        self.assertEqual(core.remember("Kullanıcı kahveyi şekersiz içer."), "Kaydedildi.")
        self.assertEqual(core.remember("kullanıcı kahveyi şekersiz içer"), "Bu zaten kayıtlı.")
        self.assertEqual(core.remember("Kullanıcı kahveyi şekersiz içer!!"), "Bu zaten kayıtlı.")
        self.assertEqual(core.remember("Kullanıcı kahveyi sekersiz icer."), "Bu zaten kayıtlı.")
        self.assertEqual(core.remember("Kullanıcı çayı şekerli içer."), "Kaydedildi.")
        self.assertEqual(len(core.facts()), 2)

    def test_import_facts_readonly(self):
        pc = Path(self.tmp.name) / "pc_memory.db"
        d = sqlite3.connect(pc)
        d.execute("CREATE TABLE facts (id INTEGER PRIMARY KEY, ts TEXT, text TEXT, source TEXT)")
        d.executemany("INSERT INTO facts (ts, text, source) VALUES (?, ?, ?)",
                      [("2026-10-01T10:00:00", "Kullanıcının adı Ali.", "benim adım ali"),
                       ("2026-10-02T10:00:00", "Kullanıcı öğretmen.", None),
                       ("2026-10-03T10:00:00", "Kullanıcının adı Ali", None)])
        d.commit()
        d.close()
        before = pc.read_bytes()
        core.add_fact("Kullanıcı öğretmen.")
        self.assertEqual(core.import_facts(pc), 1)
        self.assertEqual(core.import_facts(pc), 0)
        self.assertEqual(pc.read_bytes(), before)  # PC veritabanı değişmedi
        self.assertEqual(sorted(core.facts()), ["Kullanıcı öğretmen.", "Kullanıcının adı Ali."])

    def test_log(self):
        core.log("user", "merhaba")
        self.assertEqual(core.db().execute("SELECT role, text FROM log").fetchall(), [("user", "merhaba")])


# --- Web -----------------------------------------------------------------------------------------------------
DDG = """<div class="result"><h2><a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.python.org%2Fdownloads%2F&amp;rut=abc">Python <b>3.14</b> indir</a></h2>
<a class="result__snippet" href="x">Python 3.14 &amp; yenilikleri burada.</a></div>
<div class="result"><a rel="nofollow" class="result__a" href="https://example.com/b">İkinci sonuç</a>
<a class="result__snippet" href="y">Özet <i>iki</i></a></div>"""


class WebTest(unittest.TestCase):
    def test_parse_ddg(self):
        out = core.parse_ddg(DDG)
        self.assertIn("- Python 3.14 indir\n  https://www.python.org/downloads/\n  Python 3.14 & yenilikleri burada.",
                      out)
        self.assertIn("- İkinci sonuç\n  https://example.com/b\n  Özet iki", out)
        self.assertEqual(core.parse_ddg("<html></html>"), "Sonuç bulunamadı.")

    def test_web_search_uses_parser(self):
        with mock.patch.object(core, "http_get", return_value=DDG) as g:
            self.assertIn("python.org", core.web_search("python"))
        self.assertIn("duckduckgo", g.call_args[0][0])
        with mock.patch.object(core, "http_get", side_effect=OSError("ağ yok")):
            self.assertIn("Arama başarısız", core.web_search("x"))

    def test_read_url(self):
        page = "<html><head><style>a{}</style><script>x()</script></head><nav>menü</nav><body><p>Merhaba &amp; " \
               "dünya</p></body></html>"
        with mock.patch.object(core, "http_get", return_value=page):
            self.assertEqual(core.read_url("https://e.com"), "Merhaba & dünya")
        with mock.patch.object(core, "http_get", return_value="<p>" + "a" * 9000 + "</p>"):
            self.assertEqual(len(core.read_url("https://e.com")), 2500)
        with mock.patch.object(core, "http_get", return_value="Checking your browser before accessing"):
            self.assertIn("bot doğrulaması", core.read_url("https://e.com"))


# --- Spotify / Google sarmalayıcıları (sahte modüllerle) -----------------------------------------------------
class WrapperTest(unittest.TestCase):
    def fake_spotify(self, devices):
        calls = []
        sp = types.ModuleType("spotify")
        sp.TOKEN_FILE = Path(__file__)  # var olan bir dosya

        def _api(method, path, body=None, **params):
            calls.append((method, path))
            if path == "/me/player/devices":
                return {"devices": devices}
            if not devices:
                raise RuntimeError('Spotify 404: {"error": {"reason": "NO_ACTIVE_DEVICE"}}')
            return {}

        def spotify_play(query, kind="playlist", shuffle=""):
            try:
                return f"Çalıyor: {query} @ {sp._device_id()}"
            except Exception as e:
                return f"Hata: {e}"
        sp._api, sp.spotify_play, sp._device_id = _api, spotify_play, lambda: "PC_ACAR"
        return sp, calls

    def test_play_uses_phone_device(self):
        sp, _ = self.fake_spotify([{"id": "tel", "is_active": False, "type": "Smartphone"}])
        with mock.patch.dict(sys.modules, {"spotify": sp}):
            self.assertEqual(core.spotify_play("Duman"), "Çalıyor: Duman @ tel")

    def test_no_device_message(self):
        sp, _ = self.fake_spotify([])
        with mock.patch.dict(sys.modules, {"spotify": sp}):
            self.assertIn("Spotify uygulamasını açmasını", core.spotify_play("Duman"))
            self.assertEqual(core.spotify_control("next"), core.NO_DEVICE)

    def test_control(self):
        sp, calls = self.fake_spotify([{"id": "tel", "is_active": True, "type": "Smartphone"}])
        with mock.patch.dict(sys.modules, {"spotify": sp}):
            self.assertEqual(core.spotify_control("pause"), "Duraklatıldı.")
            self.assertIn("olmalı", core.spotify_control("uç"))
        self.assertIn(("PUT", "/me/player/pause"), calls)

    def test_missing_token(self):
        g = types.ModuleType("gmail")
        g.TOKEN_FILE = Path(tempfile.gettempdir()) / "yok_google_token.json"
        g.read_mail = lambda *a: self.fail("token yokken çağrılmamalı")
        with mock.patch.dict(sys.modules, {"gmail": g}):
            self.assertIn("bulunamadı", core.read_mail())
            with self.assertRaises(RuntimeError):
                g.login()  # tarayıcıyla giriş telefonda kapalı

    def test_gmail_passthrough(self):
        g = types.ModuleType("gmail")
        g.TOKEN_FILE = Path(__file__)
        g.google_events = lambda days: f"{days} günlük etkinlikler"
        g.google_add_event = lambda s, t, d: f"eklendi {s} {t} {d}"
        with mock.patch.dict(sys.modules, {"gmail": g}):
            self.assertEqual(core.google_events(""), "7 günlük etkinlikler")
            self.assertEqual(core.google_add_event("15:00", "Diş"), "eklendi 15:00 Diş 60")


# --- Cevap temizliği -----------------------------------------------------------------------------------------
class CleanTest(unittest.TestCase):
    def test_filler(self):
        self.assertEqual(core.clean_reply("Efendim, saat 3. Başka bir isteğiniz var mı?"), "Efendim, saat 3.")
        self.assertEqual(core.clean_reply("Tamam. Başka bir isteğin var mı?"), "Tamam.")
        self.assertEqual(core.clean_reply("Alarm kuruldu. Başka bir şey var mı?"), "Alarm kuruldu.")
        self.assertEqual(core.clean_reply("Bitti 😊. İsterseniz listeyi de okurum."), "Bitti .")
        self.assertEqual(core.clean_reply("Ne yapmak istersiniz?"), "Ne yapmak istersiniz?")  # hepsi kalıpsa kalır
        self.assertEqual(core.clean_reply("Efendim. Size nasıl yardımcı olabilirim?"),
                         "Efendim. Size nasıl yardımcı olabilirim?")  # geriye sadece hitap kalmaz

    def test_efendim(self):
        self.assertEqual(core.with_efendim("Saat üç."), "Efendim. Saat üç.")
        self.assertEqual(core.with_efendim("Tamam efendim, kuruldu."), "Tamam efendim, kuruldu.")

    def test_text_tool_calls(self):
        m = core.extract_text_tool_calls({"content": 'Kaydediyorum. remember(fact="Kedisi var.")'}, ["remember"])
        self.assertEqual(m["content"], "Kaydediyorum.")
        self.assertEqual(json.loads(m["tool_calls"][0]["function"]["arguments"]), {"fact": "Kedisi var."})
        m = core.extract_text_tool_calls(
            {"content": '<tool_call>\n{"name": "battery", "arguments": {}}\n</tool_call>'}, ["battery"])
        self.assertEqual(m["tool_calls"][0]["function"]["name"], "battery")
        self.assertEqual(m["content"], "")
        m = core.extract_text_tool_calls({"content": 'print(x="a")'}, ["remember"])
        self.assertNotIn("tool_calls", m)


# --- Döngü (sahte beyin) -------------------------------------------------------------------------------------
def call(name, **args):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"id": f"c_{name}", "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)}}]}


class FakeBrain:
    """Sıradaki cevabı verir; metni on_text ile parça parça akıtır. Gelen istekleri saklar."""

    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []

    def __call__(self, messages, tools=None, on_text=None):
        self.requests.append({"messages": [dict(m) for m in messages], "tools": tools})
        r = self.replies.pop(0)
        if callable(r):
            r = r()
        if isinstance(r, str):
            r = {"role": "assistant", "content": r}
        for i in range(0, len(r.get("content") or ""), 7):
            on_text(r["content"][i:i + 7])
        return r


class LoopTest(DBCase):
    def setUp(self):
        super().setUp()
        self.events, self.ran = [], []
        core.tool("battery", {"phone"}, "Pil durumu")(lambda: self.ran.append("battery") or "Pil %80, şarjda değil.")
        core.tool("boom", {"phone"}, "Patlar")(lambda: 1 / 0)

    def tearDown(self):
        core.TOOLS.pop("battery", None)
        core.TOOLS.pop("boom", None)
        super().tearDown()

    def run_turn(self, brain, text, messages=None):
        messages = [] if messages is None else messages
        with mock.patch.object(core, "chat", brain), contextlib.redirect_stdout(io.StringIO()):
            return core.respond(text, messages, self.events.append), messages

    def types(self):
        return [e["type"] for e in self.events]

    def test_tool_then_answer(self):
        brain = FakeBrain(call("battery"), "Pil yüzde seksen.")
        reply, messages = self.run_turn(brain, "pil durumu")
        self.assertEqual(reply, "Efendim. Pil yüzde seksen.")
        self.assertEqual(self.ran, ["battery"])
        tool_msg = brain.requests[1]["messages"][-1]
        self.assertEqual(tool_msg, {"role": "tool", "tool_call_id": "c_battery", "content": "Pil %80, şarjda değil."})
        self.assertEqual([t["function"]["name"] for t in brain.requests[0]["tools"]], ["battery", "boom", "remember"])
        sysmsg = brain.requests[0]["messages"][0]
        self.assertEqual(sysmsg["role"], "system")
        self.assertIn("PHONE:", sysmsg["content"])
        self.assertIn("[Şu an: ", brain.requests[0]["messages"][-1]["content"])
        # geçmiş sadece kullanıcı + son cevap
        self.assertEqual([m["role"] for m in messages], ["user", "assistant"])
        self.assertEqual(messages[1]["content"], reply)

    def test_events_contract(self):
        self.run_turn(FakeBrain(call("battery"), "Pil yüzde seksen. Başka bir isteğiniz var mı?"), "pil durumu")
        t = self.types()
        self.assertEqual(t[:4], ["user", "state", "tool", "tool_done"])
        self.assertEqual(self.events[0], {"type": "user", "text": "pil durumu", "who": None, "source": "text"})
        self.assertEqual(self.events[1], {"type": "state", "state": "thinking"})
        self.assertEqual(self.events[2], {"type": "tool", "name": "battery", "detail": ""})
        self.assertEqual(t[4], "assistant_start")
        self.assertEqual(t[-2:], ["assistant_end", "state"])
        self.assertEqual(self.events[-1], {"type": "state", "state": "idle"})
        self.assertTrue(all(x == "assistant_delta" for x in t[5:-2]))
        deltas = "".join(e["text"] for e in self.events if e["type"] == "assistant_delta")
        self.assertEqual(deltas, "Efendim. Pil yüzde seksen.")  # kalıp soru akışta da atıldı
        self.assertEqual(self.events[-2]["text"], "Efendim. Pil yüzde seksen.")

    def test_tool_error(self):
        brain = FakeBrain(call("boom"), "Olmadı Efendim.")
        reply, _ = self.run_turn(brain, "pil durumu")
        self.assertTrue(brain.requests[1]["messages"][-1]["content"].startswith("Araç hatası:"))
        self.assertEqual(reply, "Olmadı Efendim.")

    def test_unknown_tool_not_run(self):
        brain = FakeBrain(call("google_add_event", start="1", title="x"), "Tamam Efendim.")
        self.run_turn(brain, "pil durumu")  # takvim bölümü seçili değil: araç verilmedi
        self.assertIn("Bilinmeyen araç", brain.requests[1]["messages"][-1]["content"])

    def test_max_steps(self):
        brain = FakeBrain(*[call("battery") for _ in range(core.MAX_STEPS)], "Efendim, döngüde kaldım.")
        reply, messages = self.run_turn(brain, "pil durumu")
        self.assertEqual(len(brain.requests), core.MAX_STEPS + 1)
        self.assertIsNone(brain.requests[-1]["tools"])  # son istekte araç yok
        self.assertIn("Adım sınırı", brain.requests[-1]["messages"][-1]["content"])
        self.assertEqual(reply, "Efendim, döngüde kaldım.")
        self.assertEqual(len(self.ran), core.MAX_STEPS)

    def test_plain_text_tool_call(self):
        brain = FakeBrain({"role": "assistant", "content": 'remember(fact="Kullanıcının kedisi var.")'},
                          "Not aldım Efendim.")
        reply, _ = self.run_turn(brain, "benim bir kedim var")
        self.assertEqual(core.facts(), ["Kullanıcının kedisi var."])
        self.assertEqual(reply, "Not aldım Efendim.")
        deltas = "".join(e["text"] for e in self.events if e["type"] == "assistant_delta")
        self.assertNotIn("remember(", deltas)

    def test_remember_always_available(self):
        brain = FakeBrain(call("remember", fact="Kullanıcı Ankara'da yaşıyor."), "Anladım Efendim.")
        self.run_turn(brain, "ben Ankara'da yaşıyorum")
        self.assertEqual([t["function"]["name"] for t in brain.requests[0]["tools"]], ["remember"])
        self.assertEqual(core.facts(), ["Kullanıcı Ankara'da yaşıyor."])

    def test_emoji_and_efendim_prefix(self):
        reply, _ = self.run_turn(FakeBrain("Merhaba 😊 nasıl yardımcı olabilirim?"), "selam")
        self.assertTrue(reply.startswith("Efendim. Merhaba"))
        self.assertNotIn("😊", reply)

    def test_empty_retry(self):
        brain = FakeBrain("", "Buradayım Efendim.")
        reply, messages = self.run_turn(brain, "selam")
        self.assertEqual(reply, "Buradayım Efendim.")
        self.assertEqual(brain.requests[1]["messages"][-1]["content"], core.RETRY)
        self.assertEqual([m["role"] for m in messages], ["user", "assistant"])  # iç mesaj geçmişte kalmaz

    def test_cancel_before_next_tool(self):
        def stop_then_call():
            core.CANCEL.set()  # Durdur'a model cevap verirken basıldı
            return call("battery")
        reply, messages = self.run_turn(FakeBrain(stop_then_call), "pil kaç")
        self.assertEqual(self.ran, [])
        self.assertIn("durduruldu", reply)
        self.assertEqual(messages, [])  # yarım tur silindi
        self.assertEqual(self.types()[-2:], ["assistant_end", "state"])

    def test_cancel_during_stream(self):
        def answer():
            core.CANCEL.set()
            return "Uzun bir cevap. Devamı da var."
        reply, messages = self.run_turn(FakeBrain(answer), "selam")
        self.assertEqual(reply, "(durduruldu)")
        self.assertEqual(messages, [])

    def test_brain_down(self):
        def down(*a, **k):
            raise core.BrainError("beyne ulaşamadım (bağlantı reddedildi)")
        reply, messages = self.run_turn(down, "selam")
        self.assertIn("beyne ulaşamadım", reply)
        self.assertIn("brain.sh", reply)
        self.assertEqual(messages, [])
        self.assertEqual(self.types()[-3:], ["assistant_start", "assistant_end", "state"])

    def test_real_chat_server_down(self):
        with mock.patch.object(core, "BRAIN", "http://127.0.0.1:9"):  # kapalı port: gerçek istemci hata metni verir
            with self.assertRaises(core.BrainError):
                core.chat([{"role": "user", "content": "x"}])

    def test_follow_up_and_history(self):
        messages = []
        self.run_turn(FakeBrain("Pil yüzde seksen Efendim."), "pil kaç", messages)
        brain = FakeBrain("Tamam Efendim.")
        self.run_turn(brain, "evet", messages)
        self.assertIn("PHONE:", brain.requests[0]["messages"][0]["content"])  # takip mesajı telefon bölümünde
        for i in range(10):
            self.run_turn(FakeBrain("Tamam Efendim."), f"merhaba numara {i} nasılsın bugün", messages)
        users = [m for m in messages if m["role"] == "user"]
        self.assertLessEqual(len(users), core.HISTORY_MAX)
        self.assertNotIn("tool", [m["role"] for m in messages])

    def test_system_constant_across_turns(self):
        messages = []
        b1, b2 = FakeBrain("Bir Efendim."), FakeBrain("İki Efendim.")
        self.run_turn(b1, "nasılsın", messages)
        self.run_turn(b2, "bugün hava güzel değil mi sence de dostum", messages)
        self.assertEqual(b1.requests[0]["messages"][0], b2.requests[0]["messages"][0])
        # ikinci istek ilkinin geçmişini aynen tekrar eder (önbellek öneki)
        self.assertEqual(b2.requests[0]["messages"][1], b1.requests[0]["messages"][1])

    def test_streaming_sse_parser(self):
        lines = [b'data: {"choices":[{"delta":{"content":"Mer"}}]}\n',
                 b'data: {"choices":[{"delta":{"content":"haba."}}]}\n',
                 b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"a","function":{"name":"batt",'
                 b'"arguments":"{\\"x\\":"}}]}}]}\n',
                 b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"name":"ery",'
                 b'"arguments":"1}"}}]}}]}\n',
                 b"data: [DONE]\n"]

        class Resp(list):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        got = []
        with mock.patch.object(core.urllib.request, "urlopen", return_value=Resp(lines)) as u:
            msg = core.chat([{"role": "user", "content": "x", "_internal": True}], [{"t": 1}], got.append)
        body = json.loads(u.call_args[0][0].data)
        self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
        self.assertTrue(body["stream"] and body["cache_prompt"])
        self.assertNotIn("_internal", body["messages"][0])
        self.assertEqual(got, ["Mer", "haba."])
        self.assertEqual(msg["content"], "Merhaba.")
        self.assertEqual(msg["tool_calls"][0]["function"], {"name": "battery", "arguments": '{"x":1}'})


class AddressTest(unittest.TestCase):
    """Küçük model her cümleye "Efendim" ekliyordu: cevapta sadece ilki kalır."""
    def test_only_first_address_kept(self):
        cases = {"Efendim, pil %43. Efendim, şarjda.": "Efendim, pil %43. Şarjda.",
                 "Efendim. Tamam Efendim, açtım.": "Efendim. Tamam, açtım.",
                 "Tamam. Efendim, alarm kuruldu. Efendim?": "Tamam. Efendim, alarm kuruldu.",
                 "Efendim, iyiyim. Efendim, siz nasılsınız?": "Efendim, iyiyim. Siz nasılsınız?",
                 "Pil %43.": "Pil %43."}
        for text, want in cases.items():
            self.assertEqual(core.clean_reply(text), want, text)

    def test_stream_drops_repeats_across_tool_steps(self):
        events = []
        st = core.Stream(events.append, [])
        with contextlib.redirect_stdout(io.StringIO()):
            st.feed("Efendim, bakıyorum. ")
            st.step_done()
            st.feed("Efendim, pil %43. ")
            st.step_done()
        self.assertEqual(st.text.strip(), "Efendim, bakıyorum. Pil %43.")
        self.assertEqual(st.text.lower().count("efendim"), 1)

    def test_prompt_limits_address(self):
        self.assertIn("at most once per reply", core.BASE)

    def test_prime_sends_only_stable_prefix(self):
        sent = []

        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b"{}"

        def fake(req, timeout=0):
            sent.append(json.loads(req.data))
            return Resp()
        with mock.patch.object(core.urllib.request, "urlopen", fake):
            self.assertTrue(core.prime())
        self.assertEqual(sent[0]["messages"], [{"role": "system", "content": core.stable_prefix()}])
        self.assertEqual(sent[0]["max_tokens"], 1)
        with mock.patch.object(core.urllib.request, "urlopen", side_effect=OSError("kapalı")):
            self.assertFalse(core.prime())


if __name__ == "__main__":
    unittest.main()
