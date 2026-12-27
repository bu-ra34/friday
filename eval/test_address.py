"""address.py: söz FRIDAY'e mi söylendi, ondan mı söz ediliyor (modelsiz, mikrofonsuz)."""
import contextlib
import io
import random
import re
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import platform_stubs  # noqa: E402

platform_stubs.install()

import address  # noqa: E402
import voice  # noqa: E402
from address_cases import DEV, HELDOUT, ROUND2, ROUND3  # noqa: E402
from cases import CASES  # noqa: E402

ALL = DEV + HELDOUT + ROUND2 + ROUND3


def wrong(cases):
    return [(s, want) for s, want in cases if (address.check(s)[0] is True) != want]


class TestAddress(unittest.TestCase):
    def test_example_sentences(self):
        # Bilinen tek kaçan: "Friday öyle değil" (iki anlama da gelir, susar)
        self.assertEqual(wrong(ALL), [("Friday öyle değil", True)])

    def test_stt_mistakes(self):
        """Whisper'ın noktalama, kesme işareti, Türkçe harf ve ad hataları kararı bozmamalı."""
        variants = {
            "noktalamasız": lambda s: re.sub(r"[,.?!]", "", s),
            "kesmesiz": lambda s: s.replace("'", ""),
            "ek ayrı": lambda s: s.replace("'", " "),
            "sade harf": address.fold,
            "Fraydey": lambda s: s.replace("Friday", "Fraydey"),
            "Frayday": lambda s: s.replace("Friday", "Frayday"),
            "Firaydey": lambda s: s.replace("Friday", "Firaydey"),
        }
        for name, change in variants.items():
            bad = wrong([(change(s), want) for s, want in ALL])
            with self.subTest(name):
                self.assertLessEqual(sum(want for _, want in bad), 8, bad)       # kaçan seslenme (180'den)
                self.assertLessEqual(sum(not want for _, want in bad), 2, bad)   # boş yere cevap (180'den)

    def test_real_commands_still_wake(self):
        """eval/cases.py'deki gerçek komutlar adıyla birlikte söylenince kaçmamalı."""
        turns = list(dict.fromkeys(t for c in CASES for t in c["turns"] if isinstance(t, str) and "What's" not in t))
        self.assertGreater(len(turns), 25)
        for t in turns:
            for said in (f"Friday, {t}", f"Friday {t}", t.rstrip(".?!") + " Friday"):
                with self.subTest(said):
                    self.assertIs(address.check(said)[0], True)

    def test_command_text(self):
        for said, command in (
                ("Friday, ışığı kapat.", "ışığı kapat"), ("Işığı kapat Friday", "Işığı kapat"),
                ("Hey Friday saat kaç?", "saat kaç"), ("Friday", ""), ("Hey Friday!", ""), ("Friday, Friday", ""),
                ("Friday. Işığı kapat.", "Işığı kapat"), ("Işığı kapat. Friday.", "Işığı kapat"),
                ("Friday ile uğraştın. Friday ışığı kapat.", "ışığı kapat"), ("Friday, 3.5 dolar kaç TL?", "3.5 dolar kaç TL"),
                ("Bana saati söyler misin Friday", "Bana saati söyler misin"), ("FRİDAY IŞIĞI KAPAT", "IŞIĞI KAPAT"),
                ("Friday, Friday'i yeniden başlat", "Friday'i yeniden başlat"), ("'Friday'", "")):
            with self.subTest(said):
                self.assertEqual(address.check(said), (True, command))

    def test_no_name_and_garbage(self):
        for text in ("", None, "   ", "bugün hava güzel", "...", "a" * 5000):
            self.assertEqual(address.check(text), (None, ""))

    def test_never_raises(self):
        """Whisper'dan gelen tuhaf metin uyandırma döngüsünü çökertmemeli."""
        rnd = random.Random(7)
        bits = ["Friday", "friday'e", "fridayı", "Fraydey", ",", ".", "...", "-", "'", "?", "mi", "kapat", "ne", "bir",
                "ya da", "bu", "uyandı", "dedi", "İ", "ß", "1.5", "claude", "hey", "adım", "benim", "ile", ";", "“"]
        for _ in range(4000):
            text = rnd.choice(["", " "]).join(rnd.choice(bits) for _ in range(rnd.randint(1, 7)))
            verdict, command = address.check(text)
            self.assertIn(verdict, (True, False, None), text)
            self.assertIsInstance(command, str)

    def test_fast(self):
        t = time.perf_counter()
        for s, _ in ALL:
            address.check(s)
        self.assertLess((time.perf_counter() - t) / len(ALL), 0.005)  # ölçülen ~0,03 ms; sınır yavaş makineye göre
        t = time.perf_counter()
        address.check("Friday " + "frida " * 400)
        self.assertLess(time.perf_counter() - t, 2)


