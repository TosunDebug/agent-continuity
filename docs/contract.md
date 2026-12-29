# Version-one API and CLI contract

## Entry points and representation

Python exports initialize_store(directory, busy_timeout_ms=5000), Ledger(directory, busy_timeout_ms=5000), ContinuityError and __version__. Each Ledger.execute(operation, request) opens and closes its own connection. It performs no background work and does not cache ownership.

The CLI is agent-continuity --store DIRECTORY [--busy-timeout-ms N] [--json] OPERATION [--input FILE]. The same commands are available as python -m agent_continuity. Operation output is one UTF-8 JSON document followed by a newline, encoded independently of the Windows console code page. --help and --version are text exceptions. The default busy timeout is finite: 5,000 ms; accepted override bounds are 0 through 30,000 ms.

Input is an exact JSON object. Unknown keys, duplicate JSON keys, nonfinite numbers, booleans in integer fields, invalid UTF-8 and unsupported operations are rejected. Raw CLI input and the canonical Python request are each bounded to 65,536 bytes. JSON nesting is bounded to 16 levels. A CLI reply is bounded to 8 MiB; reduce the page limit if a large event page exceeds it.

Identifiers are 1–64 ASCII characters: first alphanumeric, then alphanumeric, underscore, dot or hyphen. A declared digest is exactly 64 lowercase hexadecimal characters. It is an equality label, not evidence that a file was hashed by this tool. Text fields reject control characters, surrogate code points and empty/whitespace-only values. Text lengths below are Unicode character counts, with the overall byte limit still enforced.

## Mutation fields

Every mutation contains actor, request_id, task_id and instruction_digest. actor is a caller assertion. request_id is unique within that actor's store-wide namespace, including across tasks and operations.

| Operation | Additional required fields | Optional fields |
|---|---|---|
| create | title | scope, acceptance, base_ref |
| claim | expected_revision, ttl_ms | None |
| heartbeat | expected_revision, token, ttl_ms | None |
| checkpoint | expected_revision, token, checkpoint | None |
| release | expected_revision, token | None |
| reclaim | expected_revision, ttl_ms, reason, observed_checkpoint, preserve_work | None |
| handoff | expected_revision, token, next_owner, ttl_ms, observed_checkpoint | None |

title is at most 200 characters. scope is up to 128 unique relative POSIX-style metadata paths, each at most 256 characters; absolute paths, drive/colon syntax, backslashes, empty segments and dot/dot-dot segments are rejected. These paths are not resolved or opened. acceptance is up to 16 distinct strings of at most 512 characters. base_ref is at most 128 characters.

ttl_ms is an integer from 1,000 through 3,600,000. expected_revision and persistent counters fit signed 64-bit nonnegative integers. Generation exhaustion is rejected instead of wrapping.

A token is an exact object containing store_id, task_id, generation and owner. store_id is a canonical UUID string; generation is positive. The token contains no secret. Owner writes require all token fields, actor, expected revision, instruction digest and active expiry to match inside the transaction.

A checkpoint object requires checkpoint_id, summary and next_action. summary and next_action are each at most 1,000 characters. Optional fields:

| Field | Limit and meaning |
|---|---|
| head_ref | Declared reference, 128 characters |
| diff_ref | Declared reference, 512 characters |
| changed_paths | Up to 128 unique relative metadata paths, 256 characters each |
| evidence_refs | Up to 32 objects containing kind and ref; optional digest |
| risks | Up to 16 distinct strings, 512 characters each |

An evidence kind is test, diff, review or note. ref is at most 512 characters and may be a descriptive reference. References and digests are returned as declared; no referenced file, URL or repository is accessed. There is no verified/passed/human_approved field.

reclaim.reason is a nonempty string of at most 1,000 characters. observed_checkpoint must equal the latest checkpoint ID, or null if none exists. preserve_work must be the JSON boolean true. This records an acknowledgement; it does not verify filesystem preservation.

## State, revisions and ownership

create initializes planned, revision 0, generation 0 and no owner. First claim sets claimed, increments revision and generation, and establishes expiry. A checkpoint sets in_progress and increments revision. Heartbeat increments revision and extends expiry to the greater of existing expiry and now + ttl_ms, so it never shortens a lease.

release requires a still-active current lease. It clears owner/expiry, increments revision and preserves business state/checkpoints. It does not increase generation, but old owner writes are immediately rejected; a later claim increments generation. A claim on previously in_progress work retains that state.

Lease validity is strict: now < expires_ms. Equality is expired. Expiry alone changes no stored business state. Ordinary claim cannot evict an expired recorded owner; reclaim is required. An expired former owner also needs a new reclaim generation before normal release.

reclaim increments generation and revision and preserves business progress. Its event records the previous owner/generation and the supplied reason/acknowledgement. A heartbeat or checkpoint between observation and reclaim invalidates the earlier revision. There is no force takeover flag.

