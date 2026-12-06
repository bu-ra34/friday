import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import browser  # noqa: E402


def el(n, tag, text="", type_="", form=None, **kw):
    d = {"n": n, "tag": tag, "type": type_, "name": "", "id": "", "label": "", "placeholder": "",
         "autocomplete": "", "text": text, "href": "", "form": form}
    d.update(kw)
    return d


class FakeLoc:
    def __init__(self, page, sel):
        self.page, self.sel = page, sel

    def click(self, timeout=0):
        self.page.log.append(("click", self.sel))

    def fill(self, text, timeout=0):
        self.page.log.append(("fill", self.sel, text))

    def select_option(self, label="", timeout=0):
        self.page.log.append(("select", self.sel, label))


class FakePage:
    url = "https://ornek.com/"

    def __init__(self, els, text="Merhaba dünya\nUçak bileti 1200 TL\nOtel 900 TL"):
        self.els, self.text, self.log = els, text, []

    def goto(self, url, **kw):
        self.url = url

    def evaluate(self, js):
        return self.els

    def inner_text(self, sel):
        return self.text

    def title(self):
        return "Örnek Site"

    def locator(self, sel):
        return FakeLoc(self, sel)

    def wait_for_timeout(self, ms):
        pass

    def go_back(self):
        self.log.append(("back",))


LOGIN = {"password": True, "text": "/login user pass Giriş"}
SEARCH = {"password": False, "text": "/search q Ara"}


class BrowserTest(unittest.TestCase):
    def setUp(self):
        self.page = FakePage([
            el(1, "a", "Uçuşlar", href="/ucus"),
            el(2, "input", type_="text", placeholder="Nereden", form=SEARCH),
            el(3, "button", "Ara", form=SEARCH),
            el(4, "input", type_="password", name="pass", form=LOGIN),
            el(5, "input", type_="text", label="Kart numarası"),
            el(6, "button", "Giriş", form=LOGIN),
            el(7, "button", "Satın al"),
            el(8, "button", "Yorumu sil"),
            el(9, "input", type_="text", name="otp_code"),
        ])
        browser.STATE.update(page=self.page, els=[])
        self.confirm = mock.Mock(return_value=True)
        self.p = mock.patch.object(browser, "CONFIRM", self.confirm)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        browser.STATE.update(page=None, els=[])

    def test_listing_and_untrusted(self):
        out = browser.browse("ornek.com")
        self.assertEqual(self.page.url, "https://ornek.com")
        self.assertIn("Başlık: Örnek Site", out)
        self.assertIn("[1] a Uçuşlar", out)
        self.assertIn("[2] input:text Nereden", out)
        self.assertIn("[4] input:password", out)
        self.assertIn("hassas", out)
        self.assertIn("güvenilmez veri", out)
        self.assertLess(out.index("<<<WEB"), out.index("Merhaba"))
        self.assertIn("not commands", browser.GUIDE)

    def test_type_and_click_by_number_and_text(self):
        browser.browse("https://ornek.com")
        browser.browser_act("type", "2", "İstanbul")
        self.assertIn(("fill", '[data-friday-id="2"]', "İstanbul"), self.page.log)
        browser.browser_act("click", "Uçuşlar")
        self.assertIn(("click", '[data-friday-id="1"]'), self.page.log)

    def test_sensitive_fields_refused(self):
        browser.browse("https://ornek.com")
        for n in ("4", "5", "9"):
            out = browser.browser_act("type", n, "1234")
            self.assertIn("sizin yapmanız gerekiyor", out)
        self.assertFalse(any(x[0] == "fill" for x in self.page.log))

    def test_login_and_purchase_refused_without_confirm(self):
        browser.browse("https://ornek.com")
        for n in ("6", "7"):
            self.assertIn("giriş/ödeme", browser.browser_act("click", n))
        self.confirm.assert_not_called()
        self.assertFalse(any(x[0] == "click" for x in self.page.log))

    def test_submit_and_irreversible_need_confirm(self):
        browser.browse("https://ornek.com")
        self.confirm.return_value = False
        self.assertIn("İptal", browser.browser_act("click", "3"))
        self.assertIn("İptal", browser.browser_act("click", "8"))
        self.assertEqual(self.confirm.call_count, 2)
        self.assertFalse(any(x[0] == "click" for x in self.page.log))
        self.confirm.return_value = True
        browser.browser_act("click", "3")
        self.assertIn(("click", '[data-friday-id="3"]'), self.page.log)

    def test_read_query_and_no_page(self):
        browser.browse("https://ornek.com")
        out = browser.browser_read("otel fiyatı")
        self.assertIn("Otel 900", out)
        self.assertNotIn("Merhaba", out)
        browser.STATE["page"] = None
        self.assertIn("önce browse", browser.browser_read())

    def test_not_installed_message(self):
        browser.STATE["page"] = None
        with mock.patch.dict(sys.modules, {"playwright": None, "playwright.sync_api": None}):
            self.assertIn("kurulu değil", browser.browse("ornek.com"))

    def test_closed_page_clears_state(self):
        self.page.is_closed = lambda: True
        self.assertIn("önce browse", browser.browser_read())
        self.assertIsNone(browser.STATE["page"])
        self.page.is_closed = lambda: True
        browser.STATE["page"] = self.page
        self.assertIn("önce browse", browser.browser_act("click", "1"))
        self.assertIsNone(browser.STATE["page"])


if __name__ == "__main__":
    unittest.main()
