"""HTTP interface for the inbox, inspection UI and configured receiver."""

import base64
import json
import re
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from threading import Lock
from uuid import uuid4

from .demo import seed
from .experiment import ExperimentError, experiment
from .replay import Target
from .store import Store

MAX_BODY = 1024 * 1024
MAX_HEADERS = 16 * 1024
STATIC = files("spool").joinpath("static")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/plex.woff2": ("plex.woff2", "font/woff2"),
}
INBOX = re.compile(r"/in/([a-zA-Z0-9][a-zA-Z0-9_-]{0,63})")
EVENT = re.compile(r"/api/events/([1-9][0-9]{0,17})(/replay|/experiment)?")


class Server(ThreadingHTTPServer):
    # Webhook deliveries can arrive in bursts while the accept loop starts workers.
    request_queue_size = 64
    daemon_threads = False

    def __init__(
        self, port: int, store: Store, target: Target | None = None, *, demo: bool = False
    ):
        super().__init__(("127.0.0.1", port), Handler)
        self.store = store
        self.target = target
        self.demo = demo
        self.session = uuid4().hex
        self.replay_lock = Lock()
        self.active_replays: set[int] = set()
        if demo:
            self.target = Target(self.server_port, "/demo/receiver")
            seed(store, self.target)


class Handler(BaseHTTPRequestHandler):
    server: Server
    timeout = 5

    def log_message(self, *args):
        # Request paths can carry query secrets. Never send them to stderr.
        pass

    def reply(self, status: int, data: bytes, content_type: str):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'",
        )
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_json(self, status: int, data: dict):
        self.reply(status, json.dumps(data).encode(), "application/json; charset=utf-8")

    def send_error(self, code, message=None, explain=None):
        self.send_json(code, {"error": self.responses.get(code, ("Invalid request",))[0]})

    def allowed_origin(self) -> bool:
        port = self.server.server_port
        hosts = self.headers.get_all("Host", [])
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:
            allowed.update({"127.0.0.1", "localhost"})
        if len(hosts) != 1 or hosts[0] not in allowed:
            return False
        origins = self.headers.get_all("Origin", [])
        if origins and origins != [f"http://{hosts[0]}"]:
            return False
        if (
            self.command == "GET"
            and self.path == "/"
            and self.headers.get("Sec-Fetch-Mode") == "navigate"
        ):
            return True
        return self.headers.get("Sec-Fetch-Site", "none") in {"same-origin", "none"}

    def dispatch(self):
        try:
            self.route()
        except (ConnectionError, TimeoutError):
            # Interrupted reads never reach capture(). The client may already be gone.
            self.close_connection = True
        except sqlite3.Error:
            self.send_json(503, {"error": "Storage unavailable"})

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = dispatch

    def route(self):
        if not self.allowed_origin():
            return self.send_json(403, {"error": "Open Spool from its local address"})
        if sum(len(k) + len(v) for k, v in self.headers.items()) > MAX_HEADERS:
            return self.send_json(431, {"error": "Headers exceed 16 KiB"})
        if self.headers.defects or "Transfer-Encoding" in self.headers:
            return self.send_json(400, {"error": "Use a fixed Content-Length"})
        for key in (
            "Content-Length",
            "Content-Type",
            "Content-Encoding",
            "X-Spool",
            "X-Spool-Session",
        ):
            if len(self.headers.get_all(key, [])) > 1:
                return self.send_json(400, {"error": f"Duplicate {key}"})
        length = self.headers.get("Content-Length", "0")
        if not re.fullmatch("[0-9]{1,18}", length):
            return self.send_json(400, {"error": "Invalid Content-Length"})
        size = int(length)
        if size > MAX_BODY:
            return self.send_json(413, {"error": "Body exceeds 1 MiB"})

        path = self.path.partition("?")[0]
        inbox = INBOX.fullmatch(path)
        if inbox or (self.server.demo and path == "/demo/receiver"):
            if self.command not in {"POST", "PUT", "PATCH"}:
                return self.send_json(405, {"error": "Send POST, PUT or PATCH"})
            if "Content-Length" not in self.headers:
                return self.send_json(411, {"error": "Content-Length required"})
            body = self.rfile.read(size)
            if len(body) != size:
                return self.send_json(400, {"error": "Incomplete request body"})
            if inbox is None:
                return self.send_json(202, {"received": True, "bytes": size})
            event_id = self.server.store.capture(inbox[1], self.command, self.headers, body)
            return self.send_json(201, {"id": event_id})

        if size:
            return self.send_json(400, {"error": "Unexpected body"})
        if self.command == "GET" and path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        if self.command == "GET" and path in ASSETS:
            filename, content_type = ASSETS[path]
            try:
                data = (STATIC / filename).read_bytes()
            except OSError:
                return self.send_json(500, {"error": "Dashboard asset unavailable"})
            return self.reply(200, data, content_type)
        if self.command == "GET" and path == "/api/events":
            events = self.server.store.events()
            self.send_json(
                200,
                {
                    "events": events,
                    "total": len(events),
                    "demo": self.server.demo,
                    "session": self.server.session,
                    "target": str(self.server.target) if self.server.target else None,
                },
            )
            return

        match = EVENT.fullmatch(path)
        if not match:
            return self.send_json(404, {"error": "Route not found"})
        if self.command != "GET" and self.headers.get("X-Spool") != "1":
            return self.send_json(403, {"error": "X-Spool: 1 required"})
        session = self.headers.get("X-Spool-Session")
        if session is not None and session != self.server.session:
            return self.send_json(409, {"error": "Spool restarted. Refresh the inbox."})

        self.event(int(match[1]), match[2])

    def event(self, event_id: int, action: str | None):
        store = self.server.store
        if self.command == "DELETE" and not action:
            if store.delete(event_id):
                return self.send_json(200, {"deleted": True})
            return self.send_json(404, {"error": "Event not found"})

        if self.command != ("POST" if action else "GET"):
            return self.send_json(405, {"error": "Method not allowed"})

        event = store.get(event_id)
        if event is None:
            return self.send_json(404, {"error": "Event not found"})
        if action == "/experiment":
            try:
                result = experiment(event)
            except (OSError, ExperimentError):
                return self.send_json(502, {"error": "Could not complete the local experiment"})
            return self.send_json(200, result)
        if action == "/replay":
            target = self.server.target
            if not target:
                return self.send_json(409, {"error": "Start Spool with --target to replay"})
            with self.server.replay_lock:
                if event_id in self.server.active_replays:
                    return self.send_json(409, {"error": "Replay already in progress"})
                self.server.active_replays.add(event_id)
            try:
                attempt = store.record_attempt(event_id, **target.deliver(event))
            finally:
                with self.server.replay_lock:
                    self.server.active_replays.remove(event_id)
            if attempt is None:
                return self.send_json(409, {"error": "Event removed during replay"})
            return self.send_json(200, attempt)

        try:
            event["body"] = event["body"].decode("utf-8")
            event["encoding"] = "utf-8"
        except UnicodeDecodeError:
            event["body"] = base64.b64encode(event["body"]).decode("ascii")
            event["encoding"] = "base64"
        self.send_json(200, event)
