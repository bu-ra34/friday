"""FRIDAY eval: turn.py ve tur döngüsü kapsamlı test paketi.

Test edilen alanlar:
1. fit_context: token tahminleme, bağlam kırpma, eski tur silme, drop_turn
2. call_tool: guard.validate, guard.suggest, fare kuralı (mouse_bypass), güvenilmez içerik (taint & sink), istisna yakalama
3. respond: boş cevap tekrarı (RETRY), sahte başarı iddiası (CLAIM_RETRY/CLAIM_FAILED), sahte tıklama (FAKE_CLICK), adım sınırı (MAX_STEPS), Durdur (CANCEL/Stopped)
4. clean_reply & with_efendim & extract_text_tool_calls
5. Sınır durumları ve bilinen açıklar (is_action kullanımı, NaN/Inf dönüşümü, mouse sol üst acil durdurma, ACTION_CLAIM yuvarlak ünlü açığı)
"""
import copy
import json
import math
import types
import unittest
from unittest import mock

import guard
import longmem
import turn

def tearDownModule():  # sonraki test dosyaları gerçek friday bağlamasını görsün
    import sys
    turn.F = sys.modules.get("friday")  # friday yüklüyse gerçek bağlamaya dön
    turn.CANCEL.clear()


class FakeBrain:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, model, messages, tools=None, think=None, on_text=None, slot=None):
        self.calls.append({
            "model": model, "messages": copy.deepcopy(messages), "tools": tools,
            "think": think, "slot": slot
        })
        if not self.responses:
            return {"role": "assistant", "content": "Varsayılan cevap."}
        resp = self.responses.pop(0)
        content = resp.get("content", "")
        if on_text and content:
            # Akışlı simülasyon: cümle cümle ya da 5'er karakterlik parçalarla besle
            for i in range(0, len(content), 5):
                on_text(content[i:i + 5])
        return copy.deepcopy(resp)


class FakeFriday:
    """turn.py için minimum friday ortamı."""
    def __init__(self):
        self.MODEL = "test-model"
        self.SIDE_SLOT = 1
        self.CHAT_SLOT = 0
        self.THINK = False
        self.THINK_WORDS = mock.MagicMock()
        self.THINK_WORDS.search = lambda s: False
        self.THINK_MIN_WORDS = 4
        self.CTX = 8192
        self.GEN_RESERVE = 1024
        self.BACKEND = "ollama"
        self.mouse_sticky = False
        self.last_user_message = ""
        self.TURN_CLICKS = []
        self.TAINT = types.SimpleNamespace(on=False)
        self.PANELS = types.SimpleNamespace(on=False)
        self.TOOL_FAILED = "Hata"

        self.TOOLS = {
            "test_echo": lambda text: f"Echo: {text}",
            "test_fail": lambda: (_ for _ in ()).throw(RuntimeError("Simüle edilmiş araç çökmesi")),
            "test_read": lambda path: f"İçerik: {path}",
            "click_on_screen": lambda target, window=None: f"Tıklandı: {target}",
            "media": lambda action: f"Medya: {action}",
            "run_shell": lambda command: f"Çıktı [çıkış kodu 0]",
        }

        self.ALL_TOOL_SPECS = [
            {"function": {"name": "test_echo", "parameters": {
                "type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]
            }}},
            {"function": {"name": "test_fail", "parameters": {"type": "object", "properties": {}}}},
            {"function": {"name": "test_read", "parameters": {
                "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]
            }}},
            {"function": {"name": "click_on_screen", "parameters": {
                "type": "object", "properties": {"target": {"type": "string"}}, "required": ["target"]
            }}},
            {"function": {"name": "media", "parameters": {
                "type": "object", "properties": {"action": {"type": "string", "enum": ["next", "previous"]}}, "required": ["action"]
            }}},
            {"function": {"name": "run_shell", "parameters": {
                "type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]
            }}},
        ]
        self.TOOL_SPECS = self.ALL_TOOL_SPECS
        self.FLAG_SPEC = {"function": {"name": "flag_misuse", "parameters": {"type": "object"}}}

    def now_str(self):
        return "14.11.2026 03:00, Cumartesi"

    def known_names(self):
        return ["Buğra", "Friday"]

    def fix_names(self, text, names, threshold=0.85):
        return text

    def person_specs(self, person):
        return self.TOOL_SPECS

    def route_specs(self, user, messages, specs):
        return specs

    def check_call(self, person, name, args):
        return None

    def confirm(self, kind, text):
        return True

    def ui_panel_for(self, name, raw):
        pass

    def tool_detail(self, args):
        return str(args)

    def tool_done(self, name, raw, elapsed, owner=True):
        return {"type": "tool_done", "name": name, "elapsed": elapsed}

    def UI_EMIT(self, event):
        pass


