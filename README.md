# AgentContinuity

**Alpha coordination core for cooperating processes on one machine.** AgentContinuity records tasks, finite leases, fencing generations, immutable checkpoint declarations and retry receipts in one canonical SQLite database. It does not run agents or control their files.

Distribution: **tosundebug-agent-continuity 0.1.0a1**. Release tag: **v0.1.0-alpha.1**. Python 3.12 or newer is required by the implementation. There are no third-party runtime dependencies.

[Turkish guide](README.tr.md) · [API and CLI contract](docs/contract.md) · [Storage and recovery boundaries](docs/storage.md)

## What the core guarantees

A successful mutation commits the task state, event and idempotency receipt in one SQLite transaction. A claim gives one cooperating owner a larger generation. Owner writes require the matching store/task/generation/owner token, expected task revision, declared instruction digest and an unexpired lease.

A heartbeat increments the revision. A checkpoint records progress without reading the referenced files. Release preserves progress and revokes ownership. Expiry alone never finishes work. Explicit reclaim requires expiry, a reason, the observed latest checkpoint and an acknowledgement to preserve existing work.

Replaying the same actor/request key and identical payload returns a **historical receipt**. It does not renew ownership. Reusing the key with a different operation, task or payload returns IDEMPOTENCY_CONFLICT.

## Installation and first use

The alpha can be installed from its reviewed wheel or source archive:

~~~sh
python -m pip install ./tosundebug_agent_continuity-0.1.0a1-py3-none-any.whl
agent-continuity --version
agent-continuity --store ./example-ledger init
agent-continuity --store ./example-ledger create --input examples/create.json
agent-continuity --store ./example-ledger claim --input examples/claim.json
agent-continuity --store ./example-ledger status
~~~

Run these commands from the unpacked source directory to use the example JSON files. The example digest is a placeholder declaration; replace it with the instruction version your cooperating callers agree to acknowledge. The tool does not calculate or verify that digest against a file.

The store directory must not already exist when init runs. Subsequent operations open only an existing store. Input files are explicit UTF-8 JSON. Use --input - for standard input. Operations return one UTF-8 JSON document on stdout; --json is accepted but already the default. Help and version are the documented text exceptions.

~~~python
from agent_continuity import Ledger, initialize_store

initialize_store("python-example-ledger")
ledger = Ledger("python-example-ledger")
common = {"actor": "worker-one", "task_id": "example",
          "instruction_digest": "a" * 64}
ledger.execute("create", {**common, "request_id": "create-1",
                         "title": "Review declared work"})
owned = ledger.execute("claim", {**common, "request_id": "claim-1",
                                "expected_revision": 0, "ttl_ms": 30000})
ledger.execute("checkpoint", {
    **common, "request_id": "checkpoint-1", "expected_revision": 1,
    "token": owned["data"]["token"],
    "checkpoint": {"checkpoint_id": "checkpoint-1",
                   "summary": "Progress declared by the caller",
                   "next_action": "Arrange an independent review"}
})
print(ledger.execute("export", {"task_id": "example"}))
~~~

Always observe the returned revision before the next mutation. An intervening heartbeat can make an earlier checkpoint request stale. Handle ContinuityError.code in Python or the fixed JSON code and process exit code in the CLI.

| Exit | Meaning |
|---|---|
| 0 | Successful operation/read or explicitly historical replay |
| 1 | Coordination precondition failed, such as stale generation, expiry or revision conflict |
| 2 | Invalid input, incompatible store, storage/BUSY/clock error or unsupported operation |

## Trust and recovery limits

- **Fencing protects only writers that use this database protocol.** It cannot stop an old process from editing files or calling an API. An actor name and token are declarations, not authentication.
- Instruction/evidence references, digests, Git references, changed paths and preserved-work acknowledgements are **caller-declared metadata**. They do not establish that tests passed, files were inspected or a person approved work.
- Store UUID, canonical real path, actual file identity and exact schema are checked. Ordinary store copies, moves, file replacements and symbolic/reparse paths are rejected. This is not tamper resistance against someone with the same filesystem permissions.
- **Overwriting an old snapshot into the same inode/file identity, or rolling back the whole filesystem, is unsupported and may repeat counters without detection.** There is no restore, migration, repair or live database copy operation.
- A backward wall-clock observation rejects new mutations. Status and historical replay remain read-only and report clock_unknown. A forward jump can expire leases early. Reboot, suspend/resume and clock correction require callers to reassess ownership; no automatic agent restart or work recovery runs.
- Use a local filesystem that correctly implements SQLite locking and durability. Network/shared storage is unsupported. SQLite DELETE journaling and FULL synchronization are used; WAL is rejected.

The first slice has only planned, claimed and in_progress business states. It has no done/approval workflow, dependency scheduler, Git cleanup, MCP server, UI, camera, external command execution or real-agent controller.

## Validation status and development

Local alpha validation targets **Windows 11, Python 3.12.10, SQLite 3.49.1**. The checked-in CI matrix is a validation target for Linux/Windows and Python 3.12/3.15; its presence is not a support claim. Consult the actual run associated with a release before relying on a combination.

The test suite uses real SQLite stores, three independent races of 12 spawned processes, actual elapsed expiry, a killed uncommitted writer, a real held writer lock, canonical-store rejection cases and subprocess CLI consumers. Deterministic clock tests supplement those actual process tests.

~~~sh
python -m pip install .
python -m unittest discover -v
python -m pip install build==1.6.1 setuptools==84.2.1
python -m build --no-isolation
python scripts/package_smoke.py --wheel dist/tosundebug_agent_continuity-0.1.0a1-py3-none-any.whl --sdist dist/tosundebug_agent_continuity-0.1.0a1.tar.gz --backend-wheel /path/to/setuptools-84.2.1-py3-none-any.whl
~~~

The package smoke script creates independent temporary virtual environments, installs the artifacts offline and executes public API/CLI consumers outside the source tree. It does not publish anything. See [CONTRIBUTING.md](CONTRIBUTING.md) for the remaining constraints.
