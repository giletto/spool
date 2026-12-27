"""Run Spool on a local development machine."""

import argparse
import sqlite3
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from .replay import Target
from .server import Server
from .store import Store


def main():
    parser = argparse.ArgumentParser(prog="spool", description="Inspect and replay local webhooks.")
    parser.add_argument("--port", type=int, default=8787, help="listen port (default 8787)")
    parser.add_argument("--db", type=Path, help="SQLite file (default ./spool.db)")
    parser.add_argument("--target", help="receiver URL, e.g. http://127.0.0.1:4000/hooks")
    parser.add_argument("--demo", action="store_true", help="temporary inbox and local receiver")
    args = parser.parse_args()
    if args.demo and (args.db is not None or args.target is not None):
        parser.error("--demo uses its own database and receiver")
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    try:
        target = Target.parse(args.target) if args.target is not None else None
    except ValueError as error:
        parser.error(str(error))
    if target and target.port == args.port:
        parser.error("Choose a receiver on a different port from Spool")

    try:
        with TemporaryDirectory() if args.demo else nullcontext() as directory:
            path = Path(directory, "demo.db") if args.demo else args.db or Path("spool.db")
            with Server(args.port, Store(path), target, demo=args.demo) as server:
                print(f"Spool listening at http://127.0.0.1:{server.server_port}/", flush=True)
                if args.demo:
                    print("Demo mode uses temporary data and a built-in receiver.", flush=True)
                server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, sqlite3.Error) as error:
        parser.exit(1, f"Could not start Spool: {error}\n")


if __name__ == "__main__":
    main()
