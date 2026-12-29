"""Single-SQLite authority for cooperative local task ownership."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid

from .errors import ContinuityError
from .identity import DATABASE_NAME, canonical_directory, file_identity, path_key, verify_identity
from .schema import APPLICATION_ID, CREATE_SQL, SCHEMA_VERSION, verify_schema
from .validation import MAX_COUNTER, MUTATIONS, canonical, integer, store_id, validate_request


def utc_now_ms() -> int:
    """Sampled after acquiring the transaction; no CLI clock override exists."""
    return time.time_ns() // 1_000_000


def _clock(meta: dict, now: int) -> dict:
    return {"state": "clock_unknown" if now < meta["commit_watermark_ms"] else "ok",
            "observed_at_ms": now, "commit_watermark_ms": meta["commit_watermark_ms"]}


def _database_error(error: sqlite3.DatabaseError) -> ContinuityError:
    code = getattr(error, "sqlite_errorcode", 0) & 255
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return ContinuityError("BUSY")
    return ContinuityError("STORE_INCONSISTENT")


def _connect(database: Path, timeout_ms: int) -> sqlite3.Connection:
    connection = sqlite3.connect(database.as_uri() + "?mode=rw", uri=True,
                                 timeout=timeout_ms / 1_000, autocommit=True)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=FULL")
        return connection
    except BaseException:
        # Setup can fail before the caller receives the connection (for example,
        # on a malformed database). Close that handle on every failure path.
        connection.close()
        raise


def initialize_store(directory: str | Path, *, busy_timeout_ms: int = 5_000) -> dict:
    """Create one new store. Existing/partially initialized directories are preserved."""
    timeout = integer(busy_timeout_ms, 0, 30_000)
    target = canonical_directory(directory, must_exist=False)
    connection = None
    try:
        target.mkdir(mode=0o700)
        target = canonical_directory(target)
        database = target / DATABASE_NAME
        fd = os.open(database, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        device, inode = file_identity(database)
        connection = _connect(database, timeout)
        if connection.execute("PRAGMA journal_mode").fetchone()[0].lower() != "delete":
            raise ContinuityError("UNSUPPORTED_SCHEMA")
        connection.execute("BEGIN IMMEDIATE")
        for statement in CREATE_SQL.split(";"):
            if statement.strip():
                connection.execute(statement)
        identity = str(uuid.uuid4())
        now = integer(utc_now_ms())
        connection.execute(
            "INSERT INTO meta VALUES(1,?,?,?,?,?,?,?)",
            (SCHEMA_VERSION, identity, path_key(target), device, inode, 0, now))
        connection.execute("PRAGMA application_id=" + str(APPLICATION_ID))
        connection.execute("PRAGMA user_version=" + str(SCHEMA_VERSION))
        connection.execute("COMMIT")
        verify_schema(connection)
        return {"schema_version": 1, "ok": True, "code": "OK", "operation": "init",
                "data": {"store_id": identity, "format_version": SCHEMA_VERSION,
                         "journal_mode": "delete", "synchronous": "FULL"}}
    except FileExistsError:
        raise ContinuityError("STORE_EXISTS") from None
    except sqlite3.DatabaseError as error:
        raise _database_error(error) from None
    except OSError:
        raise ContinuityError("STORE_IO") from None
    finally:
        if connection is not None:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            connection.close()


def _load_meta(connection: sqlite3.Connection) -> dict:
    rows = connection.execute("SELECT * FROM meta").fetchall()
    if len(rows) != 1 or rows[0]["id"] != 1:
        raise ContinuityError("STORE_INCONSISTENT")
    meta = dict(rows[0])
    try:
        store_id(meta["store_id"])
        integer(meta["commit_seq"])
        integer(meta["commit_watermark_ms"])
        if meta["schema_version"] != SCHEMA_VERSION:
            raise ValueError("version")
        if not isinstance(meta["canonical_dir"], str) or not meta["canonical_dir"]:
            raise ValueError("path")
        for key in ("db_device", "db_inode"):
            if not isinstance(meta[key], str) or not meta[key].isdigit() or int(meta[key]) <= 0:
                raise ValueError("identity")
        maximum = connection.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]
        if maximum != meta["commit_seq"]:
            raise ValueError("event sequence")
    except (ContinuityError, ValueError, TypeError, OverflowError):
        raise ContinuityError("STORE_INCONSISTENT") from None
    return meta


def _task(row: sqlite3.Row | dict) -> dict:
    result = dict(row)
    result["metadata"] = json.loads(result.pop("metadata_json"))
    return result


def _token(meta: dict, task: dict) -> dict | None:
    if task["owner"] is None:
        return None
    return {"store_id": meta["store_id"], "task_id": task["task_id"],
            "generation": task["generation"], "owner": task["owner"]}


def _lease_state(task: dict, clock: dict) -> str:
    if task["owner"] is None:
        return "unowned"
    if clock["state"] == "clock_unknown":
        return "clock_unknown"
    return "expired" if clock["observed_at_ms"] >= task["expires_ms"] else "active"


class Ledger:
    """Each call opens its own connection. No persistent connection or background work."""

    def __init__(self, directory: str | Path, *, busy_timeout_ms: int = 5_000):
        self.directory = directory
        self.busy_timeout_ms = integer(busy_timeout_ms, 0, 30_000)

    def execute(self, operation: str, request: dict | None = None) -> dict:
        data = validate_request(operation, {} if request is None else request)
        directory = canonical_directory(self.directory)
        database = directory / DATABASE_NAME
        file_identity(database)
        connection = None
        try:
            connection = _connect(database, self.busy_timeout_ms)
            verify_schema(connection)
            # Reads also reserve the writer slot, but never alter rows or the clock
            # watermark. This gives one coherent snapshot of identity and state.
            connection.execute("BEGIN IMMEDIATE")
            meta = _load_meta(connection)
            verify_identity(directory, meta)
            now = integer(utc_now_ms())
            clock = _clock(meta, now)
            if operation not in MUTATIONS:
                result = self._read(connection, operation, data, meta, clock)
                connection.execute("ROLLBACK")
                return result
            fingerprint = hashlib.sha256(canonical(
                {"operation": operation, "request": data}).encode("utf-8")).hexdigest()
            previous = connection.execute(
                "SELECT fingerprint,result_json FROM receipts WHERE actor=? AND request_id=?",
                (data["actor"], data["request_id"])).fetchone()
            if previous is not None:
                if previous["fingerprint"] != fingerprint:
                    raise ContinuityError("IDEMPOTENCY_CONFLICT")
                result = json.loads(previous["result_json"])
                result.update(code="REPLAYED", historical_receipt=True,
                              current_lease_validated=False, clock=clock)
                connection.execute("ROLLBACK")
                return result
            if clock["state"] != "ok":
                raise ContinuityError("CLOCK_ROLLBACK")
            if meta["commit_seq"] >= MAX_COUNTER:
                raise ContinuityError("COUNTER_EXHAUSTED")
            after, before, lease_validated, checkpoint = self._mutate(
                connection, operation, data, meta, now)
            sequence = meta["commit_seq"] + 1
            connection.execute(
                "INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (sequence, operation, data["actor"], data["request_id"], data["task_id"],
                 now, None if before is None else before["revision"],
                 None if before is None else before["owner"],
                 None if before is None else before["generation"],
                 canonical(after), canonical(data)))
            if checkpoint is not None:
                connection.execute(
                    "INSERT INTO checkpoints VALUES(?,?,?,?,?,?,?,?)",
                    (data["task_id"], checkpoint["checkpoint_id"], sequence, data["actor"],
                     after["generation"], after["revision"], now, canonical(checkpoint)))
            committed_clock = {"state": "ok", "observed_at_ms": now,
                               "commit_watermark_ms": now}
            result = {"schema_version": 1, "ok": True, "code": "OK",
                      "operation": operation, "historical_receipt": False,
                      "current_lease_validated": lease_validated, "clock": committed_clock,
                      "data": {"event_seq": sequence, "task": after,
                               "token": _token(meta, after)}}
            connection.execute(
                "INSERT INTO receipts VALUES(?,?,?,?,?)",
                (data["actor"], data["request_id"], fingerprint, sequence, canonical(result)))
            connection.execute(
                "UPDATE meta SET commit_seq=?,commit_watermark_ms=? WHERE id=1", (sequence, now))
            connection.execute("COMMIT")
            return result
        except ContinuityError:
            raise
        except sqlite3.DatabaseError as error:
            raise _database_error(error) from None
        except (OSError, ValueError, UnicodeError, OverflowError):
            raise ContinuityError("STORE_IO") from None
        finally:
            if connection is not None:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                connection.close()

    @staticmethod
    def _mutate(connection: sqlite3.Connection, operation: str, data: dict,
                meta: dict, now: int) -> tuple[dict, dict | None, bool, dict | None]:
        row = connection.execute(
            "SELECT * FROM tasks WHERE task_id=?", (data["task_id"],)).fetchone()
        if operation == "create":
            if row is not None:
                raise ContinuityError("TASK_EXISTS")
            metadata = {key: data[key] for key in ("scope", "acceptance", "base_ref") if key in data}
            connection.execute(
                "INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?)",
                (data["task_id"], data["title"], data["instruction_digest"], "planned",
                 None, 0, 0, None, canonical(metadata), None))
            row = connection.execute(
                "SELECT * FROM tasks WHERE task_id=?", (data["task_id"],)).fetchone()
            return _task(row), None, False, None
        if row is None:
            raise ContinuityError("TASK_NOT_FOUND")
        before = _task(row)
        if operation in ("heartbeat", "checkpoint", "release", "handoff"):
            supplied = data["token"]
            if (supplied["store_id"] != meta["store_id"]
                    or supplied["task_id"] != before["task_id"]
                    or supplied["generation"] != before["generation"]):
                raise ContinuityError("STALE_TOKEN")
            if supplied["owner"] != data["actor"] or before["owner"] != data["actor"]:
                raise ContinuityError("OWNER_MISMATCH")
            if now >= before["expires_ms"]:
                raise ContinuityError("LEASE_EXPIRED")
        if data["instruction_digest"] != before["instruction_digest"]:
            raise ContinuityError("INSTRUCTION_MISMATCH")
        if data["expected_revision"] != before["revision"]:
            raise ContinuityError("REVISION_CONFLICT")
        if before["revision"] >= MAX_COUNTER:
            raise ContinuityError("COUNTER_EXHAUSTED")
        after = {**before}
        checkpoint = None
        if operation in ("claim", "reclaim", "handoff"):
            if operation == "claim" and before["owner"] is not None:
                raise ContinuityError("LEASE_EXPIRED" if now >= before["expires_ms"] else "LEASE_ACTIVE")
            if operation == "reclaim":
                if before["owner"] is None:
                    raise ContinuityError("NO_LEASE")
                if now < before["expires_ms"]:
                    raise ContinuityError("LEASE_ACTIVE")
                if not data["preserve_work"]:
                    raise ContinuityError("RECLAIM_ACK_REQUIRED")
            if operation in ("reclaim", "handoff") and data["observed_checkpoint"] != before["checkpoint_id"]:
                raise ContinuityError("CHECKPOINT_CHANGED")
            if before["generation"] >= MAX_COUNTER or now > MAX_COUNTER - data["ttl_ms"]:
                raise ContinuityError("COUNTER_EXHAUSTED")
            after.update(owner=data["next_owner"] if operation == "handoff" else data["actor"],
                         generation=before["generation"] + 1,
                         expires_ms=now + data["ttl_ms"])
            if before["state"] == "planned":
                after["state"] = "claimed"
        elif operation == "heartbeat":
            if now > MAX_COUNTER - data["ttl_ms"]:
                raise ContinuityError("COUNTER_EXHAUSTED")
            after["expires_ms"] = max(before["expires_ms"], now + data["ttl_ms"])
        elif operation == "release":
            after.update(owner=None, expires_ms=None)
        elif operation == "checkpoint":
            checkpoint = data["checkpoint"]
            exists = connection.execute(
                "SELECT 1 FROM checkpoints WHERE task_id=? AND checkpoint_id=?",
                (data["task_id"], checkpoint["checkpoint_id"])).fetchone()
            if exists:
                raise ContinuityError("CHECKPOINT_CONFLICT")
            after.update(state="in_progress", checkpoint_id=checkpoint["checkpoint_id"])
        after["revision"] += 1
        connection.execute(
            "UPDATE tasks SET state=?,owner=?,generation=?,revision=?,expires_ms=?,checkpoint_id=? "
            "WHERE task_id=?",
            (after["state"], after["owner"], after["generation"], after["revision"],
             after["expires_ms"], after["checkpoint_id"], data["task_id"]))
        return after, before, after["owner"] is not None, checkpoint

    @staticmethod
    def _read(connection: sqlite3.Connection, operation: str, data: dict,
              meta: dict, clock: dict) -> dict:
        result = {"schema_version": 1, "ok": True, "code": "OK", "operation": operation,
                  "historical_receipt": False, "current_lease_validated": False,
                  "store_id": meta["store_id"], "commit_seq": meta["commit_seq"], "clock": clock}
        if operation == "status":
            if "task_id" in data:
                rows = connection.execute(
                    "SELECT * FROM tasks WHERE task_id=?", (data["task_id"],)).fetchall()
                if not rows:
                    raise ContinuityError("TASK_NOT_FOUND")
                more = False
            else:
                limit = data.get("limit", 50)
                query = "SELECT * FROM tasks WHERE task_id>?"
                parameters = [data.get("after_task_id", "")]
                for field in ("owner", "state"):
                    if field in data:
                        query += f" AND {field}=?"
                        parameters.append(data[field])
                if "lease_state" in data:
                    lease_state = data["lease_state"]
                    if lease_state == "unowned":
                        query += " AND owner IS NULL"
                    elif lease_state == "clock_unknown":
                        query += " AND owner IS NOT NULL" if clock["state"] == "clock_unknown" else " AND 0"
                    elif clock["state"] == "clock_unknown":
                        query += " AND 0"
                    else:
                        query += " AND owner IS NOT NULL AND expires_ms " + ("<=" if lease_state == "expired" else ">") + " ?"
                        parameters.append(clock["observed_at_ms"])
                rows = connection.execute(query + " ORDER BY task_id LIMIT ?",
                                          (*parameters, limit + 1)).fetchall()
                more = len(rows) > limit
                rows = rows[:limit]
            tasks = [_task(row) for row in rows]
            for task in tasks:
                task["lease_state"] = _lease_state(task, clock)
            result["data"] = {"tasks": tasks, "has_more": more,
                              "next_after_task_id": tasks[-1]["task_id"] if more else None}
        elif operation == "events":
            query = "SELECT * FROM events WHERE seq>?"
            parameters = [data.get("after_seq", 0)]
            if "task_id" in data:
                query += " AND task_id=?"
                parameters.append(data["task_id"])
            limit = data.get("limit", 50)
            rows = connection.execute(query + " ORDER BY seq LIMIT ?", (*parameters, limit + 1)).fetchall()
            more = len(rows) > limit
            events = []
            for row in rows[:limit]:
                event = dict(row)
                event["after"] = json.loads(event.pop("after_json"))
                event["request"] = json.loads(event.pop("payload_json"))
                events.append(event)
            result["data"] = {"events": events, "has_more": more,
                              "next_after_seq": events[-1]["seq"] if more else None}
        else:
            row = connection.execute(
                "SELECT * FROM tasks WHERE task_id=?", (data["task_id"],)).fetchone()
            if row is None:
                raise ContinuityError("TASK_NOT_FOUND")
            task = _task(row)
            identifier = data.get("checkpoint_id", task["checkpoint_id"])
            checkpoint = None
            if identifier is not None:
                record = connection.execute(
                    "SELECT * FROM checkpoints WHERE task_id=? AND checkpoint_id=?",
                    (data["task_id"], identifier)).fetchone()
                if record is None:
                    raise ContinuityError("CHECKPOINT_CHANGED")
                checkpoint = dict(record)
                checkpoint["declaration"] = json.loads(checkpoint.pop("data_json"))
            task["lease_state"] = _lease_state(task, clock)
            result["data"] = {"kind": "checkpoint_export", "trust": "caller_declared",
                              "task": task, "checkpoint": checkpoint,
                              "referenced_files_read": False}
        return result