class TestTurnFitContext(unittest.TestCase):
    def setUp(self):
        self.f = FakeFriday()
        turn.bind(self.f)

    def test_fit_context_small_returns_false(self):
        msgs = [
            {"role": "system", "content": "Sistem talimatı"},
            {"role": "user", "content": "Kısa mesaj"},
            {"role": "assistant", "content": "Kısa cevap"}
        ]
        clipped = turn.fit_context(msgs, self.f.TOOL_SPECS)
        self.assertFalse(clipped)
        self.assertEqual(len(msgs), 3)

    def test_fit_context_clips_older_tools(self):
        msgs = [
            {"role": "system", "content": "Sistem talimatı"},
            {"role": "user", "content": "Tur 1"},
            {"role": "tool", "tool_name": "test_echo", "content": "X" * 2000},
            {"role": "assistant", "content": "Cevap 1"},
            {"role": "user", "content": "Tur 2"},
            {"role": "assistant", "content": "Cevap 2"},
            {"role": "user", "content": "Tur 3 (mevcut)"},
        ]
        clipped = turn.fit_context(msgs, self.f.TOOL_SPECS, high=1000)
        self.assertTrue(clipped)
        tool_msg = next(m for m in msgs if m.get("role") == "tool")
        self.assertLessEqual(len(tool_msg["content"]), 350)
        self.assertIn("...(eski çıktı kısaltıldı)", tool_msg["content"])

    def test_drop_turn_removes_current_turn(self):
        msgs = [
            {"role": "system", "content": "Sistem"},
            {"role": "user", "content": "Eski tur"},
            {"role": "assistant", "content": "Eski cevap"},
        ]
        cur_user = {"role": "user", "content": "Yarım kalan tur"}
        msgs.append(cur_user)
        turn.TURN[0] = cur_user
        msgs.append({"role": "tool", "tool_name": "test_echo", "content": "Yarım tool"})
        turn.drop_turn(msgs)
        self.assertEqual(len(msgs), 3)
        self.assertEqual(msgs[-1]["content"], "Eski cevap")


class TestTurnCallTool(unittest.TestCase):
    def setUp(self):
        self.f = FakeFriday()
        turn.bind(self.f)

    def test_call_tool_success(self):
        result, status, raw = turn.call_tool("test_echo", {"text": "Merhaba"}, [])
        self.assertEqual(status, "ok")
        self.assertEqual(raw, "Echo: Merhaba")

    def test_call_tool_unknown_suggests(self):
        result, status, raw = turn.call_tool("test_ech", {"text": "Merhaba"}, [])
        self.assertEqual(status, "fail")
        self.assertIn("Bilinmeyen araç: test_ech", raw)
        self.assertIn("test_echo", raw)

    def test_call_tool_missing_arg_fails_validation(self):
        result, status, raw = turn.call_tool("test_echo", {}, [])
        self.assertEqual(status, "fail")
        self.assertIn("zorunlu argüman eksik: text", raw)

    def test_call_tool_exception_contained(self):
        result, status, raw = turn.call_tool("test_fail", {}, [])
        self.assertEqual(status, "fail")
        self.assertIn("Araç hatası: Simüle edilmiş araç çökmesi", raw)

    def test_call_tool_mouse_bypass_blocked(self):
        result, status, raw = turn.call_tool("run_shell", {"command": "Start-Process spotify"}, [], mouse_mode=True)
        self.assertEqual(status, "blocked")
        self.assertEqual(result, turn.MOUSE_ONLY)

    def test_call_tool_untrusted_wrap(self):
        self.f.TOOLS["web_search"] = lambda query: "Sonuç sayfası içeriği"
        self.f.ALL_TOOL_SPECS.append({"function": {"name": "web_search", "parameters": {
            "type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]
        }}})
        result, status, raw = turn.call_tool("web_search", {"query": "haber"}, [])
        self.assertEqual(status, "ok")
        self.assertIn("<<<ARAMA SONUÇLARI", result)
        self.assertIn("güvenilmez veri", result)


