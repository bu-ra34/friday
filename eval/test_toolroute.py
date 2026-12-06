"""PC araç yönlendirme (toolroute.py) testleri: Türkçe istekler doğru bölümü açıyor mu, takip mesajları, bütçe."""
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
f = t = ALL = None


def setUpModule():
    """friday'i geç içe aktarır: paketteki diğer test dosyaları (test_units) FRIDAY_DB/BACKEND'i içe aktarma sırasında
    kurar; burada önce içe aktarmak onların geçici DB'sini bozardı."""
    global f, t, ALL
    if "friday" not in sys.modules:
        os.environ["FRIDAY_DB"] = os.path.join(tempfile.mkdtemp(prefix="friday_route_test_"), "test.db")
        os.environ["FRIDAY_BACKEND"] = "ollama"
    import friday as f
    import toolroute as t
    ALL = f.ALL_TOOL_SPECS  # testte beyin 8k (Ollama): TOOL_SPECS süzülü, yönlendirme tam listede sınanır


# istek -> içinde bulunması gereken araç(lar)
CASES = {
    "Tarkan çal": ["spotify_play"],
    "spotify'da listelerimi göster": ["spotify_playlists"],
    "sesi biraz kıs": ["set_volume", "media"],
    "şu an ne çalıyor": ["spotify_now"],
    "bu şarkıyı geç, sonraki şarkı": ["media"],
    "çalan şarkıyı FRIDAY listeme ekle": ["spotify_add_to_playlist"],
    "okunmamış maillerime bak": ["read_mail", "open_mail"],
    "gmail'de faturayla ilgili e-posta var mı": ["read_mail"],
    "yarın takvimimde ne var": ["google_events"],
    "cuma 3'te toplantı ekle takvime": ["google_add_event"],
    "beni sabah 7'de uyandır": ["set_phone_alarm"],
    "20 dakika sonra bilgisayarda hatırlat": ["set_reminder"],
    "beni görüyor musun": ["look_at_camera"],
    "kameradan fotoğraf çek": ["take_photo"],
    "nasıl görünüyorum": ["look_at_camera"],
    "ekranımda ne var": ["look_at_screen"],
    "not defterini aç ve merhaba yaz": ["type_text", "list_windows"],
    "görev çubuğundaki chrome simgesine fareyle tıkla": ["click_on_screen"],
    "masaüstümdeki dosyaları listele": ["find_files"],
    "indirilenler klasöründe pdf bul": ["find_files", "find_docs"],
    "şu dosyayı çöpe at": ["move_to_trash"],
    "rapor.docx'i oku ve özetle": ["read_doc"],
    "panodakini çevir": ["get_clipboard"],
    "hedeflerimde ilerleme ne durumda": ["goal_status"],
    "bu annem, onu 1. profile kaydet": ["introduce_person"],
    "bunu arka planda derinlemesine araştır, bitince haber ver": ["background_research"],
    "her sabah rutini kaydet": ["save_routine"],
    # çekirdek: bölüm gerekmeden her turda
    "dolar kaç TL": ["web_search", "read_url"],
    "2+2 kaç, python ile hesapla": ["run_python"],
    "adım Ali, bunu unutma": ["remember"],
    "geçen hafta ne konuşmuştuk": ["recall"],
    "Ahmet kimdi, projesi neydi": ["who_what"],
}


def names(specs):
    return [s["function"]["name"] for s in specs]


def user(text):
    return {"role": "user", "content": f"{text}\n\n[Şu an: 08.11.2026 10:00, Pazar]"}


