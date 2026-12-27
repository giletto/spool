"""Exercise the Pages build in a clean browser, locally or via DEMO_URL."""

import json
import os
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from playwright.sync_api import expect, sync_playwright
from runtime import ROOT, SITE


class Assets(SimpleHTTPRequestHandler):
    def do_GET(self):
        try:
            super().do_GET()
        except (BrokenPipeError, ConnectionResetError):
            # The startup failure test cancels the concurrent runtime downloads.
            pass

    def log_message(self, *args):
        pass


class DemoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url = os.getenv("DEMO_URL")
        if not cls.url:
            if not (SITE / "index.html").is_file():
                raise RuntimeError("Build the demo with python demo/build.py first")
            handler = partial(Assets, directory=str(SITE.parent))
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            Thread(target=server.serve_forever, daemon=True).start()
            cls.addClassCleanup(server.server_close)
            cls.addClassCleanup(server.shutdown)
            cls.url = f"http://127.0.0.1:{server.server_port}/site/"
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(reduced_motion="reduce")
        self.addCleanup(self.page.context.close)
        self.errors = []
        self.requests = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.context.on("request", lambda r: self.requests.append((r.method, r.url)))

    def tearDown(self):
        self.assertEqual(self.errors, [])
        for method, url in self.requests:
            if not url.startswith("blob:"):
                self.assertEqual(method, "GET")
                self.assertTrue(url.startswith(self.url), url)

    def open_demo(self):
        response = self.page.goto(self.url)
        self.assertEqual(response.status, 200)
        expect(self.page.locator("#name")).to_have_text("invoice.paid", timeout=60000)
        expect(self.page.locator("#run")).to_be_visible()

    def test_receipts_match_a_real_loopback_failure(self):
        import sys

        sys.path.insert(0, str(ROOT))
        from spool.experiment import experiment

        self.open_demo()
        page = self.page
        page.locator("#run").click()
        expect(page.locator(".naive .result-title strong")).to_have_text("2 effects")
        expect(page.locator(".once .result-title strong")).to_have_text("1 effect")
        with page.expect_download() as ready:
            page.get_by_role("button", name="Export JSON").click()
        result = json.loads(ready.value.path().read_bytes())
        self.assertEqual(result["transport"], "simulated")
        body = page.locator("#payload").text_content().encode()
        native = experiment(
            {"id": result["event_id"], "method": "POST", "body": body, "headers": {}}
        )
        for runs in [native["runs"], result["runs"]]:
            for run in runs:
                for delivery in run["deliveries"]:
                    # The clocks and error text belong to different transports.
                    self.assertGreaterEqual(delivery.pop("duration_ms"), 0)
                    self.assertEqual(bool(delivery.pop("error")), delivery["attempt"] == 1)
        self.assertEqual(native["runs"], result["runs"])
        page.locator("#run").click()
        expect(page.locator(".key code")).not_to_have_text(result["key"])
        expect(page.locator("#attempts")).to_have_text("2")

    def test_create_replay_delete_offline_and_reset(self):
        self.open_demo()
        page = self.page
        page.context.set_offline(True)
        page.locator("#query").fill("invoice")
        page.locator("#connect").click()
        page.locator("#topic").fill("order-events")
        body = '{"type":"parcel.packed","id":9007199254740993123,"note":"å"}'
        page.locator("#draft").fill(body)
        page.locator("#create").click()
        expect(page.locator("#name")).to_have_text("parcel.packed")
        expect(page.locator("#count")).to_have_text("11")
        page.locator('[data-view="body"]').click()
        expect(page.locator("#payload")).to_have_text(body)
        page.locator("#pretty").click()
        expect(page.locator("#payload")).to_contain_text("9007199254740993123")
        page.locator("#replay").click()
        expect(page.locator("#attempts")).to_have_text("1")
        expect(page.locator("#deliveries")).to_contain_text("simulated HTTP")
        receipt = json.loads(page.locator("#deliveries pre").text_content())
        self.assertEqual(receipt, {"received": True, "bytes": len(body.encode())})
        page.locator("#remove").click()
        page.locator("#confirm").click()
        expect(page.locator("#count")).to_have_text("10")
        expect(page.locator("#name")).to_have_text("invoice.paid")
        page.context.set_offline(False)
        page.reload()
        expect(page.locator("#attempts")).to_have_text("2", timeout=60000)

    def test_rejects_invalid_synthetic_payloads(self):
        self.open_demo()
        page = self.page
        page.locator("#connect").click()
        page.locator("#topic").fill("two words")
        page.locator("#create").click()
        expect(page.locator("#issue")).to_contain_text("channel")
        page.locator("#topic").fill("events")
        for content, error in [("invalid", "JSON"), ("NaN", "JSON"), ("å" * 32769, "64 KiB")]:
            page.locator("#draft").fill(content)
            page.locator("#create").click()
            expect(page.locator("#issue")).to_contain_text(error)
        page.locator("#cancel").click()
        expect(page.locator("#count")).to_have_text("10")
        expect(page.locator("#connect")).to_be_focused()

    def test_mobile_navigation_and_results(self):
        page = self.page
        page.set_viewport_size({"width": 320, "height": 720})
        self.open_demo()
        page.locator("#run").click()
        expect(page.locator(".key code")).to_be_visible()
        for width in [320, 375, 768, 1024]:
            page.set_viewport_size({"width": width, "height": 720})
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        page.set_viewport_size({"width": 375, "height": 720})
        page.locator("#back").click()
        page.locator("#filter").select_option("bad")
        expect(page.locator("#count")).to_have_text("2")
        page.locator("#list button").first.click()
        expect(page.locator("#name")).to_have_text("address.updated")
        page.locator('[data-view="headers"]').click()
        expect(page.locator("#pairs")).to_contain_text("[redacted]")

    def test_failed_download_offers_recovery(self):
        self.page.context.route("**/app.zip", lambda route: route.abort())
        self.page.goto(self.url)
        expect(self.page.locator("#reload")).to_be_visible(timeout=30000)
        expect(self.page.locator("#connect")).to_be_disabled()
        expect(self.page.locator("main")).to_be_hidden()


if __name__ == "__main__":
    unittest.main(verbosity=2)
