from pathlib import Path
import hashlib
import tempfile
import unittest
from unittest.mock import patch

from agent_continuity import ContinuityError, Ledger, initialize_store

DIGEST = "a" * 64


def request(key, *, actor="owner", task_id="task", **fields):
    return {"actor": actor, "request_id": key, "task_id": task_id,
            "instruction_digest": DIGEST, **fields}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="agent-continuity-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.path = self.root / "store"
        self.now = 1_700_000_000_000
        clock = patch("agent_continuity.store.utc_now_ms", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.initial = initialize_store(self.path)
        self.ledger = Ledger(self.path)
        self.database = self.path / "ledger.sqlite3"

    def error(self, code, operation, data):
        before = sha(self.database)
        with self.assertRaises(ContinuityError) as caught:
            self.ledger.execute(operation, data)
        self.assertEqual(code, caught.exception.code)
        self.assertEqual(before, sha(self.database), "rejection changed database bytes")
        return caught.exception

    def create(self, **fields):
        return self.ledger.execute("create", request("create", title="Example task", **fields))

    def claim(self, ttl_ms=10_000):
        self.create()
        return self.ledger.execute("claim", request("claim", expected_revision=0, ttl_ms=ttl_ms))

    def task(self):
        return self.ledger.execute("status", {"task_id": "task"})["data"]["tasks"][0]
