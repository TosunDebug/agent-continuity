"""Real spawned processes; these tests do not substitute threads for lock contention."""
from contextlib import closing
import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

from agent_continuity import ContinuityError, Ledger, initialize_store
from tests.support import request, sha


def contender(directory, barrier, queue, operation, payload):
    try:
        barrier.wait(timeout=40)
        result = Ledger(directory).execute(operation, payload)
        queue.put({"pid": os.getpid(), "code": result["code"],
                   "generation": result["data"]["task"]["generation"],
                   "historical": result["historical_receipt"]})
    except ContinuityError as error:
        queue.put({"pid": os.getpid(), "code": error.code})
    except Exception as error:
        queue.put({"pid": os.getpid(), "unexpected_error": type(error).__name__})


def lock_writer(database, ready, release, mutate):
    connection = sqlite3.connect(database, autocommit=True)
    try:
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("BEGIN IMMEDIATE")
        if mutate:
            connection.execute("UPDATE tasks SET title='UNCOMMITTED-TITLE'")
            connection.execute("UPDATE events SET payload_json='{}'")
            connection.execute("UPDATE receipts SET result_json='{}'")
        ready.set()
        release.wait(timeout=50)
        connection.execute("ROLLBACK")
    finally:
        connection.close()


class ProcessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="agent-continuity-process-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.path = self.root / "store"
        initialize_store(self.path)
        self.ledger = Ledger(self.path)
        self.database = self.path / "ledger.sqlite3"
        self.context = multiprocessing.get_context("spawn")

    def race(self, phase, operation, payloads):
        self.assertEqual(12, len(payloads))
        barrier = self.context.Barrier(13)
        queue = self.context.Queue()
        processes = [self.context.Process(target=contender, args=(
            str(self.path), barrier, queue, operation, payload)) for payload in payloads]
        try:
            for process in processes:
                process.start()
            barrier.wait(timeout=40)
            results = [queue.get(timeout=45) for _ in processes]
            for process in processes:
                process.join(timeout=10)
                self.assertFalse(process.is_alive())
                self.assertEqual(0, process.exitcode)
            self.assertEqual(12, len({r["pid"] for r in results}))
            self.assertFalse(any("unexpected_error" in r for r in results), results)
            print("PROCESS_RACE " + json.dumps({"phase": phase, "processes": 12,
                                               "results": sorted(results, key=lambda r: r["pid"])}, sort_keys=True))
            return results
        finally:
            for process in processes:
                if process.pid is not None and process.is_alive():
                    process.terminate()
                    process.join(timeout=10)
            queue.close()
            queue.join_thread()

    def test_twelve_real_processes_have_one_claim_winner(self):
        self.ledger.execute("create", request("create", title="Contended task"))
        results = self.race("claim", "claim", [
            request("claim-" + str(n), actor="actor-" + str(n), expected_revision=0, ttl_ms=30_000)
            for n in range(12)])
        self.assertEqual(1, sum(r["code"] == "OK" for r in results))
        self.assertEqual(11, sum(r["code"] == "REVISION_CONFLICT" for r in results))
        events = self.ledger.execute("events")["data"]["events"]
        self.assertEqual(["create", "claim"], [event["operation"] for event in events])
        self.assertEqual(1, self.ledger.execute("status")["data"]["tasks"][0]["generation"])

    def test_twelve_idempotent_requests_commit_once(self):
        payload = request("same-key", title="One creation")
        results = self.race("idempotency", "create", [payload] * 12)
        self.assertEqual(1, sum(r["code"] == "OK" for r in results))
        self.assertEqual(11, sum(r["code"] == "REPLAYED" for r in results))
        self.assertTrue(all(r["historical"] for r in results if r["code"] == "REPLAYED"))
        self.assertEqual(1, len(self.ledger.execute("events")["data"]["events"]))
        with closing(sqlite3.connect(self.database, autocommit=True)) as connection:
            self.assertEqual((1, 1, 1), tuple(connection.execute("SELECT COUNT(*) FROM " + name).fetchone()[0]
                                            for name in ("tasks", "events", "receipts")))

    def test_real_elapsed_expiry_and_twelve_reclaimers_fence_old_owner(self):
        self.ledger.execute("create", request("create", title="Expired task"))
        old = self.ledger.execute("claim", request("claim", expected_revision=0, ttl_ms=1_000))
        expiry = old["data"]["task"]["expires_ms"]
        wait_ms = max(0, expiry + 30 - time.time_ns() // 1_000_000)
        time.sleep(wait_ms / 1_000)
        self.assertGreaterEqual(time.time_ns() // 1_000_000, expiry)
        results = self.race("expired-reclaim", "reclaim", [
            request("reclaim-" + str(n), actor="actor-" + str(n), expected_revision=1, ttl_ms=30_000,
                    reason="Actual elapsed expiry; preserve declared work", observed_checkpoint=None,
                    preserve_work=True) for n in range(12)])
        self.assertEqual(1, sum(r["code"] == "OK" for r in results))
        self.assertEqual(11, sum(r["code"] == "REVISION_CONFLICT" for r in results))
        with self.assertRaises(ContinuityError) as caught:
            self.ledger.execute("heartbeat", request(
                "stale", token=old["data"]["token"], expected_revision=2, ttl_ms=1_000))
        self.assertEqual("STALE_TOKEN", caught.exception.code)
        self.assertEqual(2, self.ledger.execute("status")["data"]["tasks"][0]["generation"])

    def start_writer(self, mutate):
        ready, release = self.context.Event(), self.context.Event()
        process = self.context.Process(target=lock_writer, args=(
            str(self.database), ready, release, mutate))
        process.start()
        self.assertTrue(ready.wait(timeout=20))
        return process, release

    def test_busy_is_distinct_and_retry_works_after_actual_writer_releases(self):
        process, release = self.start_writer(False)
        try:
            before = sha(self.database)
            with self.assertRaises(ContinuityError) as caught:
                Ledger(self.path, busy_timeout_ms=80).execute(
                    "create", request("busy", title="Retry later"))
            self.assertEqual("BUSY", caught.exception.code)
            self.assertEqual(before, sha(self.database))
        finally:
            release.set()
            process.join(timeout=10)
            if process.is_alive():
                process.terminate()
                process.join(timeout=10)
        self.assertEqual(0, process.exitcode)
        self.assertEqual("OK", self.ledger.execute("create", request("busy", title="Retry later"))["code"])

    def test_killed_uncommitted_writer_rolls_back_task_event_and_receipt(self):
        self.ledger.execute("create", request("create", title="Committed title"))
        before = sha(self.database)
        process, _ = self.start_writer(True)
        process.terminate()
        process.join(timeout=10)
        self.assertFalse(process.is_alive())
        self.assertNotEqual(0, process.exitcode)
        self.assertEqual("Committed title", self.ledger.execute("status")["data"]["tasks"][0]["title"])
        self.assertEqual("REPLAYED", self.ledger.execute("create", request("create", title="Committed title"))["code"])
        self.assertEqual(1, len(self.ledger.execute("events")["data"]["events"]))
        self.assertEqual(before, sha(self.database))
        with closing(sqlite3.connect(self.database, autocommit=True)) as connection:
            self.assertEqual("ok", connection.execute("PRAGMA integrity_check").fetchone()[0])
        self.assertEqual("OK", self.ledger.execute("claim", request("claim", expected_revision=0, ttl_ms=1_000))["code"])
