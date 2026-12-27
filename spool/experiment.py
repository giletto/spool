"""Drop a real HTTP acknowledgement after a receiver commits a local effect."""

from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from uuid import uuid4

from .replay import Target
from .store import connection

SCHEMA = """
CREATE TABLE effects (
    id INTEGER PRIMARY KEY,
    mode TEXT NOT NULL CHECK (mode IN ('naive', 'idempotent')),
    delivery_key TEXT NOT NULL,
    body BLOB NOT NULL
);
CREATE UNIQUE INDEX once_per_key ON effects(delivery_key) WHERE mode = 'idempotent';
CREATE TABLE receipts (
    id INTEGER PRIMARY KEY,
    effect_id INTEGER NOT NULL REFERENCES effects(id),
    applied INTEGER NOT NULL
);
"""


class ExperimentError(Exception):
    """The experiment did not produce a complete set of observed deliveries."""


class Ledger:
    def __init__(self, path: Path):
        self.path = path
        with connection(path) as db:
            db.executescript(SCHEMA)

    def receive(self, mode: str, key: str, body: bytes) -> int:
        """Write effect + receipt atomically. A retry can refer to a prior effect."""
        with connection(self.path) as db:
            insert = db.execute(
                """INSERT INTO effects (mode, delivery_key, body)
                   VALUES (?, ?, ?) ON CONFLICT DO NOTHING""",
                (mode, key, body),
            )
            if insert.rowcount:
                effect_id = insert.lastrowid
            else:
                prior = db.execute(
                    "SELECT id, body FROM effects WHERE mode = ? AND delivery_key = ?",
                    (mode, key),
                ).fetchone()
                if prior["body"] != body:
                    raise ValueError("A key may not be reused with a different body")
                effect_id = prior["id"]
            db.execute(
                "INSERT INTO receipts (effect_id, applied) VALUES (?, ?)",
                (effect_id, insert.rowcount),
            )
            return db.execute(
                """SELECT count(*) FROM receipts r JOIN effects e ON r.effect_id = e.id
                   WHERE e.mode = ? AND e.delivery_key = ?""",
                (mode, key),
            ).fetchone()[0]

    def inspect(self, mode: str) -> tuple[int, list[dict]]:
        with connection(self.path) as db:
            count = db.execute("SELECT count(*) FROM effects WHERE mode = ?", (mode,)).fetchone()[0]
            rows = db.execute(
                """SELECT r.effect_id, r.applied FROM receipts r JOIN effects e ON r.effect_id = e.id
                   WHERE e.mode = ? ORDER BY r.id""",
                (mode,),
            )
            return count, [
                {"applied": bool(row["applied"]), "effect_id": row["effect_id"]} for row in rows
            ]


class Receiver(HTTPServer):
    def __init__(self, ledger: Ledger, body: bytes):
        super().__init__(("127.0.0.1", 0), ReceiveHandler)
        self.ledger = ledger
        self.body = body
        self.key = uuid4().hex


class ReceiveHandler(BaseHTTPRequestHandler):
    server: Receiver
    timeout = 3

    def log_message(self, *args):
        pass

    def receive(self):
        if (
            self.path not in ("/naive", "/idempotent")
            or self.headers.get("Idempotency-Key") != self.server.key
            or self.headers.get("Content-Length") != str(len(self.server.body))
        ):
            return self.send_error(400)

        body = self.rfile.read(len(self.server.body))
        if body != self.server.body:
            return self.send_error(400)
        attempt = self.server.ledger.receive(self.path[1:], self.server.key, body)
        if attempt == 1:
            # The transaction is durable. Close the socket without sending status or headers.
            self.close_connection = True
            return
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_POST = do_PUT = do_PATCH = receive


def experiment(event: dict) -> dict:
    """Use an isolated database and ephemeral receiver even with a real replay target."""
    runs = []
    with TemporaryDirectory() as directory:
        ledger = Ledger(Path(directory, "receiver.db"))
        with Receiver(ledger, event["body"]) as receiver:
            thread = Thread(target=receiver.serve_forever, args=(0.01,))
            thread.start()
            try:
                for mode in ("naive", "idempotent"):
                    target = Target(receiver.server_port, "/" + mode)
                    sends = [target.deliver(event, key=receiver.key) for _ in range(2)]
                    effects, receipts = ledger.inspect(mode)
                    if len(receipts) != len(sends):
                        raise ExperimentError("Receiver did not record both requests")
                    deliveries = [
                        {
                            "attempt": index,
                            "status": send["status"],
                            "error": send["error"],
                            "duration_ms": send["duration_ms"],
                            **receipt,
                        }
                        for index, (send, receipt) in enumerate(
                            zip(sends, receipts, strict=True), start=1
                        )
                    ]
                    runs.append({"mode": mode, "effects": effects, "deliveries": deliveries})
            finally:
                receiver.shutdown()
                thread.join()
    return {"event_id": event["id"], "key": receiver.key, "runs": runs}
