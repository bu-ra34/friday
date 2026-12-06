"""HUD widget uçları (hud.py + ui.py yönlendirmesi). Ağ/tailscale/GPU yamalı."""
import http.client
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("FRIDAY_DB", os.path.join(tempfile.mkdtemp(prefix="friday_hud_"), "test.db"))
os.environ.setdefault("FRIDAY_BACKEND", "ollama")
import run  # noqa: E402

F = run.load_friday()
import hud  # noqa: E402
import ui  # noqa: E402

RSS = (b'<?xml version="1.0"?><rss version="2.0"><channel>'
       b'<item><title>Eski  haber</title><link>https://x.example/a</link><pubDate>Mon, 01 Jan 2026 10:00:00 GMT</pubDate></item>'
       b'<item><title>Yeni haber</title><link>https://x.example/b</link><pubDate>Tue, 02 Jan 2026 10:00:00 GMT</pubDate></item>'
       b'<item><title>Linksiz</title></item></channel></rss>')
ATOM = (b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Atom haber</title>'
        b'<link href="https://x.example/c"/><published>2026-01-03T10:00:00+03:00</published></entry></feed>')


class HudBase(unittest.TestCase):
    def setUp(self):
        hud.clear_cache()
        hud._geo.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.p = [mock.patch.object(hud, "LAYOUT_FILE", Path(self.tmp.name) / "hud_layout.json"),
                  mock.patch.object(hud, "CONFIG_FILE", Path(self.tmp.name) / "hud.json")]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()
        self.tmp.cleanup()
        hud.clear_cache()

    def get(self, name, **q):
        return hud.handle_get("/api/hud/" + name, {k: [v] for k, v in q.items()})


