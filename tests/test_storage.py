from contextlib import closing
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess

from agent_continuity import ContinuityError, Ledger, initialize_store
from tests.support import StoreCase, request, sha


class StorageTests(StoreCase):
    def rejected_store(self, path, code):
        database = path / "ledger.sqlite3"
        before = sha(database)
        with self.assertRaises(ContinuityError) as caught:
            Ledger(path).execute("status")
        self.assertEqual(code, caught.exception.code)
        self.assertEqual(before, sha(database))

    def test_copied_store_does_not_create_a_second_fencing_authority(self):
        self.claim()
        duplicate = self.root / "copy"
        shutil.copytree(self.path, duplicate)
        original = sha(self.database)
        self.rejected_store(duplicate, "STORE_IDENTITY_MISMATCH")
        self.assertEqual(original, sha(self.database))

    def test_moved_store_requires_explicit_future_recovery_design(self):
        moved = self.root / "moved"
        self.path.rename(moved)
        self.rejected_store(moved, "STORE_IDENTITY_MISMATCH")

    def test_replacement_file_at_same_path_is_rejected(self):
        replacement = self.root / "replacement.sqlite3"
        shutil.copy2(self.database, replacement)
        old_identity = os.stat(self.database).st_ino
        os.replace(replacement, self.database)
        self.assertNotEqual(old_identity, os.stat(self.database).st_ino)
        self.rejected_store(self.path, "STORE_IDENTITY_MISMATCH")

    def test_hardlinked_database_is_rejected_on_both_paths(self):
        link = self.root / "hardlink.sqlite3"
        os.link(self.database, link)
        self.assertEqual(2, os.stat(self.database).st_nlink)
        self.rejected_store(self.path, "UNSUPPORTED_PATH")
        link.unlink()
        self.assertEqual("OK", self.ledger.execute("status")["code"])

    def test_symlink_or_windows_junction_directory_is_rejected(self):
        link = self.root / "directory-link"
        if os.name == "nt":
            result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(self.path)],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(0, result.returncode, repr(result.stderr))
        else:
            link.symlink_to(self.path, target_is_directory=True)
        with self.assertRaises(ContinuityError) as caught:
            Ledger(link).execute("status")
        self.assertEqual("UNSUPPORTED_PATH", caught.exception.code)
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()

    def test_unknown_version_and_application_id_fail_without_repair(self):
        for pragma, value in [("user_version", 99), ("application_id", 123)]:
            with self.subTest(pragma=pragma):
                fresh = self.root / pragma
                initialize_store(fresh)
                with closing(sqlite3.connect(fresh / "ledger.sqlite3", autocommit=True)) as connection:
                    connection.execute("PRAGMA " + pragma + "=" + str(value))
                self.rejected_store(fresh, "UNSUPPORTED_SCHEMA")

    def test_altered_schema_extra_table_trigger_and_column_are_rejected(self):
        statements = [
            "CREATE TABLE extra (value TEXT)",
            "CREATE TRIGGER mutate AFTER INSERT ON tasks BEGIN DELETE FROM tasks; END",
            "ALTER TABLE tasks ADD COLUMN unknown TEXT",
        ]
        for number, statement in enumerate(statements):
            with self.subTest(statement=statement):
                fresh = self.root / ("schema-" + str(number))
                initialize_store(fresh)
                with closing(sqlite3.connect(fresh / "ledger.sqlite3", autocommit=True)) as connection:
                    connection.execute(statement)
                self.rejected_store(fresh, "UNSUPPORTED_SCHEMA")

    def test_wal_store_is_not_silently_reconfigured(self):
        with closing(sqlite3.connect(self.database, autocommit=True)) as connection:
            self.assertEqual("wal", connection.execute("PRAGMA journal_mode=WAL").fetchone()[0])
        self.rejected_store(self.path, "UNSUPPORTED_SCHEMA")
        with closing(sqlite3.connect(self.database, autocommit=True)) as connection:
            self.assertEqual("wal", connection.execute("PRAGMA journal_mode").fetchone()[0])

    def test_missing_partial_or_malformed_store_is_never_initialized_implicitly(self):
        missing = self.root / "missing"
        with self.assertRaises(ContinuityError) as caught:
            Ledger(missing).execute("status")
        self.assertEqual("STORE_NOT_FOUND", caught.exception.code)
        self.assertFalse(missing.exists())
        partial = self.root / "partial"
        partial.mkdir()
        with self.assertRaises(ContinuityError) as caught:
            Ledger(partial).execute("status")
        self.assertEqual("STORE_INCONSISTENT", caught.exception.code)
        self.assertEqual([], list(partial.iterdir()))
        broken = self.root / "broken"
        broken.mkdir()
        (broken / "ledger.sqlite3").write_bytes(b"This is not a database.")
        self.rejected_store(broken, "STORE_INCONSISTENT")

    def test_invalid_store_uuid_and_event_sequence_fail_closed(self):
        self.create()
        with closing(sqlite3.connect(self.database, autocommit=True)) as connection:
            connection.execute("UPDATE meta SET store_id='invalid'")
        self.rejected_store(self.path, "STORE_INCONSISTENT")
        with closing(sqlite3.connect(self.database, autocommit=True)) as connection:
            connection.execute("UPDATE meta SET store_id=?,commit_seq=77", (self.initial["data"]["store_id"],))
        self.rejected_store(self.path, "STORE_INCONSISTENT")
