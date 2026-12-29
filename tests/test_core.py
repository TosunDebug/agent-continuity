from contextlib import closing
import copy
import sqlite3
import uuid
from unittest.mock import patch

from agent_continuity import ContinuityError, Ledger, initialize_store
from agent_continuity.validation import MAX_COUNTER
from tests.support import DIGEST, StoreCase, request, sha


class CoreTests(StoreCase):
    def test_handoff_preserves_checkpoint_and_immediately_fences_previous_owner(self):
        first = self.claim()
        old_token = first["data"]["token"]
        declaration = {"checkpoint_id": "cp-handoff", "summary": "Fixture verified", "next_action": "Inspect tests"}
        self.ledger.execute("checkpoint", request("progress", token=old_token, expected_revision=1,
                                                  checkpoint=declaration))
        command = request("handoff", token=old_token, expected_revision=2, ttl_ms=20_000,
                          next_owner="worker-two", observed_checkpoint="cp-handoff")
        result = self.ledger.execute("handoff", command)
        task, token = result["data"]["task"], result["data"]["token"]
        self.assertTrue(result["current_lease_validated"])
        self.assertEqual(("worker-two", 2, 3, "in_progress", "cp-handoff", self.now + 20_000),
                         (task["owner"], task["generation"], task["revision"], task["state"],
                          task["checkpoint_id"], task["expires_ms"]))
        self.assertEqual(("worker-two", 2), (token["owner"], token["generation"]))
        exported = self.ledger.execute("export", {"task_id": "task"})["data"]
        self.assertEqual(exported["checkpoint"]["declaration"], declaration)
        events = self.ledger.execute("events", {"task_id": "task"})["data"]["events"]
        self.assertEqual(["create", "claim", "checkpoint", "handoff"], [event["operation"] for event in events])
        self.assertEqual(("owner", "worker-two"), (events[-1]["before_owner"], events[-1]["after"]["owner"]))
        self.error("STALE_TOKEN", "heartbeat", request("old", token=old_token, expected_revision=3, ttl_ms=10_000))
        self.error("LEASE_ACTIVE", "claim", request("third", actor="third", expected_revision=3, ttl_ms=10_000))
        self.ledger.execute("heartbeat", request("new", actor="worker-two", token=token,
                                                 expected_revision=3, ttl_ms=10_000))
        replay = self.ledger.execute("handoff", command)
        self.assertEqual("REPLAYED", replay["code"])
        self.assertFalse(replay["current_lease_validated"])
        self.assertEqual(4, self.task()["revision"])

    def test_handoff_rejects_wrong_owner_revision_checkpoint_and_expiry(self):
        owned = self.claim(ttl_ms=1_000)
        command = request("handoff", token=owned["data"]["token"], expected_revision=1,
                          ttl_ms=10_000, next_owner="worker-two", observed_checkpoint=None)
        self.error("INVALID_INPUT", "handoff", {**command, "next_owner": "owner"})
        self.error("OWNER_MISMATCH", "handoff", {**command, "actor": "worker-three"})
        self.error("REVISION_CONFLICT", "handoff", {**command, "expected_revision": 0})
        self.error("CHECKPOINT_CHANGED", "handoff", {**command, "observed_checkpoint": "old"})
        self.now += 1_000
        self.error("LEASE_EXPIRED", "handoff", command)
        self.assertEqual("owner", self.task()["owner"])

    def test_status_lease_filter_uses_one_clock_before_pagination(self):
        for name in ("a", "b", "c", "d"):
            self.ledger.execute("create", request("create-" + name, task_id=name, title=name))
        for name, actor, ttl in (("a", "alice", 1000), ("b", "bob", 2000),
                                 ("c", "alice", 1000)):
            self.ledger.execute("claim", request("claim-" + name, task_id=name, actor=actor,
                                               expected_revision=0, ttl_ms=ttl))
        before = sha(self.database)
        self.now += 1000
        full = self.ledger.execute("status")["data"]["tasks"]
        self.assertEqual(["expired", "active", "expired", "unowned"],
                         [t["lease_state"] for t in full])
        with patch("agent_continuity.store.utc_now_ms", side_effect=[self.now, self.now + 50_000]) as clock:
            first = self.ledger.execute("status", {"lease_state": "expired", "owner": "alice",
                                                   "state": "claimed", "limit": 1})
        clock.assert_called_once_with()
        page = first["data"]
        self.assertEqual([full[0]], page["tasks"])
        self.assertTrue(page["has_more"])
        self.assertEqual("a", page["next_after_task_id"])
        second = self.ledger.execute("status", {"lease_state": "expired", "owner": "alice",
                                                "state": "claimed", "limit": 1,
                                                "after_task_id": page["next_after_task_id"]})["data"]
        self.assertEqual([full[2]], second["tasks"])
        self.assertFalse(second["has_more"])
        for state in ("active", "unowned", "clock_unknown"):
            filtered = self.ledger.execute("status", {"lease_state": state})["data"]["tasks"]
            self.assertEqual([t for t in full if t["lease_state"] == state], filtered)
        self.now -= 1001
        full_rollback = self.ledger.execute("status")["data"]["tasks"]
        self.assertEqual(["clock_unknown", "clock_unknown", "clock_unknown", "unowned"],
                         [t["lease_state"] for t in full_rollback])
        for state in ("active", "expired", "unowned", "clock_unknown"):
            filtered = self.ledger.execute("status", {"lease_state": state})["data"]["tasks"]
            self.assertEqual([t for t in full_rollback if t["lease_state"] == state], filtered)
        self.assertEqual(before, sha(self.database))
        for invalid in ("owned", "", None, ["active"], True):
            self.error("INVALID_INPUT", "status", {"lease_state": invalid})
        self.error("INVALID_INPUT", "status", {"task_id": "a", "lease_state": "active"})

    def test_status_filters_before_cursor_pagination(self):
        for name in ("a", "b", "c", "d"):
            self.ledger.execute("create", request("create-" + name, task_id=name, title=name))
        for name, actor in (("a", "alice"), ("b", "bob"), ("c", "alice")):
            self.ledger.execute("claim", request("claim-" + name, task_id=name, actor=actor,
                                               expected_revision=0, ttl_ms=10_000))
        before = sha(self.database)
        first = self.ledger.execute("status", {"owner": "alice", "state": "claimed", "limit": 1})["data"]
        self.assertEqual(["a"], [t["task_id"] for t in first["tasks"]])
        self.assertTrue(first["has_more"])
        self.assertEqual("a", first["next_after_task_id"])
        second = self.ledger.execute("status", {"owner": "alice", "state": "claimed",
                                                 "limit": 1, "after_task_id": "a"})["data"]
        self.assertEqual(["c"], [t["task_id"] for t in second["tasks"]])
        self.assertFalse(second["has_more"])
        planned = self.ledger.execute("status", {"state": "planned"})["data"]
        self.assertEqual(["d"], [t["task_id"] for t in planned["tasks"]])
        self.assertEqual([], self.ledger.execute("status", {"owner": "nobody"})["data"]["tasks"])
        self.now += 10_001
        expired = self.ledger.execute("status", {"owner": "alice", "limit": 1})["data"]["tasks"][0]
        self.assertEqual("expired", expired["lease_state"])
        self.assertEqual(4, len(self.ledger.execute("status")["data"]["tasks"]))
        self.assertEqual(before, sha(self.database))
        self.error("INVALID_INPUT", "status", {"state": "expired"})
        self.error("INVALID_INPUT", "status", {"owner": None})
        self.error("INVALID_INPUT", "status", {"state": ["claimed"]})
        self.error("INVALID_INPUT", "status", {"task_id": "a", "owner": "alice"})

    def test_initialization_is_exclusive_and_uses_one_database(self):
        self.assertEqual(str(uuid.UUID(self.initial["data"]["store_id"])),
                         self.initial["data"]["store_id"])
        before = sha(self.database)
        with self.assertRaises(ContinuityError) as caught:
            initialize_store(self.path)
        self.assertEqual("STORE_EXISTS", caught.exception.code)
        self.assertEqual(before, sha(self.database))
        self.assertEqual(["ledger.sqlite3"], sorted(p.name for p in self.path.iterdir()))
        with closing(sqlite3.connect(self.database, autocommit=True)) as connection:
            self.assertEqual("delete", connection.execute("PRAGMA journal_mode").fetchone()[0])
            self.assertEqual("ok", connection.execute("PRAGMA integrity_check").fetchone()[0])

    def test_init_timeout_is_validated_before_directory_creation(self):
        for number, value in enumerate((-1, True, 30_001)):
            path = self.root / ("invalid-timeout-" + str(number))
            with self.subTest(timeout=value):
                with self.assertRaises(ContinuityError) as caught:
                    initialize_store(path, busy_timeout_ms=value)
                self.assertEqual("INVALID_INPUT", caught.exception.code)
                self.assertFalse(path.exists())
        valid = self.root / "zero-timeout"
        self.assertEqual("OK", initialize_store(valid, busy_timeout_ms=0)["code"])
        self.assertEqual("OK", Ledger(valid).execute("status")["code"])

    def test_complete_lifecycle_preserves_progress_and_retained_history(self):
        created = self.create(scope=["src/core.py"], acceptance=["Review the result"])
        self.assertEqual(("planned", 0, 0), tuple(created["data"]["task"][k] for k in
                                               ("state", "generation", "revision")))
        claim = self.ledger.execute("claim", request("claim", expected_revision=0, ttl_ms=10_000))
        token = claim["data"]["token"]
        self.assertTrue(claim["current_lease_validated"])
        heartbeat = self.ledger.execute("heartbeat", request(
            "heartbeat", token=token, expected_revision=1, ttl_ms=20_000))
        self.assertEqual(2, heartbeat["data"]["task"]["revision"])
        checkpoint = {"checkpoint_id": "checkpoint-1", "summary": "Implementation recorded",
                      "next_action": "Review the declared changes", "changed_paths": ["src/core.py"]}
        saved = self.ledger.execute("checkpoint", request(
            "checkpoint", token=token, expected_revision=2, checkpoint=checkpoint))
        self.assertEqual(("in_progress", 1, 3), tuple(saved["data"]["task"][k] for k in
                                                   ("state", "generation", "revision")))
        released = self.ledger.execute("release", request("release", token=token, expected_revision=3))
        self.assertIsNone(released["data"]["token"])
        self.assertFalse(released["current_lease_validated"])
        self.assertEqual(("in_progress", "unowned", "checkpoint-1"),
                         tuple(self.task()[k] for k in ("state", "lease_state", "checkpoint_id")))
        second = self.ledger.execute("claim", request(
            "claim-again", actor="next-owner", expected_revision=4, ttl_ms=10_000))
        self.assertEqual(2, second["data"]["token"]["generation"])
        self.assertEqual("in_progress", second["data"]["task"]["state"])
        exported = self.ledger.execute("export", {"task_id": "task"})
        self.assertEqual(checkpoint, exported["data"]["checkpoint"]["declaration"])
        events = self.ledger.execute("events")["data"]["events"]
        self.assertEqual(["create", "claim", "heartbeat", "checkpoint", "release", "claim"],
                         [e["operation"] for e in events])
        replayed_state = {}
        for event in events:
            replayed_state[event["task_id"]] = event["after"]
        current = self.task()
        current.pop("lease_state")
        self.assertEqual(current, replayed_state["task"])

    def test_expiry_equality_rejects_every_owner_write_and_does_not_finish_work(self):
        claim = self.claim(ttl_ms=1_000)
        self.now += 1_000
        token = claim["data"]["token"]
        for operation, extra in [
            ("heartbeat", {"ttl_ms": 1_000}), ("release", {}),
            ("checkpoint", {"checkpoint": {"checkpoint_id": "late", "summary": "Late",
                                           "next_action": "Observe"}}),
        ]:
            with self.subTest(operation=operation):
                self.error("LEASE_EXPIRED", operation, request(
                    operation, token=token, expected_revision=1, **extra))
        self.assertEqual(("claimed", "expired"), (self.task()["state"], self.task()["lease_state"]))

    def test_reclaim_requires_expiry_reason_ack_checkpoint_and_revision(self):
        claim = self.claim(ttl_ms=1_000)
        data = request("reclaim", actor="next", expected_revision=1, ttl_ms=1_000,
                       reason="Lease expired; preserve existing work", observed_checkpoint=None,
                       preserve_work=True)
        self.error("LEASE_ACTIVE", "reclaim", data)
        self.now += 1_000
        self.error("LEASE_EXPIRED", "claim",
                   request("ordinary", actor="next", expected_revision=1, ttl_ms=1_000))
        self.error("RECLAIM_ACK_REQUIRED", "reclaim", {**data, "preserve_work": False})
        self.error("CHECKPOINT_CHANGED", "reclaim", {**data, "observed_checkpoint": "unseen"})
        self.error("REVISION_CONFLICT", "reclaim", {**data, "expected_revision": 0})
        self.error("INVALID_INPUT", "reclaim", {**data, "reason": ""})
        reclaimed = self.ledger.execute("reclaim", data)
        self.assertEqual((2, "next"), (reclaimed["data"]["token"]["generation"],
                                      reclaimed["data"]["token"]["owner"]))
        self.error("STALE_TOKEN", "heartbeat", request(
            "stale", expected_revision=2, token=claim["data"]["token"], ttl_ms=1_000))
        event = self.ledger.execute("events")["data"]["events"][-1]
        self.assertEqual("owner", event["before_owner"])
        self.assertEqual(1, event["before_generation"])
        self.assertEqual("next", event["after"]["owner"])
        self.assertEqual("Lease expired; preserve existing work", event["request"]["reason"])

    def test_reclaim_preserves_checkpoint_and_requires_observed_latest(self):
        claim = self.claim(ttl_ms=1_000)
        cp = {"checkpoint_id": "retained", "summary": "Work remains", "next_action": "Inspect"}
        self.ledger.execute("checkpoint", request(
            "cp", token=claim["data"]["token"], expected_revision=1, checkpoint=cp))
        self.now += 1_000
        data = request("takeover", actor="next", expected_revision=2, ttl_ms=1_000,
                       reason="Expired owner", observed_checkpoint="retained", preserve_work=True)
        self.error("CHECKPOINT_CHANGED", "reclaim", {**data, "observed_checkpoint": None})
        result = self.ledger.execute("reclaim", data)
        self.assertEqual(("in_progress", "retained"), tuple(
            result["data"]["task"][k] for k in ("state", "checkpoint_id")))
        self.assertEqual(cp, self.ledger.execute("export", {"task_id": "task"})["data"]["checkpoint"]["declaration"])

    def test_foreign_actor_task_and_store_tokens_are_rejected(self):
        claim = self.claim()
        token = claim["data"]["token"]
        heartbeat = request("hb", token=token, expected_revision=1, ttl_ms=1_000)
        self.error("OWNER_MISMATCH", "heartbeat", {**heartbeat, "actor": "foreign"})
        self.error("STALE_TOKEN", "heartbeat",
                   {**heartbeat, "token": {**token, "task_id": "different"}})
        other = initialize_store(self.root / "other")
        self.error("STALE_TOKEN", "heartbeat", {**heartbeat, "token":
                   {**token, "store_id": other["data"]["store_id"]}})
        self.error("OWNER_MISMATCH", "release", request(
            "release", actor="foreign", token=token, expected_revision=1))

    def test_instruction_and_revision_gates_are_independent(self):
        self.create()
        claim = request("claim", expected_revision=0, ttl_ms=1_000)
        self.error("INSTRUCTION_MISMATCH", "claim", {**claim, "instruction_digest": "b" * 64})
        self.error("REVISION_CONFLICT", "claim", {**claim, "expected_revision": 3})
        owned = self.ledger.execute("claim", claim)
        token = owned["data"]["token"]
        self.ledger.execute("heartbeat", request("hb", token=token, expected_revision=1, ttl_ms=1_000))
        self.error("REVISION_CONFLICT", "checkpoint", request(
            "cp", token=token, expected_revision=1,
            checkpoint={"checkpoint_id": "cp", "summary": "Stale", "next_action": "Observe"}))

    def test_heartbeat_never_shortens_expiry_and_advances_revision(self):
        claim = self.claim(ttl_ms=20_000)
        self.now += 1
        heartbeat = self.ledger.execute("heartbeat", request(
            "hb", token=claim["data"]["token"], expected_revision=1, ttl_ms=1_000))
        self.assertEqual(claim["data"]["task"]["expires_ms"], heartbeat["data"]["task"]["expires_ms"])
        self.assertEqual(2, heartbeat["data"]["task"]["revision"])

    def test_release_revokes_old_owner_and_new_claim_uses_new_generation(self):
        claim = self.claim()
        token = claim["data"]["token"]
        self.ledger.execute("release", request("release", token=token, expected_revision=1))
        self.error("OWNER_MISMATCH", "heartbeat", request(
            "old", token=token, expected_revision=2, ttl_ms=1_000))
        self.error("NO_LEASE", "reclaim", request(
            "reclaim", expected_revision=2, ttl_ms=1_000, reason="No recorded lease",
            observed_checkpoint=None, preserve_work=True))
        next_claim = self.ledger.execute("claim", request("next", expected_revision=2, ttl_ms=1_000))
        self.assertEqual(2, next_claim["data"]["token"]["generation"])

    def test_checkpoint_ids_are_retained_and_never_overwritten(self):
        claim = self.claim()
        token = claim["data"]["token"]
        for number in (1, 2):
            self.ledger.execute("checkpoint", request(
                "save-" + str(number), token=token, expected_revision=number,
                checkpoint={"checkpoint_id": "cp-" + str(number), "summary": "Record " + str(number),
                            "next_action": "Continue"}))
        self.error("CHECKPOINT_CONFLICT", "checkpoint", request(
            "duplicate", token=token, expected_revision=3,
            checkpoint={"checkpoint_id": "cp-1", "summary": "Replacement", "next_action": "Discard"}))
        historical = self.ledger.execute("export", {"task_id": "task", "checkpoint_id": "cp-1"})
        self.assertEqual("Record 1", historical["data"]["checkpoint"]["declaration"]["summary"])
        self.assertEqual("cp-2", self.ledger.execute("export", {"task_id": "task"})["data"]["checkpoint"]["checkpoint_id"])

    def test_idempotent_receipt_is_historical_even_after_lease_revoked(self):
        self.create()
        payload = request("claim", expected_revision=0, ttl_ms=1_000)
        first = self.ledger.execute("claim", payload)
        self.ledger.execute("release", request(
            "release", token=first["data"]["token"], expected_revision=1))
        before = sha(self.database)
        replay = self.ledger.execute("claim", payload)
        self.assertEqual("REPLAYED", replay["code"])
        self.assertTrue(replay["historical_receipt"])
        self.assertFalse(replay["current_lease_validated"])
        self.assertEqual(first["data"], replay["data"])
        self.assertEqual("unowned", self.task()["lease_state"])
        self.assertEqual(before, sha(self.database))

    def test_idempotency_binds_payload_operation_and_task(self):
        self.create()
        self.error("IDEMPOTENCY_CONFLICT", "create", request("create", title="Different task title"))
        self.error("IDEMPOTENCY_CONFLICT", "create", request("create", task_id="other", title="Other"))
        self.error("IDEMPOTENCY_CONFLICT", "claim", request("create", expected_revision=0, ttl_ms=1_000))
        separate_actor = self.ledger.execute("create", request(
            "create", actor="second", task_id="other", title="Separate actor key space"))
        self.assertEqual(2, separate_actor["data"]["event_seq"])

    def test_key_order_is_irrelevant_but_omitted_optional_value_is_distinct(self):
        payload = request("create", title="Task")
        self.ledger.execute("create", payload)
        reverse = dict(reversed(list(payload.items())))
        self.assertEqual("REPLAYED", self.ledger.execute("create", reverse)["code"])
        self.error("IDEMPOTENCY_CONFLICT", "create", {**payload, "scope": []})

    def test_clock_rollback_status_and_replay_do_not_advance_watermark(self):
        self.create()
        self.now += 10
        payload = request("claim", expected_revision=0, ttl_ms=1_000)
        self.ledger.execute("claim", payload)
        before = sha(self.database)
        self.now -= 20
        status = self.ledger.execute("status")
        self.assertEqual("clock_unknown", status["clock"]["state"])
        self.assertEqual("clock_unknown", status["data"]["tasks"][0]["lease_state"])
        replay = self.ledger.execute("claim", payload)
        self.assertEqual(("REPLAYED", "clock_unknown", False),
                         (replay["code"], replay["clock"]["state"], replay["current_lease_validated"]))
        self.error("IDEMPOTENCY_CONFLICT", "claim", {**payload, "ttl_ms": 2_000})
        self.error("CLOCK_ROLLBACK", "create", request("new", task_id="new", title="Later"))
        self.assertEqual(before, sha(self.database))
        self.now += 100
        self.ledger.execute("status")
        self.assertEqual(before, sha(self.database), "read advanced successful-commit watermark")

    def test_status_and_event_cursor_pagination_are_bounded(self):
        for name in ("a", "b", "c"):
            self.ledger.execute("create", request(name, task_id=name, title=name))
        first = self.ledger.execute("status", {"limit": 2})
        self.assertEqual(["a", "b"], [r["task_id"] for r in first["data"]["tasks"]])
        self.assertEqual("b", first["data"]["next_after_task_id"])
        second = self.ledger.execute("status", {"after_task_id": "b", "limit": 2})
        self.assertEqual(["c"], [r["task_id"] for r in second["data"]["tasks"]])
        self.assertFalse(second["data"]["has_more"])
        events = self.ledger.execute("events", {"limit": 2})["data"]
        self.assertEqual(2, events["next_after_seq"])
        self.assertEqual([3], [r["seq"] for r in self.ledger.execute("events", {"after_seq": 2})["data"]["events"]])
        self.error("INVALID_INPUT", "status", {"limit": 101})
        self.error("INVALID_INPUT", "events", {"limit": 0})

    def test_export_metadata_does_not_open_referenced_evidence(self):
        claim = self.claim()
        canary = self.root / "private-canary.txt"
        canary.write_text("PRIVATE-CONTENT-MUST-NOT-BE-READ", encoding="utf-8")
        self.ledger.execute("checkpoint", request(
            "cp", token=claim["data"]["token"], expected_revision=1,
            checkpoint={"checkpoint_id": "cp", "summary": "Declared only", "next_action": "Inspect later",
                        "evidence_refs": [{"kind": "test", "ref": str(canary), "digest": "f" * 64}]}))
        before = sha(self.database)
        with patch("builtins.open", side_effect=AssertionError("unexpected referenced-file read")):
            exported = self.ledger.execute("export", {"task_id": "task"})
        self.assertEqual("caller_declared", exported["data"]["trust"])
        self.assertFalse(exported["data"]["referenced_files_read"])
        self.assertNotIn("PRIVATE-CONTENT-MUST-NOT-BE-READ", str(exported))
        self.assertEqual(before, sha(self.database))

    def test_input_and_output_mutation_do_not_change_persisted_record(self):
        payload = request("create", title="Task", scope=["src/one.py"])
        result = self.ledger.execute("create", payload)
        payload["scope"].append("src/two.py")
        result["data"]["task"]["metadata"]["scope"].clear()
        self.assertEqual(["src/one.py"], self.task()["metadata"]["scope"])

    def test_counter_overflow_is_explicit_and_never_wraps(self):
        self.create()
        with closing(sqlite3.connect(self.database, autocommit=True)) as connection:
            connection.execute("UPDATE tasks SET generation=?", (MAX_COUNTER,))
        self.error("COUNTER_EXHAUSTED", "claim", request("claim", expected_revision=0, ttl_ms=1_000))
        with closing(sqlite3.connect(self.database, autocommit=True)) as connection:
            connection.execute("UPDATE tasks SET generation=0, revision=?", (MAX_COUNTER,))
        self.error("COUNTER_EXHAUSTED", "claim", request(
            "claim", expected_revision=MAX_COUNTER, ttl_ms=1_000))

    def test_missing_tasks_and_unsupported_operations_are_fixed_errors(self):
        self.error("TASK_NOT_FOUND", "status", {"task_id": "missing"})
        self.error("TASK_NOT_FOUND", "export", {"task_id": "missing"})
        self.error("TASK_NOT_FOUND", "claim", request("claim", expected_revision=0, ttl_ms=1_000))
        self.error("INVALID_INPUT", "done", {})
        self.error("INVALID_INPUT", ["status"], {})

    def test_failed_receipt_insert_rolls_back_state_and_event(self):
        import agent_continuity.store as module
        original = module._connect

        class FailReceipt:
            def __init__(self, wrapped):
                self.wrapped = wrapped
            def __getattr__(self, name):
                return getattr(self.wrapped, name)
            def execute(self, sql, *args):
                if sql.startswith("INSERT INTO receipts"):
                    raise sqlite3.OperationalError("simulated receipt storage failure")
                return self.wrapped.execute(sql, *args)

        before = sha(self.database)
        with patch.object(module, "_connect", side_effect=lambda *args: FailReceipt(original(*args))):
            self.error("STORE_INCONSISTENT", "create", request("create", title="Never committed"))
        self.assertEqual(before, sha(self.database))
        self.assertEqual([], self.ledger.execute("status")["data"]["tasks"])
        self.assertEqual([], self.ledger.execute("events")["data"]["events"])
        self.assertEqual("OK", self.create()["code"])
