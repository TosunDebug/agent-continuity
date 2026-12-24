# Storage, identity and recovery boundary

## One authority

A store is a newly created local directory containing ledger.sqlite3. SQLite creates transient rollback-journal files when needed; there is no second authoritative counter, anchor or sidecar. The store records a random UUID, canonical real directory path, actual database device/file identity, schema version, event sequence and successful-commit clock watermark.

Every call checks the supported application/version identifiers, exact table definitions and columns, DELETE journal mode, one valid metadata row, the recorded event sequence and physical identity. Unknown tables, triggers, altered columns, future versions, WAL stores and inconsistent metadata are rejected without repair.

The connection uses foreign_keys ON and synchronous FULL. Mutations acquire BEGIN IMMEDIATE and atomically commit state, event, checkpoint when applicable, receipt and watermark. No network request, file copy, external command or user interaction occurs inside that transaction. Failed work rolls back; a killed uncommitted writer is subject to SQLite's rollback recovery.

A store cannot be opened through a symbolic/reparse path; hardlinked database files are rejected. Ordinary copy, move and replacement to another path/file identity fail closed. Identity comparison is a local guard, not authentication or protection against someone editing the store with the same filesystem permissions.

## Unsupported restore and storage

**Writing an old snapshot into the same inode/file identity or rolling back the entire filesystem can restore older counters without being detected.** This alpha does not claim to detect that situation. The UUID/path/file-identity checks do not make a database backup a new safe authority.

There is no supported database move, backup/restore command, migration or automatic repair. Do not edit identity columns or disable checks to open a copy. Keep the original store for inspection and design a separate recovery procedure that quiesces writers, revokes external work and creates a new authority. No such procedure is automated by this release.

Use a local filesystem whose SQLite locking and durability behavior is reliable. Network shares, mapped remote storage, synchronization folders, replicated databases and live copies are unsupported. UNC paths are rejected on Windows; absence of a UNC spelling does not certify that a filesystem is local.

The file path and inode/device information are internal metadata. Normal operation replies do not publish that path. The database can contain caller-entered sensitive metadata; this release provides no encryption, access-control service or redaction of deliberately stored task content. Choose local permissions appropriate to that content.

## Clocks, crashes and external side effects

The lease clock is the local wall clock sampled after the write lock is acquired. A stored successful-commit watermark detects a backward observation relative to committed history. Status and receipt replay do not change it. When the clock is behind, current ownership is uncertain: reads report clock_unknown and new writes return CLOCK_ROLLBACK.

Wait for a trustworthy clock to catch up or make an explicit human recovery decision. There is no reset-clock flag. A forward jump can expire leases early. Reboot, suspend/resume and clock corrections do not prove that a prior process has stopped.

Fencing prevents stale writes only through this ledger's supported transaction protocol. It does not terminate the old process or undo edits/uploads/API calls. A current token is not an exactly-once guarantee for those effects. A historical receipt is even weaker: it reports what previously committed and explicitly declines to revalidate current ownership.

## Validation scope

The local evidence uses Windows 11 / Python 3.12.10 / SQLite 3.49.1. It includes real spawned-process contention, a killed uncommitted writer, actual BUSY lock contention, real elapsed expiry, directory junctions, hard links, moved/copied/replaced stores and bounded request cases. Deterministic clock tests make backward/equality boundaries repeatable.

The hosted matrix must run on the exact released source before broader platform combinations are claimed. Process termination tests establish that tested process-crash behavior; they are not power-loss tests, filesystem certification or fault-injection coverage of every storage failure.

References: [SQLite transactions](https://www.sqlite.org/lang_transaction.html), [SQLite atomic commit](https://www.sqlite.org/atomiccommit.html), [SQLite synchronous pragma](https://www.sqlite.org/pragma.html#pragma_synchronous), [Python sqlite3 transactions](https://docs.python.org/3/library/sqlite3.html#transaction-control). The runtime uses DELETE mode and rejects WAL; no WAL safety claim is made.