class TestVoiceUsesIt(unittest.TestCase):
    """wait_for_wake: (tiny, small) yazımları sırayla verilir; dönen komut ve kaç söz tüketildiği denetlenir."""

    def wake(self, *heard, check=True):
        texts = [t for pair in heard for t in pair]
        out = io.StringIO()
        with mock.patch.object(voice, "record", lambda **k: np.ones(voice.RATE, np.int16)), \
                mock.patch.object(voice, "load_tiny", lambda: None), \
                mock.patch.object(voice, "_load_whisper", lambda: None), \
                mock.patch.object(voice, "_overhear", lambda *a: None), \
                mock.patch.object(voice, "_verify", lambda a: ("owner", None)), \
                mock.patch.object(voice, "ADDRESS_CHECK", check), \
                mock.patch.object(voice.endpoint, "FAST_WORDS", False), \
                mock.patch.object(voice, "_transcribe", lambda *a, **k: texts.pop(0)), contextlib.redirect_stdout(out):
            return voice.wait_for_wake(), len(texts), out.getvalue()

    def test_mention_is_ignored_then_call_wakes(self):
        got, left, log = self.wake(("Friday e yeni bir model", "Friday'e yeni bir model ekleyelim."),
                                   ("Friday ile uğraştın", "Friday ile çok uğraştın bugün."),
                                   ("Friday saat kaç", "Friday, saat kaç?"))
        self.assertEqual((got, left), ("saat kaç", 0))
        self.assertEqual(log.count("bana söylenmedi"), 2)

    def test_better_transcript_decides(self):
        # tiny eki düşürdü, small duydu
        self.assertEqual(self.wake(("Friday güncelledim", "Friday'i güncelledim."), ("Friday", "Friday."))[:2], ("", 0))
        # tiny ek uydurdu, small doğru duydu
        self.assertEqual(self.wake(("Friday'e ışığı kapat", "Friday, ışığı kapat."))[0], "ışığı kapat")
        # small adı duymadı: eskisi gibi "Efendim?"; ama tiny'de ad söz konusuysa sus
        self.assertEqual(self.wake(("Friday", "Fıray."))[0], "")
        self.assertEqual(self.wake(("Friday'i güncelledim", "Fıray'ı güncelledim"), ("Friday dur", "Friday dur"))[:2],
                         ("dur", 0))

    def test_name_last(self):
        self.assertEqual(self.wake(("ışığı kapat Friday", "Işığı kapat Friday."))[0], "Işığı kapat")

    def test_can_be_turned_off(self):
        self.assertEqual(self.wake(("Friday'i güncelledim", "Friday'i güncelledim"), check=False)[0], "'i güncelledim")

    def test_only_mentioned(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(voice.only_mentioned("Friday'e yeni bir model ekleyelim"))
            self.assertFalse(voice.only_mentioned("peki yarın"))  # cevaptan sonraki dinlemede ad gerekmez
            self.assertFalse(voice.only_mentioned("Friday, bir de yarını söyle"))


if __name__ == "__main__":
    unittest.main()