class TestEndpoints(HudBase):
    def test_system_shape_and_cache(self):
        tel = {"gpu_temp": 61, "vram_used": 4000, "vram_total": 8188, "gpu_util": 33, "ram_used": 12.5,
               "ram_total": 32.0, "tps": 41.2, "ctx": 16}
        with mock.patch.object(hud, "_telemetry", return_value=tel) as m, \
                mock.patch.object(hud, "_cores", return_value=[10.0, 20.0]):
            c, d = self.get("system")
            self.get("system")
        self.assertEqual(c, 200)
        self.assertEqual(d["gpu"], {"temp": 61, "vram_used": 4000, "vram_total": 8188, "util": 33})
        self.assertEqual(d["ram"], {"used": 12.5, "total": 32.0})
        self.assertEqual(d["cpu"]["cores"], [10.0, 20.0])
        self.assertEqual((d["tokens_per_s"], d["ctx"]), (41.2, 16))
        self.assertIsInstance(d["uptime_s"], int)
        self.assertEqual(m.call_count, 1)  # 1 sn içinde önbellekten

    def test_net_ok_missing_and_error(self):
        ts = {"BackendState": "Running", "Self": {"HostName": "PC", "Online": True, "OS": "windows"},
              "Peer": {"k1": {"HostName": "tel", "Online": False, "OS": "android"},
                       "k2": {"HostName": "tab", "Online": True, "OS": "ios"}}}
        with mock.patch.object(hud, "_run_tailscale", return_value=ts):
            _, d = self.get("net")
        self.assertTrue(d["tailscale"]["up"])
        self.assertEqual([x["name"] for x in d["tailscale"]["devices"]], ["PC", "tab", "tel"])
        hud.clear_cache()
        with mock.patch.object(hud, "_run_tailscale", return_value=None):
            c, d = self.get("net")
        self.assertEqual(c, 200)
        self.assertFalse(d["tailscale"]["up"])
        self.assertIn("error", d)
        hud.clear_cache()
        with mock.patch.object(hud, "_run_tailscale", side_effect=RuntimeError("x")):
            c, d = self.get("net")
        self.assertEqual((c, "error" in d), (200, True))

    def test_today_reminders_and_events(self):
        import reminders
        now = datetime.now()
        reminders.set_reminder((now + timedelta(days=1)).strftime("%Y-%m-%d 09:30"), "yarın işi")
        reminders.add_event((now + timedelta(days=5)).strftime("%Y-%m-%d 10:00"), "uzak", "0")
        reminders.add_event((now + timedelta(days=1)).strftime("%Y-%m-%d 14:00"), "toplantı", "0")
        _, d = self.get("today")
        titles = [(i["title"], i["day"]) for i in d["items"]]
        self.assertIn(("yarın işi", "yarın"), titles)
        self.assertIn(("toplantı", "yarın"), titles)
        self.assertNotIn("uzak", [t for t, _ in titles])
        self.assertEqual([i["time"] for i in d["items"] if i["day"] == "yarın"][:2], ["09:30", "14:00"])
        self.assertEqual(set(d["items"][0]), {"time", "title", "done", "day"})

    def test_news_parse_sort_and_cache(self):
        feeds = {"https://feeds.bbci.co.uk/turkce/rss.xml": RSS, "https://shiftdelete.net/feed": ATOM}

        def fake(url, limit=0):
            if url in feeds:
                return feeds[url]
            raise OSError("down")
        with mock.patch.object(hud, "_fetch", side_effect=fake) as m:
            _, d = self.get("news", sources="bbc,sdn,aa")
            n = m.call_count
            self.get("news", sources="bbc,sdn,aa")
        self.assertEqual(m.call_count, n)
        titles = [i["title"] for i in d["items"]]
        self.assertEqual(titles, ["Atom haber", "Yeni haber", "Eski haber"])  # linksiz atılır, ts azalan, boşluk sadeleşir
        self.assertEqual(set(d["items"][0]), {"source", "category", "title", "url", "ts"})
        self.assertTrue(d["partial"])  # aa düştü

    def test_news_all_down_is_error_not_exception(self):
        with mock.patch.object(hud, "_fetch", side_effect=OSError("down")):
            c, d = self.get("news")
        self.assertEqual(c, 200)
        self.assertIn("error", d)

    def test_news_bad_xml(self):
        with self.assertRaises(ValueError):
            hud.parse_feed(b"<rss><oops", "x", "y")

    def test_weather_and_mapping(self):
        def fake(url, limit=0):
            if "geocoding" in url:
                self.assertIn("name=%C4%B0stanbul", url)
                return json.dumps({"results": [{"latitude": 41.0, "longitude": 29.0, "name": "İstanbul"}]}).encode()
            return json.dumps({"current": {"temperature_2m": 12.34, "weather_code": 61}}).encode()
        with mock.patch.object(hud, "_fetch", side_effect=fake):
            _, d = self.get("weather")
        self.assertEqual(d, {"city": "İstanbul", "temp_c": 12.3, "desc": "Hafif yağmur"})

    def test_weather_unknown_city(self):
        with mock.patch.object(hud, "_fetch", return_value=b'{}'):
            _, d = self.get("weather", city="Yokyer")
        self.assertIn("error", d)

    def test_fx_frankfurter(self):
        def fake(url, limit=0):
            self.assertIn("frankfurter", url)
            return json.dumps({"rates": {"2026-12-02": {"TRY": 50.0}, "2026-12-03": {"TRY": 51.0}}}).encode()
        with mock.patch.object(hud, "_fetch", side_effect=fake):
            _, d = self.get("fx", codes="usd,eur,xx1,TRY")
        self.assertEqual([r["code"] for r in d["rates"]], ["USD", "EUR"])
        self.assertEqual(d["rates"][0], {"code": "USD", "try": 51.0, "change_pct": 2.0})

    def test_fx_falls_back_to_tcmb(self):
        xml = (b'<Tarih_Date><Currency CurrencyCode="USD"><Unit>1</Unit><ForexSelling>50.5</ForexSelling></Currency>'
               b'</Tarih_Date>')

        def fake(url, limit=0):
            if "tcmb" in url:
                return xml
            raise OSError("down")
        with mock.patch.object(hud, "_fetch", side_effect=fake):
            _, d = self.get("fx", codes="USD")
        self.assertEqual(d["rates"][0]["try"], 50.5)

    def test_fx_all_down(self):
        with mock.patch.object(hud, "_fetch", side_effect=OSError("down")):
            c, d = self.get("fx")
        self.assertEqual(c, 200)
        self.assertIn("error", d)

    def test_stale_value_served_when_refresh_fails(self):
        calls = {"n": 0}

        def fn():
            calls["n"] += 1
            if calls["n"] > 1:
                raise OSError("down")
            return {"v": 1}
        self.assertEqual(hud.cached("k", 0.05, fn), {"v": 1})
        time.sleep(0.1)
        self.assertEqual(hud.cached("k", 0.05, fn), {"v": 1})  # bayat anında döner
        time.sleep(0.1)
        self.assertEqual(hud.cached("k", 0.05, fn), {"v": 1})

    def test_slow_source_does_not_block_long(self):
        t0 = time.monotonic()
        r = hud.cached("slow", 5, lambda: time.sleep(2) or {"ok": 1}, wait=0.2)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertIn("error", r)

    def test_invoices_pending(self):
        import workflows
        before = self.get("invoices")[1]["pending"]
        workflows.draft_invoice_data("Acme", "1234567890", [{"name": "x", "qty": 1, "unit_price": 100}])
        self.assertEqual(self.get("invoices")[1]["pending"], before + 1)

    def test_status_shape(self):
        with mock.patch.object(hud, "_now_playing", return_value={"title": "T", "artist": "A", "playing": True}), \
                mock.patch.object(hud, "_volume", return_value=40), mock.patch.object(hud, "_unread_mail", return_value=3):
            _, d = self.get("status")
        self.assertEqual(d["now_playing"], {"title": "T", "artist": "A", "playing": True})
        self.assertEqual((d["volume"], d["unread_mail"]), (40, 3))
        self.assertIn("mode", d)

    def test_commands_map_to_known_widgets(self):
        _, d = self.get("commands")
        import re
        html = (Path(__file__).resolve().parent.parent / "ui" / "index.html").read_text(encoding="utf-8")
        widgets = set(re.findall(r"reg\('([a-z_]+)'", html))  # arayüzde gerçekten kayıtlı widget'lar
        tabs = set(re.findall(r'data-tab="([a-z]+)"', html))
        self.assertTrue(d["commands"])
        for c in d["commands"]:
            self.assertEqual(set(c), {"id", "title", "icon", "widget"})
            if c["widget"] is None:  # widget'sız komut Komut Merkezi sekmesini açar
                self.assertIn(c["id"], tabs)
            else:
                self.assertIn(c["widget"], widgets)

    def test_unknown_is_404(self):
        self.assertEqual(self.get("nope")[0], 404)