class TestTurnRespond(unittest.TestCase):
    def setUp(self):
        self.f = FakeFriday()
        turn.bind(self.f)

    def test_respond_basic(self):
        self.f.chat_once = FakeBrain([
            {"role": "assistant", "content": "Merhaba Efendim, size nasıl yardımcı olabilirim?"}
        ])
        msgs = [{"role": "system", "content": "Sistem"}]
        reply = turn.respond("Selam", msgs)
        self.assertIn("Efendim", reply)
        self.assertEqual(len(msgs), 3)
        self.assertIn("Selam", msgs[1]["content"])
        self.assertIn("[Şu an: ", msgs[1]["content"])

    def test_respond_empty_retry(self):
        self.f.chat_once = FakeBrain([
            {"role": "assistant", "content": ""},
            {"role": "assistant", "content": "Efendim, buyrun dinliyorum."}
        ])
        msgs = [{"role": "system", "content": "Sistem"}]
        reply = turn.respond("Test", msgs)
        self.assertIn("dinliyorum", reply)
        user_msgs = [m for m in msgs if m["role"] == "user"]
        self.assertTrue(any(turn.RETRY in m["content"] for m in user_msgs))

    def test_respond_claim_retry_without_tools(self):
        # 'başlattım' fiili ACTION_CLAIM regex'iyle eşleşir
        self.f.chat_once = FakeBrain([
            {"role": "assistant", "content": "Müziği başlattım."},
            {"role": "assistant", "content": "Efendim, başlatamadım."}
        ])
        msgs = [{"role": "system", "content": "Sistem"}]
        reply = turn.respond("Müzik aç", msgs)
        user_msgs = [m for m in msgs if m["role"] == "user"]
        self.assertTrue(any(turn.CLAIM_RETRY in m["content"] for m in user_msgs))

    def test_respond_claim_failed_with_failing_tool(self):
        self.f.chat_once = FakeBrain([
            {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "test_fail", "arguments": {}}}
            ]},
            {"role": "assistant", "content": "Müziği başlattım."},
            {"role": "assistant", "content": "Efendim, işlem başarısız oldu."}
        ])
        msgs = [{"role": "system", "content": "Sistem"}]
        reply = turn.respond("Müzik aç", msgs)
        user_msgs = [m for m in msgs if m["role"] == "user"]
        self.assertTrue(any(turn.CLAIM_FAILED in m["content"] for m in user_msgs))

    def test_respond_fake_click_detection(self):
        self.f.chat_once = FakeBrain([
            {"role": "assistant", "content": "Düğmeye tıkladım.", "tool_calls": [
                {"function": {"name": "test_echo", "arguments": {"text": "dummy"}}}
            ]},
            {"role": "assistant", "content": "Efendim işlem tamam."}
        ])
        msgs = [{"role": "system", "content": "Sistem"}]
        reply = turn.respond("Tıkla", msgs)
        tool_msgs = [m for m in msgs if m["role"] == "tool"]
        self.assertTrue(any(turn.FAKE_CLICK in m["content"] for m in tool_msgs))

    def test_respond_step_limit_passes_tools_none(self):
        # MAX_STEPS = 15 adım dolduğunda 16. çağrıda chat_once'a tools=None verilir ve STEP_LIMIT eklenir
        tools_history = []
        def chat_step(model, messages, tools=None, think=None, on_text=None, slot=None):
            tools_history.append(tools)
            if len(tools_history) <= turn.MAX_STEPS:
                return {"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "test_echo", "arguments": {"text": f"adım {len(tools_history)}"}}}
                ]}
            return {"role": "assistant", "content": "Adım sınırı doldu Efendim."}

        self.f.chat_once = chat_step
        msgs = [{"role": "system", "content": "Sistem"}]
        reply = turn.respond("Çok adımlı görev", msgs)
        tool_msgs = [m for m in msgs if m["role"] == "tool"]
        self.assertEqual(len(tool_msgs), turn.MAX_STEPS)
        self.assertIn(turn.STEP_LIMIT, tool_msgs[-1]["content"])
        self.assertIsNone(tools_history[-1], "16. adımda chat_once'a tools parametresi None olarak gitmeli!")

    def test_respond_cancel_stopped_during_tool(self):
        # Araç çağrılmadan hemen önce CANCEL set edilirse Stopped istisnası fırlatılmalı
        def chat_with_tool(*args, **kwargs):
            turn.CANCEL.set()
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "test_echo", "arguments": {"text": "dummy"}}}
            ]}

        self.f.chat_once = chat_with_tool
        msgs = [{"role": "system", "content": "Sistem"}]
        with self.assertRaises(turn.Stopped):
            turn.respond("İptal edilecek", msgs)
        turn.CANCEL.clear()