handoff requires the current owner's unexpired token, instruction digest and expected revision. next_owner is a different actor identifier. observed_checkpoint must equal the latest checkpoint identifier, or null when no checkpoint exists. The new expiry is the transaction's observed time plus ttl_ms. Handoff advances generation and revision once, preserves the state and checkpoint, and records the before and after owners in the same commit. It returns the recipient's token. The old token becomes stale immediately. Recipient identity is a cooperating caller declaration. Share the result with the intended recipient through your existing local coordination channel.

No operation accepts an actor-supplied clock. The transaction samples UTC milliseconds after BEGIN IMMEDIATE acquires the writer slot. A successful new mutation advances the successful-commit watermark to that sample. The stored committed_at_ms field denotes this accepted operation sample, not a hardware measurement of the exact disk-commit completion instant.

## Idempotency and result meaning

The receipt key is (actor, request_id). Its fingerprint binds the exact validated operation and request. JSON property order and whitespace do not matter. Omitting an optional field differs from explicitly supplying an empty value. Changed payloads produce IDEMPOTENCY_CONFLICT.

An identical retry returns the original data with code REPLAYED, historical_receipt true and current_lease_validated false. This remains true if the old token is now revoked, expired or belongs to a previous generation. The response clock describes the current read, while data remains the historical receipt.

A new successful claim/reclaim/handoff/heartbeat/checkpoint reports current_lease_validated true for the transaction's accepted lease. This never guarantees future external work. create/release/read/replay report false. A replay is not authorization to act; read current status and follow the token/revision/expiry protocol for a new mutation.

New mutations are rejected with CLOCK_ROLLBACK when the sampled clock is behind the commit watermark. An identical historical replay is allowed before that clock gate and reports clock_unknown; a conflicting retry remains IDEMPOTENCY_CONFLICT. Read-only status, events, export and replay never advance the watermark.

## Reads and pagination

status accepts either task_id or a list cursor after_task_id and limit. The list optionally accepts exact owner, state and lease_state filters. Supported states are planned, claimed and in_progress. Lease states are unowned, active, expired and clock_unknown. The filter and returned lease_state use the same transaction's sampled clock, with expiry inclusive at the deadline. During clock_unknown, owned tasks are clock_unknown and unowned tasks stay unowned. Filters apply before cursor pagination, and owner is a declared actor, not proof of an active lease. A task_id cannot be combined with list filters. Default limit is 50, maximum 100. Tasks are sorted by task_id; has_more and next_after_task_id support bounded iteration. Separate pages are separate reads, so concurrent writes or clock changes can change the result set. A named missing task is TASK_NOT_FOUND.

events accepts optional task_id, after_seq and limit, ordered by the global sequence. Default after_seq is 0; default/maximum limit is 50/100. has_more and next_after_seq identify the next page. Each event contains operation, caller/request/task, before_revision/owner/generation, operation time, after state and the caller request. No API edits or deletes prior events/checkpoints/receipts.

export requires task_id and optionally checkpoint_id. Without the latter it selects the latest checkpoint. The reply includes the current task and the selected historical checkpoint, which may refer to an older task revision. Missing requested checkpoint is CHECKPOINT_CHANGED. The reply says trust: caller_declared and referenced_files_read: false. It creates no files.

Read calls acquire a short BEGIN IMMEDIATE reservation to check identity and state coherently, then roll back without writing rows. They can return BUSY if another process holds the writer slot. They are read-only with respect to store contents/watermark; they still require a normal writable local SQLite store.

## Fixed failure codes

| Exit | Codes |
|---|---|
| 1 | TASK_EXISTS, TASK_NOT_FOUND, REVISION_CONFLICT, INSTRUCTION_MISMATCH, STALE_TOKEN, OWNER_MISMATCH, LEASE_ACTIVE, LEASE_EXPIRED, NO_LEASE, RECLAIM_ACK_REQUIRED, CHECKPOINT_CONFLICT, CHECKPOINT_CHANGED, IDEMPOTENCY_CONFLICT |
| 2 | INVALID_INPUT, INVALID_JSON, INPUT_TOO_LARGE, OUTPUT_TOO_LARGE, STORE_EXISTS, STORE_NOT_FOUND, UNSUPPORTED_PATH, STORE_IDENTITY_MISMATCH, STORE_INCONSISTENT, UNSUPPORTED_SCHEMA, STORE_IO, BUSY, CLOCK_ROLLBACK, COUNTER_EXHAUSTED, INTERNAL_ERROR, CANCELLED |

Failure envelopes contain schema_version: 1, ok: false, a fixed code and a fixed message. They do not echo input values, paths, SQL or environment data. A closed output pipe may terminate with exit 2 without a deliverable document.

There is no promise of one universal precedence among every simultaneously invalid field. Malformed requests are rejected before opening storage. Exact historical receipt/conflict lookup precedes the new-mutation clock check. Owner token/actor/expiry checks precede instruction/revision checks for owner writes. Consumers must use the specific result and re-observe state rather than assuming a failed request partially succeeded.
