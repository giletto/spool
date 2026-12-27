"""Optional end-to-end suite. Uses the actual server, SQLite and a fresh browser context."""

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from spool.server import Server
from spool.store import Store


class DashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = Store(Path(folder.name) / "events.db")
        self.server = Server(0, db, demo=True)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.05,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.goto(self.url)
        expect(self.page.locator("#name")).to_have_text("invoice.paid")

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_experiment_download_then_manual_replay(self):
        page = self.page
        page.locator("#run").click()
        expect(page.locator(".once .delivery code")).to_have_text(
            ["Inserted effect #3", "Reused effect #3"]
        )
        with page.expect_download() as export:
            page.get_by_text("Export JSON").click()
        evidence = json.loads(export.value.path().read_text())
        self.assertEqual([r["effects"] for r in evidence["runs"]], [2, 1])
        for run in evidence["runs"]:
            self.assertEqual([d["status"] for d in run["deliveries"]], [None, 200])
        expect(page.locator("#attempts")).to_have_text("2")
        page.locator("#replay").click()
        expect(page.locator("#attempts")).to_have_text("3")
        expect(page.locator("#history")).to_be_visible()
        expect(page.locator("#deliveries pre").first).to_contain_text('"received": true')

    def test_capture_search_inspect_and_delete(self):
        page = self.page
        event = {"type": "note.received", "body": "<strong>literal tag</strong>"}
        response = page.request.post(self.url + "/in/notes", data=event)
        self.assertEqual(response.status, 201)
        page.locator("#refresh").click()
        page.locator("#query").fill("notes")
        expect(page.locator(".item")).to_have_count(1)
        page.locator(".item").click()
        page.get_by_text("Payload", exact=True).click()
        expect(page.locator("#payload")).to_contain_text(event["body"])
        expect(page.locator("#payload strong")).to_have_count(0)
        page.locator("#pretty").click()
        self.assertEqual(json.loads(page.locator("#payload").inner_text()), event)
        page.get_by_text("Headers", exact=True).click()
        expect(page.locator("#pairs")).to_contain_text("application/json")
        page.locator("#remove").click()
        page.keyboard.press("Escape")
        expect(page.locator("#name")).to_have_text(event["type"])
        page.locator("#remove").click()
        page.locator("#confirm").click()
        expect(page.locator(".item")).to_have_count(0)
        self.assertIsNone(self.server.store.get(response.json()["id"]))

    def test_open_tab_cannot_replay_after_server_session_changes(self):
        # Hold the tab on its original snapshot even on a slow machine.
        self.page.route("**/api/events", lambda route: route.abort())
        self.server.session = "changed"
        with self.page.expect_response("**/api/events/10/replay") as response:
            self.page.locator("#replay").click()
        self.assertEqual(response.value.status, 409)
        expect(self.page.locator("#toast")).to_have_text("Spool restarted. Refresh the inbox.")
        self.assertEqual(self.server.store.get(10)["attempts"], 2)

    def test_mobile_inbox_navigation_and_filters(self):
        page = self.page
        page.set_viewport_size({"width": 375, "height": 812})
        page.locator("#filter").select_option("bad")
        expect(page.locator(".item")).to_have_count(2)
        page.locator(".item").first.click()
        expect(page.locator("#name")).to_have_text("address.updated")
        page.locator("#run").click()
        expect(page.locator(".results")).to_be_visible()
        for width in (320, 375, 430, 768, 1024):
            page.set_viewport_size({"width": width, "height": 800})
            overflow = page.evaluate("""() => ['html', '#detail', 'nav', '.once', '.naive']
              .filter(s => {
                const node = document.querySelector(s)
                return node.scrollWidth > node.clientWidth + 1
              })""")
            self.assertEqual(overflow, [], f"Horizontal overflow at {width}px")
        page.set_viewport_size({"width": 375, "height": 812})
        page.locator("#back").click()
        expect(page.locator("#inbox")).to_be_visible()

    def test_formatting_preserves_big_ids_duplicate_keys_and_strings(self):
        page = self.page
        raw = r'{"id":9007199254740993,"fee":1.2000,"x":2,"x":3,"nested":[{},{"v":"a, b\"c"}]}'
        response = page.request.post(
            self.url + "/in/precision", data=raw, headers={"Content-Type": "application/json"}
        )
        self.assertEqual(response.status, 201)
        page.locator("#refresh").click()
        page.locator(".item").filter(has_text="/in/precision").click()
        page.get_by_text("Payload", exact=True).click()
        page.locator("#pretty").click()
        text = page.locator("#payload").text_content()
        self.assertIn("\n", text)
        self.assertIn("9007199254740993", text)
        self.assertIn("1.2000", text)
        self.assertEqual(text.count('"x"'), 2)
        self.assertEqual(json.loads(text), json.loads(raw))
        page.locator("#pretty").click()
        self.assertEqual(page.locator("#payload").text_content(), raw)