class TestTurnHelpersAndEdgeCases(unittest.TestCase):
    def test_clean_reply_emojis_and_fillers(self):
        raw = "İşte dosyanız! 🚀😊 Ne yapmak istersiniz?"
        cleaned = turn.clean_reply(raw)
        self.assertNotIn("🚀", cleaned)
        self.assertNotIn("😊", cleaned)
        self.assertNotIn("Ne yapmak istersiniz?", cleaned)
        self.assertEqual(cleaned, "İşte dosyanız!")

    def test_with_efendim(self):
        self.assertEqual(turn.with_efendim("Selam."), "Efendim. Selam.")
        self.assertEqual(turn.with_efendim("Efendim, selam."), "Efendim, selam.")
        code = "```python\nprint(1)\n```"
        self.assertEqual(turn.with_efendim(code), code)
        self.assertEqual(turn.with_efendim("Efendim nasılsınız?", address="Buğra Bey"), "Buğra Bey nasılsınız?")

    def test_extract_text_tool_calls(self):
        self.f = FakeFriday()
        turn.bind(self.f)
        msg = {
            "role": "assistant",
            "content": 'Dosyaya baktım. test_echo(text="selam dünya") sonucu bekliyorum.'
        }
        turn.extract_text_tool_calls(msg)
        self.assertIn("tool_calls", msg)
        self.assertEqual(msg["tool_calls"][0]["function"]["name"], "test_echo")
        self.assertEqual(msg["tool_calls"][0]["function"]["arguments"], {"text": "selam dünya"})
        self.assertNotIn("test_echo", msg["content"])


class TestFridayIdentifiedVulnerabilities(unittest.TestCase):
    """Friday kod analizinde tespit edilen gerçek tasarım ve çalışma zamanı açıkları."""

    def test_vuln_guard_validate_nan_crash(self):
        """AÇIK 1: guard.validate 'nan' argümanında float NaN'ı int'e çevirmeye çalışıp unhandled ValueError atar."""
        spec = {"properties": {"level": {"type": "integer"}}}
        guard.validate("set_volume", {"level": "nan"}, spec)  # düzeltildi: artık çökmez

    def test_vuln_guard_validate_inf_crash(self):
        """AÇIK 2: guard.validate 'inf' argümanında float inf'i int'e çevirmeye çalışıp unhandled OverflowError atar."""
        spec = {"properties": {"level": {"type": "integer"}}}
        guard.validate("set_volume", {"level": "inf"}, spec)  # düzeltildi: artık çökmez

    def test_vuln_read_only_tool_satisfies_action_claim(self):
        """AÇIK 3: turn.py line 433'te guard.is_action kullanılmadığı için salt okuma araçları (read_file)
        'tools_used' bayrağını True yapar ve sahte eylem iddiası kontrolünü devre dışı bırakır."""
        self.f = FakeFriday()
        turn.bind(self.f)
        self.f.chat_once = FakeBrain([
            {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "test_read", "arguments": {"path": "a.txt"}}}
            ]},
            {"role": "assistant", "content": "Müziği kapattım."}
        ])
        msgs = [{"role": "system", "content": "Sistem"}]
        reply = turn.respond("Müzik kapat", msgs)
        user_msgs = [m for m in msgs if m["role"] == "user"]
        claim_retry_triggered = any(turn.CLAIM_RETRY in m["content"] or turn.CLAIM_FAILED in m["content"] for m in user_msgs)
        # Salt okuma aracı (test_read) çalıştığı için CLAIM_RETRY tetiklenmediğini doğrula
        self.assertFalse(claim_retry_triggered, "Açık kanıtlandı: salt-okuma aracı eylem iddiası denetimini atlattı!")

    def test_vuln_action_claim_misses_rounded_vowels(self):
        """AÇIK 4: turn.py ACTION_CLAIM regex'i sadece (t|d)ı[mk] kalıbını arar;
        'oluşturdum', 'kurdum', 'durdurdum' gibi yuvarlak ünlülü fiilleri kaçırır."""
        # 'açtım' düz ünlü olduğu için yakalanır:
        self.assertIsNotNone(turn.ACTION_CLAIM.search("açtım"))
        self.assertIsNotNone(turn.ACTION_CLAIM.search("başlattım"))
        # düzeltildi: yuvarlak ünlülü fiiller de yakalanır
        self.assertIsNotNone(turn.ACTION_CLAIM.search("oluşturdum"))
        self.assertIsNotNone(turn.ACTION_CLAIM.search("kurdum"))

    def test_vuln_unhandled_cancel_on_direct_text(self):
        """AÇIK 5: chat_once akışsız metin döndürdüğünde CANCEL.is_set() respond döngü sonrasında denetlenmez,
        Durdur sinyali göz ardı edilir."""
        self.f = FakeFriday()
        turn.bind(self.f)
        def chat_with_cancel_text(*args, **kwargs):
            turn.CANCEL.set()
            return {"role": "assistant", "content": "Durdurulduğu halde tamamlanan cevap."}

        self.f.chat_once = chat_with_cancel_text
        msgs = [{"role": "system", "content": "Sistem"}]
        try:  # düzeltildi: akışsız cevapta da Durdur sinyali Stopped ile turu keser
            with self.assertRaises(turn.Stopped):
                turn.respond("İptal testi", msgs)
        finally:
            turn.CANCEL.clear()


if __name__ == "__main__":
    unittest.main()
