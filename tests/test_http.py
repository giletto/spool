import base64
import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

from spool.replay import MAX_PREVIEW, Target
from spool.server import ASSETS, MAX_BODY, Server
from spool.store import MAX_ATTEMPTS, MAX_EVENTS, Store, connection

CONTROL = {"X-Spool": "1"}


@contextmanager
def running(server):
    with server:
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


class Recorder(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_PATCH(self):
        self.server.requests.append(
            {
                "method": self.command,
                "path": self.path,
                "headers": self.headers,
                "body": self.rfile.read(int(self.headers["Content-Length"])),
            }
        )
        if self.path == "/drop":
            return
        if self.path == "/wait":
            self.server.received.set()
            self.server.release.wait(timeout=3)
        if self.path == "/redirect":
            self.send_response(307)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/other")
        else:
            self.send_response(201)
        self.end_headers()
        self.wfile.write(b"x" * (MAX_PREVIEW + 500) if self.path == "/large" else b"accepted")


class WebhookTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.store = Store(Path(folder, "spool.db"))
        self.server = self.enterContext(running(Server(0, self.store)))

    def request(self, method, path, body=None, headers=None):
        client = HTTPConnection("127.0.0.1", self.server.server_port, timeout=6)
        try:
            client.request(method, path, body, headers or {})
            response = client.getresponse()
            data = response.read()
            if response.headers.get_content_type() == "application/json":
                data = json.loads(data)
            return response.status, data
        finally:
            client.close()

    def receiver(self, path):
        receiver = self.enterContext(running(HTTPServer(("127.0.0.1", 0), Recorder)))
        receiver.requests = []
        self.server.target = Target(receiver.server_port, path)
        return receiver

    def capture(self, body=b"hello", headers=None):
        code, response = self.request("PATCH", "/in/payments", body, headers)
        self.assertEqual(code, 201)
        return response["id"]

    def test_dashboard_assets(self):
        for asset in ASSETS:
            with self.subTest(asset=asset):
                code, content = self.request("GET", asset)
                self.assertEqual(code, 200)
                self.assertTrue(content)
        self.assertEqual(self.request("GET", "/../__main__.py")[0], 404)
        self.assertEqual(self.request("GET", "/favicon.ico"), (204, b""))

    def test_capture_detail_and_restart(self):
        payload = '{"type":"send.receipt","message":"café"}'.encode()
        event_id = self.capture(
            payload,
            {
                "Content-Type": "application/json",
                "X-Delivery-ID": "abc",
                "Authorization": "test-value",
                "Cookie": "test-value",
                "X-Signature": "test-value",
                "X-Unknown-Header": "test-value",
            },
        )
        _, summary = self.request("GET", "/api/events")
        self.assertEqual(summary["total"], 1)
        self.assertIsNone(summary["target"])
        self.assertFalse(summary["demo"])
        self.assertNotIn("body", summary["events"][0])
        _, detail = self.request("GET", f"/api/events/{event_id}")
        self.assertEqual(detail["size"], len(payload))
        self.assertEqual(detail["name"], "send.receipt")
        self.assertEqual(detail["body"].encode(), payload)
        self.assertEqual(detail["encoding"], "utf-8")
        self.assertEqual(detail["headers"]["X-Delivery-Id"], "abc")
        self.assertNotIn("test-value", str(detail))
        saved = Store(self.store.path).get(event_id)
        self.assertEqual(saved["body"], payload)
        self.assertNotIn("test-value", str(saved))

    def test_unparseable_payloads_still_capture(self):
        for body in (b"{", b"[" * 1500, b'{"type":99}', b""):
            with self.subTest(size=len(body)):
                event_id = self.capture(body, {"Content-Type": "application/json"})
                self.assertEqual(self.store.get(event_id)["body"], body)

    def test_binary_replay_is_byte_exact_and_uses_allowed_headers_only(self):
        receiver = self.receiver("/orders")
        body = b"\x00\xff\xfe\x02"
        event_id = self.capture(
            body,
            {
                "Authorization": "not-forwarded",
                "Cookie": "not-forwarded",
                "X-Event": "order.changed",
                "Content-Type": "application/octet-stream",
                "X-Spool": "1",
                "Idempotency-Key": "not-forwarded",
            },
        )
        path = f"/api/events/{event_id}"
        _, detail = self.request("GET", path)
        self.assertEqual(detail["encoding"], "base64")
        self.assertEqual(base64.b64decode(detail["body"]), body)
        code, attempt = self.request("POST", path + "/replay", headers=CONTROL)
        self.assertEqual((code, attempt["status"], attempt["response"]), (200, 201, "accepted"))
        (sent,) = receiver.requests
        self.assertEqual((sent["path"], sent["body"], sent["method"]), ("/orders", body, "PATCH"))
        self.assertEqual(sent["headers"]["X-Event"], "order.changed")
        for name in ("Authorization", "Cookie", "X-Spool", "Idempotency-Key"):
            self.assertNotIn(name, sent["headers"])
        self.assertEqual(Store(self.store.path).get(event_id)["history"], [attempt])

    def test_replay_does_not_follow_redirects(self):
        receiver = self.receiver("/redirect")
        path = f"/api/events/{self.capture()}/replay"
        _, result = self.request("POST", path, headers=CONTROL)
        self.assertEqual(result["status"], 307)
        self.assertEqual(len(receiver.requests), 1)

    def test_replay_limits_response_preview(self):
        self.receiver("/large")
        _, result = self.request("POST", f"/api/events/{self.capture()}/replay", headers=CONTROL)
        self.assertEqual(result["response"], "x" * MAX_PREVIEW + "…")

    def test_connection_failure_is_persisted(self):
        self.receiver("/drop")
        _, result = self.request("POST", f"/api/events/{self.capture()}/replay", headers=CONTROL)
        self.assertIsNone(result["status"])
        self.assertTrue(result["error"])
        (summary,) = self.store.events()
        self.assertEqual(summary["attempts"], 1)
        self.assertIsNone(summary["last_status"])

    def test_experiment_bypasses_configured_receiver_and_replay_history(self):
        receiver = self.receiver("/never")
        event_id = self.capture(b"\xfa\x00")
        code, report = self.request("POST", f"/api/events/{event_id}/experiment", headers=CONTROL)
        self.assertEqual(code, 200)
        self.assertEqual(report["event_id"], event_id)
        naive, guarded = report["runs"]
        self.assertEqual([naive["mode"], guarded["mode"]], ["naive", "idempotent"])
        self.assertEqual([naive["effects"], guarded["effects"]], [2, 1])
        for run in (naive, guarded):
            first, retry = run["deliveries"]
            self.assertIsNone(first["status"])
            self.assertIn("closed", first["error"])
            self.assertTrue(first["applied"])
            self.assertEqual(retry["status"], 200)
            self.assertIsNone(retry["error"])
            self.assertEqual(retry["applied"], run == naive)
            self.assertEqual(first["effect_id"] == retry["effect_id"], run == guarded)
        self.assertEqual(receiver.requests, [])
        self.assertEqual(self.store.get(event_id)["history"], [])

    def test_overlapping_replays_are_rejected_while_the_request_is_in_flight(self):
        receiver = self.receiver("/wait")
        receiver.received = Event()
        receiver.release = Event()
        path = f"/api/events/{self.capture()}/replay"
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.request, "POST", path, None, CONTROL)
            try:
                self.assertTrue(receiver.received.wait(timeout=2))
                self.assertEqual(self.request("POST", path, headers=CONTROL)[0], 409)
            finally:
                receiver.release.set()
            self.assertEqual(future.result()[0], 200)
        self.assertEqual(len(receiver.requests), 1)
        self.assertEqual(self.request("POST", path, headers=CONTROL)[0], 200)
        self.assertEqual(len(receiver.requests), 2)

    def test_unrelated_database_is_unchanged(self):
        other = self.store.path.with_name("other.db")
        with connection(other) as db:
            db.execute("CREATE TABLE events(note TEXT)")
            db.execute("INSERT INTO events VALUES ('private')")
        before = other.read_bytes()
        with self.assertRaises(sqlite3.DatabaseError):
            Store(other)
        self.assertEqual(before, other.read_bytes())

    def test_request_material_is_absent_from_logs(self):
        output = StringIO()
        with redirect_stderr(output), redirect_stdout(output):
            code, item = self.request(
                "POST",
                "/in/billing?token=discard-me",
                b"person@example.invalid",
                {"Cookie": "discard-me"},
            )
            self.assertEqual(code, 201)
            self.assertEqual(self.request("GET", "/absent?key=discard-me")[0], 404)
            self.assertEqual(
                self.request("GET", "/api/events", headers={"Origin": "http://example.invalid"})[0],
                403,
            )
        self.assertEqual(output.getvalue(), "")
        self.assertNotIn("discard-me", str(self.store.get(item["id"])))

    def test_delete_while_replaying_never_resurrects_record(self):
        receiver = self.receiver("/wait")
        receiver.received = Event()
        receiver.release = Event()
        path = f"/api/events/{self.capture()}"
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.request, "POST", path + "/replay", None, CONTROL)
            try:
                self.assertTrue(receiver.received.wait(timeout=2))
                self.assertEqual(self.request("DELETE", path, headers=CONTROL)[0], 200)
            finally:
                receiver.release.set()
            self.assertEqual(future.result()[0], 409)
        self.assertEqual(self.store.events(), [])

    def test_origin_and_control_header_checks(self):
        path = f"/api/events/{self.capture()}"
        for headers in (
            {"Host": "other.invalid"},
            {"Origin": "null"},
            {"Origin": "http://localhost:4040"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            self.assertEqual(self.request("GET", path, headers=headers)[0], 403)
            self.assertEqual(self.request("POST", "/in/new", b"", headers)[0], 403)
        self.assertEqual(self.request("DELETE", path)[0], 403)
        self.assertEqual(self.request("POST", path + "/experiment")[0], 403)
        self.assertEqual(self.request("POST", path + "/replay")[0], 403)
        self.assertEqual(self.request("POST", path + "/replay", headers=CONTROL)[0], 409)
        self.assertEqual(self.request("POST", path + "/replay", b"{}", CONTROL)[0], 400)
        self.assertEqual(self.request("DELETE", path, headers=CONTROL)[0], 200)
        self.assertEqual(self.request("GET", path)[0], 404)
        self.assertEqual(self.request("DELETE", path, headers=CONTROL)[0], 404)

    def test_stale_dashboard_cannot_act_on_reused_event_id(self):
        receiver = self.receiver("/never")
        path = f"/api/events/{self.capture()}"
        _, summary = self.request("GET", "/api/events")
        stale = {**CONTROL, "X-Spool-Session": "previous-process"}
        self.assertEqual(self.request("GET", "/api/events", headers=stale)[0], 200)
        for method, suffix in [
            ("GET", ""),
            ("DELETE", ""),
            ("POST", "/experiment"),
            ("POST", "/replay"),
        ]:
            self.assertEqual(self.request(method, path + suffix, headers=stale)[0], 409)
        self.assertEqual(receiver.requests, [])
        current = {**CONTROL, "X-Spool-Session": summary["session"]}
        self.assertEqual(self.request("DELETE", path, headers=current)[0], 200)

    def test_body_and_header_limits(self):
        cases = [
            ({"Content-Length": str(MAX_BODY + 1)}, 413),
            ({"Content-Length": "-1"}, 400),
            ({"Transfer-Encoding": "chunked"}, 400),
            ({"X-Long": "x" * 17000}, 431),
        ]
        for headers, expected in cases:
            code, _ = self.request("POST", "/in/events", b"", headers)
            self.assertEqual(code, expected)
        self.assertEqual(self.request("POST", "/in/a/b", b"")[0], 404)
        self.assertEqual(self.request("GET", "/in/events")[0], 405)
        self.assertEqual(self.store.events(), [])

    def test_burst_capture_allocates_unique_ids_and_retains_newest(self):
        def send(index):
            return self.capture(f"batch-{index}".encode())

        with ThreadPoolExecutor(max_workers=16) as pool:
            ids = list(pool.map(send, range(MAX_EVENTS + 20)))
        self.assertEqual(len(set(ids)), len(ids))
        retained = [row["id"] for row in self.store.events()]
        self.assertEqual(retained, sorted(ids, reverse=True)[:MAX_EVENTS])

    def test_retention_and_cascade(self):
        event_id = self.capture()
        for index in range(MAX_ATTEMPTS + 2):
            self.store.record_attempt(
                event_id,
                target="http://127.0.0.1:4040/",
                created_at="2026-01-01T00:00:00Z",
                status=200,
                duration_ms=index,
                error=None,
                response="ok",
            )
        attempts = self.store.get(event_id)["history"]
        self.assertEqual(len(attempts), MAX_ATTEMPTS)
        self.assertEqual(attempts[-1]["duration_ms"], 2)
        self.assertEqual(self.store.events()[0]["last_attempt_id"], attempts[0]["id"])
        for _ in range(MAX_EVENTS):
            self.store.capture("events", "POST", {}, b"x")
        self.assertEqual(len(self.store.events()), MAX_EVENTS)
        self.assertIsNone(self.store.get(event_id))
        with connection(self.store.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM attempts").fetchone()[0], 0)

    def test_demo_receiver_replays_locally(self):
        self.server = self.enterContext(running(Server(0, self.store, demo=True)))
        _, summary = self.request("GET", "/api/events")
        self.assertTrue(summary["demo"])
        self.assertTrue(summary["session"])
        first = summary["events"][0]
        self.assertEqual(first["name"], "invoice.paid")
        path = f"/api/events/{first['id']}"
        _, detail = self.request("GET", path)
        self.assertEqual(detail["headers"]["X-Signature"], "[redacted]")
        _, result = self.request("POST", path + "/replay", headers=CONTROL)
        self.assertEqual(result["status"], 202)
        self.assertEqual(json.loads(result["response"])["bytes"], first["size"])
        _, refreshed = self.request("GET", "/api/events")
        self.assertEqual(refreshed["session"], summary["session"])

    def test_only_explicit_local_replay_urls_are_allowed(self):
        self.assertEqual(str(Target.parse("http://localhost:3100")), "http://127.0.0.1:3100/")
        for url in (
            "https://localhost:8888",
            "http://localhost",
            "http://localhost:0",
            "http://127.0.0.1:65536",
            "http://127.0.0.1:42/?x=1",
            "http://127.0.0.1:42/#part",
            "http://localhost:80@elsewhere:80",
            "http://user@localhost:80",
            "http://example.invalid:80",
            "http://[::1]:80",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                Target.parse(url)