class TestRouting(unittest.TestCase):
    def test_cases(self):
        for text, want in CASES.items():
            got = names(f.route_specs(text, [], ALL))
            for w in want:
                self.assertIn(w, got, text)
            self.assertLessEqual(len(got), t.MAX_TOOLS, text)

    def test_irrelevant_sections_left_out(self):
        got = names(f.route_specs("Tarkan çal", [], ALL))
        for n in ("read_mail", "google_events", "click_on_screen", "introduce_person", "goal_add"):
            self.assertNotIn(n, got)
        from unittest import mock
        with mock.patch.object(f, "CODE_MODE", False):  # kullanıcının kod modu tercihi testi etkilemesin
            got = names(f.route_specs("merhaba nasılsın", [], ALL))
        self.assertFalse(set(got) - t.CORE - {n for n in names(ALL) if not t.sections_of_tool(n)})

    def test_turkish_folding(self):
        self.assertEqual(t.route("SARKI CAL"), t.route("şarkı çal"))
        self.assertIn("mail", t.route("MAİLLERİME BAK"))

    def test_follow_up_keeps_previous_sections(self):
        hist = [{"role": "system", "content": "s"}, user("spotify listelerimi göster"),
                {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "spotify_playlists",
                                                                                  "arguments": {}}}]},
                {"role": "tool", "content": "1. FRIDAY"}, {"role": "assistant", "content": "Listeleriniz: FRIDAY"}]
        for text in ("evet ilkini aç", "bir daha", "onu çal"):
            for mode in ("turn", "sticky"):
                got = names(t.select(text, hist, ALL, mode=mode)[0])
                self.assertIn("spotify_play", got, (text, mode))

    def test_called_tool_section_kept(self):
        hist = [{"role": "system", "content": "s"}, user("şunu hallet"),
                {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "read_window",
                                                                                  "arguments": {}}}]},
                {"role": "tool", "content": "[1] Kaydet"}]
        self.assertIn("click", names(t.select("tamam", hist, ALL, mode="turn")[0]))

    def test_new_topic_drops_old_in_turn_mode(self):
        hist = [{"role": "system", "content": "s"}, user("Tarkan çal"), {"role": "assistant", "content": "Çalıyor."}]
        got = names(t.select("okunmamış maillerimi özetler misin lütfen", hist, ALL, mode="turn")[0])
        self.assertIn("read_mail", got)
        self.assertNotIn("spotify_play", got)

    def test_deterministic_order(self):
        a = names(f.route_specs("Tarkan çal ve maillerime bak", [], ALL))
        b = names(f.route_specs("maillerime bak ve Tarkan çal", [], ALL))
        self.assertEqual(a, b)
        order = names(ALL)
        self.assertEqual(a, sorted(a, key=order.index))

    def test_cap(self):
        text = "şarkı çal, mail oku, takvim, alarm kur, kamera, pencereye tıkla, dosya bul, pano, rutin, hedef"
        specs, kept = t.select(text, [], ALL, max_tools=25)
        self.assertLessEqual(len(specs), 25)
        self.assertEqual(kept[0], "music")  # ilk bölüm hep kalır

    def test_off_sends_everything(self):
        self.assertEqual(t.select("merhaba", [], ALL, mode="0")[0], list(ALL))

    def test_effort_suffix_stripped_and_multimodal_list_safe(self):
        hist = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "selam\n\n[Efor: xhigh — derin analiz]"},
            {"role": "user", "content": [{"type": "text", "text": "Tarkan çal"}]},
        ]
        got = t.history_sections(hist, sticky=True)
        self.assertIn("music", got)
        self.assertNotIn("tasks", got)
        self.assertNotIn("mind", got)
        self.assertTrue(t.is_follow_up([{"type": "text", "text": "evet"}]))

    def test_every_sectioned_tool_reachable(self):
        sectioned = {n for v in t.SECTIONS.values() for n in v}
        for n in names(ALL):
            self.assertTrue(n in t.CORE or n in sectioned or not t.sections_of_tool(n), n)

    def test_guides_attached_once(self):
        music = [s for s in ALL if s["function"]["name"] in t.SECTIONS["music"]]
        self.assertEqual(sum("MUSIC (Spotify" in s["function"]["description"] for s in music), 1)
        t.attach_guides(ALL)
        self.assertEqual(sum("MUSIC (Spotify" in s["function"]["description"] for s in music), 1)
        self.assertNotIn("MUSIC (Spotify", f.SYSTEM)

    def test_generic_module_registration(self):
        mod = types.SimpleNamespace(SECTION="testsec", HINTS=r"zıpzıp\w*", GUIDE="TESTGUIDE",
                                    TOOLS={"zip_tool": lambda: "ok"},
                                    TOOL_SPECS=[{"type": "function", "function": {"name": "zip_tool",
                                                                                  "description": "d"}}])
        saved = ({k: list(v) for k, v in t.SECTIONS.items()}, {k: list(v) for k, v in t.WORDS.items()},
                 dict(t.GUIDES))
        try:
            t.register_module(mod)
            specs = list(ALL) + mod.TOOL_SPECS
            self.assertIn("zip_tool", names(t.select("zıpzıpla", [], specs, mode="turn")[0]))
            self.assertNotIn("zip_tool", names(t.select("merhaba", [], specs, mode="turn")[0]))
            # SECTION'sız modülün araçları hep gider
            bare = [{"type": "function", "function": {"name": "bare_tool", "description": "d"}}]
            self.assertIn("bare_tool", names(t.select("merhaba", [], list(ALL) + bare, mode="turn")[0]))
        finally:
            t.SECTIONS.clear(), t.SECTIONS.update(saved[0])
            t.WORDS.clear(), t.WORDS.update(saved[1])
            t.GUIDES.clear(), t.GUIDES.update(saved[2])
            t._compile()


class TestBudget(unittest.TestCase):
    @staticmethod
    def size(system, specs):
        return len(system) / 3 + len(json.dumps(specs, ensure_ascii=False)) / 2.5

    def test_routed_prompt_small(self):
        system = f.build_system()
        self.assertLess(len(system) / 3, 2600)  # sistem mesajı eskiden ~3.1k token idi
        from unittest import mock
        with mock.patch.object(f, "CODE_MODE", False):
            core = self.size(system, f.route_specs("merhaba", [], ALL))
        self.assertLess(core, 4500)
        full = self.size(system, ALL)
        for text in CASES:
            self.assertLess(self.size(system, f.route_specs(text, [], ALL)), full * 0.6, text)

    def test_fit_context_with_routed_tools(self):
        specs = f.route_specs("klasörü incele", [], ALL)
        msgs = [{"role": "system", "content": f.build_system()}, {"role": "user", "content": "klasörü incele"}]
        for i in range(8):
            msgs += [{"role": "assistant", "content": "",
                      "tool_calls": [{"function": {"name": "read_file", "arguments": {"path": f"{i}.py"}}}]},
                     {"role": "tool", "tool_name": "read_file", "content": "x" * 12000}]
        f.fit_context(msgs, specs)
        size = sum(f.est(m) for m in msgs) + len(json.dumps(specs, ensure_ascii=False)) / 2.5
        self.assertLessEqual(size, f.CTX - f.GEN_RESERVE)
        self.assertTrue(any(m.get("content") == "klasörü incele" for m in msgs))


class TestCtxConfig(unittest.TestCase):
    def test_args_follow_config(self):
        a = f.LLAMA_ARGS
        self.assertEqual(a[a.index("-c") + 1], str(f.LLAMA_CTX))
        self.assertEqual(a[a.index("-ctk") + 1], f.LLAMA_KV)
        self.assertEqual(a[a.index("-ctv") + 1], f.LLAMA_KV)
        self.assertEqual(a[a.index("-fa") + 1], "on")  # nicemli V önbelleği flash-attn ister
        if f.BACKEND == "llamacpp":
            self.assertEqual(f.CTX, f.LLAMA_CTX)


if __name__ == "__main__":
    unittest.main()
