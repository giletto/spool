"""In-tab transport. Share the inbox, retention rules and effect ledger with Spool."""

import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from spool.demo import seed
from spool.experiment import Ledger
from spool.replay import Target
from spool.store import Store, now

SESSION = uuid4().hex
TARGET = "In-tab receiver · simulated HTTP"
_directory = TemporaryDirectory()
store = Store(Path(_directory.name, "inbox.db"))
# This address describes the synthetic history. Nothing here opens a socket.
seed(store, Target(8787, "/demo/receiver"))


def experiment(event: dict) -> dict:
    key = uuid4().hex
    runs = []
    with TemporaryDirectory() as directory:
        ledger = Ledger(Path(directory, "effects.db"))
        for mode in ("naive", "idempotent"):
            sends = []
            for _ in range(2):
                start = monotonic()
                attempt = ledger.receive(mode, key, event["body"])
                # The acknowledgement is suppressed only after the transaction commits.
                sends.append(
                    {
                        "duration_ms": round((monotonic() - start) * 1000),
                        "status": None if attempt == 1 else 200,
                        "error": "Simulated lost acknowledgement" if attempt == 1 else None,
                    }
                )
            runs.append(ledger.result(mode, sends))
    return {"event_id": event["id"], "key": key, "runs": runs, "transport": "simulated"}


def capture(request: dict) -> dict:
    channel = request["channel"]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", channel):
        raise ValueError(
            "Use a channel of 1–64 letters, digits, dashes or underscores. Start with a letter or digit."
        )
    body = request["body"].encode("utf-8")
    if len(body) > 65536:
        raise ValueError("The demo accepts up to 64 KiB of UTF-8 JSON.")
    try:
        # Decode only for validation. Store the original bytes, including number spelling.
        json.loads(body, parse_constant=reject_constant)
    except (ValueError, RecursionError) as error:
        raise ValueError(
            "Enter valid JSON with double-quoted keys and no trailing commas."
        ) from error
    headers = {"Content-Type": "application/json", "Content-Length": str(len(body))}
    return {"id": store.capture(channel, "POST", headers, body)}


def reject_constant(value):
    raise ValueError("JSON numbers must be finite")


def route(request: dict) -> dict:
    path = request["path"]
    method = request["method"]
    if not path and method == "GET":
        events = store.events()
        return {
            "events": events,
            "total": len(events),
            "target": TARGET,
            "demo": True,
            "session": SESSION,
        }
    if path == "/capture" and method == "POST":
        return capture(request)

    match = re.fullmatch(r"/([1-9][0-9]{0,17})(/experiment|/replay)?", path)
    if not match:
        raise ValueError("Unknown action")
    event_id = int(match[1])
    event = store.get(event_id)
    if event is None:
        raise ValueError("Event no longer in the inbox")
    if not match[2] and method == "GET":
        return {**event, "body": event["body"].decode(), "encoding": "utf-8"}
    if not match[2] and method == "DELETE":
        return {"deleted": store.delete(event_id)}
    if match[2] == "/experiment" and method == "POST":
        return experiment(event)
    if match[2] == "/replay" and method == "POST":
        start = monotonic()
        response = json.dumps({"received": True, "bytes": len(event["body"])})
        return store.record_attempt(
            event_id,
            created_at=now(),
            target=TARGET,
            status=202,
            error=None,
            duration_ms=round((monotonic() - start) * 1000),
            response=response,
        )
    raise ValueError("Unknown action")


def dispatch(raw: str) -> str:
    try:
        value = route(json.loads(raw))
    except ValueError as error:
        return json.dumps({"error": str(error)})
    return json.dumps({"value": value})
