"""SQLite owns capture order, history and retention across request threads."""

import json
import re
import sqlite3
from collections.abc import Mapping
from contextlib import closing, contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

MAX_EVENTS = 100
MAX_ATTEMPTS = 25

# Preserve the existence of other headers for debugging, without retaining their values.
VISIBLE = {
    "accept",
    "content-encoding",
    "content-length",
    "content-type",
    "host",
    "user-agent",
    "x-delivery-id",
    "x-event",
    "x-request-id",
    "x-retry-count",
}
FIELD_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9a-zA-Z-]+")
APP_ID = 0x53504F4C  # SPOL
SCHEMA = f"""
BEGIN IMMEDIATE;
PRAGMA application_id = {APP_ID};
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at TEXT NOT NULL,
    channel TEXT NOT NULL,
    method TEXT NOT NULL,
    name TEXT NOT NULL,
    content_type TEXT NOT NULL,
    headers TEXT NOT NULL,
    body BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    target TEXT NOT NULL,
    status INTEGER,
    duration_ms INTEGER NOT NULL,
    response TEXT NOT NULL,
    error TEXT
);
CREATE INDEX IF NOT EXISTS by_event ON attempts(event_id, id DESC);
COMMIT;
"""
SUMMARY = """
    SELECT id, received_at, channel, method, name, content_type, length(body) AS size,
           (SELECT count(*) FROM attempts WHERE event_id = e.id) AS attempts,
           (SELECT max(id) FROM attempts WHERE event_id = e.id) AS last_attempt_id,
           (SELECT error FROM attempts WHERE event_id = e.id
            ORDER BY id DESC LIMIT 1) AS last_error,
           (SELECT status FROM attempts WHERE event_id = e.id
            ORDER BY id DESC LIMIT 1) AS last_status
"""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def clean_headers(headers: Mapping[str, str]) -> dict[str, str]:
    visible = {}
    for name, value in headers.items():
        if FIELD_NAME.fullmatch(name):
            safe = name.lower() in VISIBLE and value.isascii() and value.isprintable()
            visible[name.title()] = value if safe else "[redacted]"
    return visible


def event_name(headers: dict[str, str], body: bytes) -> str:
    name = headers.get("X-Event")
    if not name and "json" in headers.get("Content-Type", "").lower():
        try:
            data = json.loads(body)
            if isinstance(data, dict):
                name = data.get("type") or data.get("event")
        except (ValueError, RecursionError):
            # Invalid JSON is still valuable when debugging a sender.
            pass
    if isinstance(name, str) and name.strip() and name.isprintable():
        return name.strip()[:100]
    return "Untitled event"


@contextmanager
def connection(path: Path):
    """Give each thread its own connection and roll back failed writes."""
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        with db:
            yield db


class Store:
    def __init__(self, path: Path):
        self.path = path
        # Create private files by default, preserving existing file permissions.
        with suppress(FileExistsError):
            path.touch(mode=0o600, exist_ok=False)
        with connection(self.path) as db:
            app_id = db.execute("PRAGMA application_id").fetchone()[0]
            if app_id != APP_ID and (
                app_id or db.execute("SELECT 1 FROM sqlite_master").fetchone()
            ):
                raise sqlite3.DatabaseError("Use a new file or an existing Spool database")
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(SCHEMA)

    def capture(self, channel, method, headers, body, *, received_at=None) -> int:
        cleaned = clean_headers(headers)
        content_type = cleaned.get("Content-Type") or "application/octet-stream"
        with connection(self.path) as db:
            cursor = db.execute(
                """INSERT INTO events (received_at, channel, method, name, content_type, headers, body)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    received_at or now(),
                    channel,
                    method,
                    event_name(cleaned, body),
                    content_type,
                    json.dumps(cleaned),
                    body,
                ),
            )
            db.execute(
                """DELETE FROM events WHERE id <=
                   (SELECT id FROM events ORDER BY id DESC LIMIT 1 OFFSET ?)""",
                (MAX_EVENTS,),
            )
            return cursor.lastrowid

    def events(self) -> list[dict]:
        with connection(self.path) as db:
            return [dict(row) for row in db.execute(SUMMARY + " FROM events e ORDER BY id DESC")]

    def get(self, event_id: int) -> dict | None:
        with connection(self.path) as db:
            # Keep the summary, body and attempts on one snapshot.
            db.execute("BEGIN")
            row = db.execute(
                SUMMARY + ", headers, body FROM events e WHERE e.id = ?", (event_id,)
            ).fetchone()
            if row is None:
                return None
            result = dict(row)
            result["headers"] = json.loads(row["headers"])
            result["history"] = [
                dict(item)
                for item in db.execute(
                    """SELECT id, created_at, target, status, duration_ms, response, error
                       FROM attempts WHERE event_id = ? ORDER BY id DESC""",
                    (event_id,),
                )
            ]
            return result

    def record_attempt(
        self, event_id: int, *, target, created_at, status, duration_ms, response, error
    ) -> dict | None:
        with connection(self.path) as db:
            # The event can be deleted or evicted while the receiver is responding.
            cursor = db.execute(
                """INSERT INTO attempts
                       (event_id, created_at, target, status, duration_ms, response, error)
                   SELECT ?, ?, ?, ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM events WHERE id = ?)""",
                (event_id, created_at, target, status, duration_ms, response, error, event_id),
            )
            if not cursor.rowcount:
                return None
            db.execute(
                """DELETE FROM attempts WHERE event_id = ? AND id <=
                   (SELECT id FROM attempts WHERE event_id = ? ORDER BY id DESC LIMIT 1 OFFSET ?)""",
                (event_id, event_id, MAX_ATTEMPTS),
            )
            return {
                "id": cursor.lastrowid,
                "created_at": created_at,
                "target": target,
                "status": status,
                "duration_ms": duration_ms,
                "response": response,
                "error": error,
            }

    def delete(self, event_id: int) -> bool:
        with connection(self.path) as db:
            return db.execute("DELETE FROM events WHERE id = ?", (event_id,)).rowcount > 0
