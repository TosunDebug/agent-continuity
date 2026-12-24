"""Version-one schema. No implicit migration or schema repair."""
from __future__ import annotations
import sqlite3
from .errors import ContinuityError

SCHEMA_VERSION = 1
APPLICATION_ID = 0x41474354
CREATE_SQL = """
CREATE TABLE meta (
 id INTEGER PRIMARY KEY CHECK(id=1),
 schema_version INTEGER NOT NULL CHECK(schema_version=1),
 store_id TEXT NOT NULL,
 canonical_dir TEXT NOT NULL,
 db_device TEXT NOT NULL,
 db_inode TEXT NOT NULL,
 commit_seq INTEGER NOT NULL CHECK(commit_seq>=0),
 commit_watermark_ms INTEGER NOT NULL CHECK(commit_watermark_ms>=0)
);
CREATE TABLE tasks (
 task_id TEXT PRIMARY KEY,
 title TEXT NOT NULL,
 instruction_digest TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('planned','claimed','in_progress')),
 owner TEXT,
 generation INTEGER NOT NULL CHECK(generation>=0),
 revision INTEGER NOT NULL CHECK(revision>=0),
 expires_ms INTEGER,
 metadata_json TEXT NOT NULL,
 checkpoint_id TEXT,
 CHECK((owner IS NULL AND expires_ms IS NULL) OR
       (owner IS NOT NULL AND expires_ms IS NOT NULL))
);
CREATE TABLE checkpoints (
 task_id TEXT NOT NULL REFERENCES tasks(task_id),
 checkpoint_id TEXT NOT NULL,
 event_seq INTEGER NOT NULL,
 actor TEXT NOT NULL,
 generation INTEGER NOT NULL,
 task_revision INTEGER NOT NULL,
 committed_at_ms INTEGER NOT NULL,
 data_json TEXT NOT NULL,
 PRIMARY KEY(task_id,checkpoint_id)
);
CREATE TABLE events (
 seq INTEGER PRIMARY KEY,
 operation TEXT NOT NULL,
 actor TEXT NOT NULL,
 request_id TEXT NOT NULL,
 task_id TEXT NOT NULL REFERENCES tasks(task_id),
 committed_at_ms INTEGER NOT NULL,
 before_revision INTEGER,
 before_owner TEXT,
 before_generation INTEGER,
 after_json TEXT NOT NULL,
 payload_json TEXT NOT NULL
);
CREATE TABLE receipts (
 actor TEXT NOT NULL,
 request_id TEXT NOT NULL,
 fingerprint TEXT NOT NULL,
 event_seq INTEGER NOT NULL REFERENCES events(seq),
 result_json TEXT NOT NULL,
 PRIMARY KEY(actor,request_id)
);
"""
COLUMNS = {
    "meta": ("id", "schema_version", "store_id", "canonical_dir", "db_device",
             "db_inode", "commit_seq", "commit_watermark_ms"),
    "tasks": ("task_id", "title", "instruction_digest", "state", "owner",
              "generation", "revision", "expires_ms", "metadata_json", "checkpoint_id"),
    "checkpoints": ("task_id", "checkpoint_id", "event_seq", "actor", "generation",
                    "task_revision", "committed_at_ms", "data_json"),
    "events": ("seq", "operation", "actor", "request_id", "task_id", "committed_at_ms",
               "before_revision", "before_owner", "before_generation", "after_json", "payload_json"),
    "receipts": ("actor", "request_id", "fingerprint", "event_seq", "result_json"),
}


def verify_schema(connection: sqlite3.Connection) -> None:
    if (connection.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
            or connection.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION):
        raise ContinuityError("UNSUPPORTED_SCHEMA")
    objects = connection.execute(
        "SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall()
    expected = {statement.strip().split()[2]: " ".join(statement.split())
                for statement in CREATE_SQL.split(";") if statement.strip()}
    actual = {row[1]: " ".join((row[2] or "").split()) for row in objects}
    if (actual != expected or any(row[0] != "table" for row in objects)
            or len(objects) != len(expected)):
        raise ContinuityError("UNSUPPORTED_SCHEMA")
    for name, columns in COLUMNS.items():
        actual = tuple(row[1] for row in connection.execute("PRAGMA table_info(" + name + ")"))
        if actual != columns:
            raise ContinuityError("UNSUPPORTED_SCHEMA")
    if connection.execute("PRAGMA journal_mode").fetchone()[0].lower() != "delete":
        raise ContinuityError("UNSUPPORTED_SCHEMA")