class TestHttp(HudBase):
    def setUp(self):
        super().setUp()
        ui.stop()
        ui.start(ports=range(8800, 8809))

    def tearDown(self):
        ui.stop()
        super().tearDown()

    def req(self, method, path, token=None, body=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", ui._port, timeout=10)
        h = {"Host": host or f"127.0.0.1:{ui._port}"}
        if token:
            h["X-Friday-Token"] = token
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data

    def test_get_needs_token_and_host(self):
        self.assertEqual(self.req("GET", "/api/hud/commands")[0], 403)
        self.assertEqual(self.req("GET", "/api/hud/commands?t=yanlis")[0], 403)
        self.assertEqual(self.req("GET", f"/api/hud/commands?t={ui._token}", host="evil.example")[0], 403)
        st, body = self.req("GET", f"/api/hud/commands?t={ui._token}")
        self.assertEqual(st, 200)
        self.assertIn("commands", json.loads(body))

    def test_layout_roundtrip_and_limits(self):
        self.assertEqual(self.req("GET", f"/api/hud/layout?t={ui._token}")[1], b'{"layout": null}')
        self.assertEqual(self.req("POST", "/api/hud/layout", body=b'{"layout":{}}')[0], 403)
        lay = {"layout": {"widgets": [{"id": "system", "x": 1, "y": 2}]}}
        st, _ = self.req("POST", "/api/hud/layout", token=ui._token, body=json.dumps(lay).encode())
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(self.req("GET", f"/api/hud/layout?t={ui._token}")[1]), lay)
        self.assertEqual(self.req("POST", "/api/hud/layout", token=ui._token, body=b"{oops")[0], 400)
        self.assertEqual(self.req("POST", "/api/hud/layout", token=ui._token, body=b'[1]')[0], 400)
        big = json.dumps({"layout": "x" * (210 * 1024)}).encode()
        self.assertEqual(self.req("POST", "/api/hud/layout", token=ui._token, body=big)[0], 413)
        ok = json.dumps({"layout": "x" * (150 * 1024)}).encode()  # MAX_BODY (16 KB) üstünde ama 200 KB altında
        self.assertEqual(self.req("POST", "/api/hud/layout", token=ui._token, body=ok)[0], 200)

    def test_endpoint_over_http_with_mock(self):
        with mock.patch.object(hud, "_invoices", return_value={"pending": 2}):
            st, body = self.req("GET", f"/api/hud/invoices?t={ui._token}")
        self.assertEqual((st, json.loads(body)), (200, {"pending": 2}))


if __name__ == "__main__":
    unittest.main()
