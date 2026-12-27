import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from spool.replay import MAX_PREVIEW, Target
from tests.test_http import running


class ReplayBodyTests(unittest.TestCase):
    def deliver(self, status, body, *, length=None):
        class Receiver(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.send_response(status)
                if length is None:
                    self.send_header("Transfer-Encoding", "chunked")
                else:
                    self.send_header("Content-Length", str(length))
                self.end_headers()
                self.wfile.write(body)

        with running(HTTPServer(("127.0.0.1", 0), Receiver)) as server:
            target = Target(server.server_port, "/")
            return target.deliver({"method": "POST", "headers": {}, "body": b""})

    def test_short_body_keeps_status_and_partial_response(self):
        attempt = self.deliver(200, b"x", length=8)
        self.assertEqual(attempt["status"], 200)
        self.assertEqual(attempt["response"], "x")
        self.assertIn("Incomplete", attempt["error"] or "")

    def test_missing_final_chunk_keeps_status(self):
        attempt = self.deliver(503, b"1\r\nx\r\n")
        self.assertEqual(attempt["status"], 503)
        self.assertEqual(attempt["response"], "x")
        self.assertIn("Incomplete", attempt["error"] or "")

    def test_no_content_does_not_require_a_body(self):
        attempt = self.deliver(204, b"", length=8)
        self.assertEqual(attempt["status"], 204)
        self.assertEqual(attempt["response"], "")
        self.assertIsNone(attempt["error"])

    def test_preview_limit_is_not_a_transport_error(self):
        for size in (MAX_PREVIEW, MAX_PREVIEW + 500):
            with self.subTest(size=size):
                attempt = self.deliver(200, b"x" * size, length=size)
                self.assertIsNone(attempt["error"])
                suffix = "…" if size > MAX_PREVIEW else ""
                self.assertEqual(attempt["response"], "x" * MAX_PREVIEW + suffix)
