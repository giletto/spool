"""Replay to one explicitly configured local receiver."""

import re
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException, IncompleteRead, RemoteDisconnected
from time import monotonic

from .store import now

MAX_PREVIEW = 4096
FORWARD = {"Content-Type", "Content-Encoding", "X-Event", "X-Delivery-Id", "X-Request-Id"}


@dataclass(frozen=True)
class Target:
    port: int
    path: str

    @classmethod
    def parse(cls, url: str) -> "Target":
        match = re.fullmatch(
            r"http://(?:127\.0\.0\.1|localhost):([0-9]{1,5})(/[a-zA-Z0-9._~/-]*)?", url
        )
        if not match or not 1 <= int(match[1]) <= 65535:
            raise ValueError("expected http://127.0.0.1:PORT/path or http://localhost:PORT/path")
        return cls(int(match[1]), match[2] or "/")

    def __str__(self) -> str:
        return f"http://127.0.0.1:{self.port}{self.path}"

    def deliver(self, event: dict, *, key: str | None = None) -> dict:
        headers = {
            name: value
            for name, value in event["headers"].items()
            if name in FORWARD and value != "[redacted]"
        }
        headers["User-Agent"] = "Spool/1.0"
        if key is not None:
            headers["Idempotency-Key"] = key
        created_at = now()
        start = monotonic()
        status = error = None
        preview = ""
        # A literal loopback address and a direct client avoid DNS, proxies and redirects.
        client = HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            client.request(event["method"], self.path, body=event["body"], headers=headers)
            with client.getresponse() as result:
                status = result.status
                try:
                    content = result.read(MAX_PREVIEW + 1)
                except IncompleteRead as exc:
                    content = exc.partial
                    incomplete = True
                else:
                    # Bounded reads can return early at EOF. http.client tracks the
                    # remaining body length, including zero for 204 and 304.
                    incomplete = bool(result.length) and len(content) <= MAX_PREVIEW
                if incomplete:
                    error = "Incomplete response body from the local receiver"
                preview = content[:MAX_PREVIEW].decode("utf-8", "replace")
                if len(content) > MAX_PREVIEW:
                    preview += "…"
        except RemoteDisconnected:
            error = "Connection closed before acknowledgement"
        except TimeoutError:
            error = "Receiver timed out"
        except (OSError, HTTPException, ValueError):
            error = "Could not complete the request to the local receiver"
        finally:
            client.close()
        return {
            "created_at": created_at,
            "target": str(self),
            "status": status,
            "duration_ms": round((monotonic() - start) * 1000),
            "response": preview,
            "error": error,
        }
