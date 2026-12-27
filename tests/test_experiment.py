import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from spool.experiment import Ledger, experiment


class LedgerTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.ledger = Ledger(Path(directory, "ledger.db"))

    def test_conflicting_body_is_rejected_without_receipt(self):
        self.ledger.receive("idempotent", "invoice-1", b"100")
        with self.assertRaises(ValueError):
            self.ledger.receive("idempotent", "invoice-1", b"200")
        self.assertEqual(
            self.ledger.inspect("idempotent"), (1, [{"applied": True, "effect_id": 1}])
        )

    def test_concurrent_retries_commit_once(self):
        def deliver(_):
            return self.ledger.receive("idempotent", "invoice-2", b"200")

        with ThreadPoolExecutor(max_workers=8) as pool:
            receipts = list(pool.map(deliver, range(24)))
        self.assertEqual(sorted(receipts), list(range(1, 25)))
        count, records = self.ledger.inspect("idempotent")
        self.assertEqual(count, 1)
        self.assertEqual({row["effect_id"] for row in records}, {1})
        self.assertEqual(sum(row["applied"] for row in records), 1)

    def test_independent_keys_are_independent_effects(self):
        self.ledger.receive("idempotent", "one", b"same")
        self.ledger.receive("idempotent", "two", b"same")
        self.assertEqual(self.ledger.inspect("idempotent")[0], 2)

    def test_failed_receipt_rolls_back_the_effect(self):
        with sqlite3.connect(self.ledger.path) as db:
            db.execute("""CREATE TRIGGER reject_receipt BEFORE INSERT ON receipts
                          BEGIN SELECT RAISE(ABORT, 'test write failure'); END""")
        db.close()
        with self.assertRaises(sqlite3.IntegrityError):
            self.ledger.receive("idempotent", "one", b"body")
        self.assertEqual(self.ledger.inspect("idempotent"), (0, []))

    def test_parallel_experiments_do_not_share_effects(self):
        event = {"id": 1, "method": "PUT", "headers": {}, "body": bytes(range(256))}
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(experiment, [event] * 3))
        self.assertEqual(len({result["key"] for result in results}), 3)
        for result in results:
            self.assertEqual([run["effects"] for run in result["runs"]], [2, 1])
