# AgentContinuity

[![CI](https://github.com/TosunDebug/agent-continuity/actions/workflows/ci.yml/badge.svg)](https://github.com/TosunDebug/agent-continuity/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Stop a second cooperating worker from taking a task that another one already holds. After [the first-use steps](#installation-and-first-use), within the 30-second example lease:

```text
# worker-one holds the lease. claim-worker-two.json is examples/claim.json with
# "actor": "worker-two", "request_id": "claim-3", "expected_revision": 1
$ agent-continuity --store ./example-ledger claim --input claim-worker-two.json
{"code":"LEASE_ACTIVE","message":"The task already has an active lease.","ok":false,"schema_version":1}
```

**Alpha coordination core for cooperating processes on one machine.** AgentContinuity records tasks, finite leases, fencing generations, immutable checkpoint declarations and retry receipts in one canonical SQLite database. It does not run agents or control their files.

Distribution: **tosundebug-agent-continuity**. Python 3.12 or newer is required. There are no third-party runtime dependencies.

The install commands below use the published v0.1.0-alpha.3 tag.

[Turkish guide](README.tr.md) · [API and CLI contract](docs/contract.md) · [Storage and recovery boundaries](docs/storage.md)

## What the core guarantees

A successful mutation commits the task state, event and idempotency receipt in one SQLite transaction. A claim gives one cooperating owner a larger generation. Owner writes require the matching store/task/generation/owner token, expected task revision, declared instruction digest and an unexpired lease.

A heartbeat increments the revision. A checkpoint records progress without reading the referenced files. Release preserves progress and revokes ownership. Expiry alone never finishes work. Explicit reclaim requires expiry, a reason, the observed latest checkpoint and an acknowledgement to preserve existing work.

Replaying the same actor/request key and identical payload returns a **historical receipt**. It does not renew ownership. Reusing the key with a different operation, task or payload returns IDEMPOTENCY_CONFLICT.

## Installation and first use

The package is not on PyPI, and the GitHub release has no wheel attached. Install the tagged source with pip and Git (a virtual environment is recommended):

~~~sh
python -m pip install "git+https://github.com/TosunDebug/agent-continuity@v0.1.0-alpha.3"
git clone --depth 1 --branch v0.1.0-alpha.3 https://github.com/TosunDebug/agent-continuity.git
cd agent-continuity
agent-continuity --version
agent-continuity --store ./example-ledger init
agent-continuity --store ./example-ledger create --input examples/create.json
agent-continuity --store ./example-ledger claim --input examples/claim.json
agent-continuity --store ./example-ledger status
~~~

The clone is only needed for the example JSON files. The example digest is a placeholder declaration; replace it with the instruction version your cooperating callers agree to acknowledge. The tool does not calculate or verify that digest against a file.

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

## Hand off an active task

From a checkout that includes 0.1.0a3, use `handoff` while the current owner's lease is active. Continuing the Python example in the same process, the owner transfers the task and its checkpoint directly to `worker-two`:

~~~python
current = ledger.execute("status", {"task_id": "example"})["data"]["tasks"][0]
handoff_request = {
    **common, "request_id": "handoff-1", "expected_revision": current["revision"],
    "token": owned["data"]["token"], "next_owner": "worker-two",
    "observed_checkpoint": current["checkpoint_id"], "ttl_ms": 30000,
}
result = ledger.execute("handoff", handoff_request)
print(result["data"]["token"])
~~~

The CLI accepts the same request as UTF-8 JSON using `agent-continuity --store ./python-example-ledger handoff --input handoff.json`. Choose the recipient and review the current checkpoint before transferring. Share the returned token with that cooperating recipient, who can then use it with the new revision. The previous owner's token is immediately stale.

In 0.1.0a2, find expired leases through the Python API:

~~~python
from agent_continuity import Ledger
ledger = Ledger("./example-ledger")
expired = ledger.execute("status", {"owner": "worker-one", "state": "claimed",
                                    "lease_state": "expired", "limit": 50})
print(expired["data"])
~~~

The equivalent CLI accepts JSON on standard input:

~~~sh
python -c "import json; print(json.dumps({'lease_state':'expired','limit':50}))" | agent-continuity --store ./example-ledger status --input -
~~~

The exact owner, state and lease_state filters are optional and apply before cursor pagination. Lease states are unowned, active, expired and clock_unknown. Each read uses a single observed clock, with expiry inclusive at its deadline. A clock rollback makes owned leases clock_unknown and unowned tasks remain unowned. Owner is a declaration and does not establish an active lease. Across separate pages time and task state can change; results are not a snapshot across calls.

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
python scripts/package_smoke.py --wheel dist/tosundebug_agent_continuity-0.1.0a3-py3-none-any.whl --sdist dist/tosundebug_agent_continuity-0.1.0a3.tar.gz --backend-wheel /path/to/setuptools-84.2.1-py3-none-any.whl
~~~

The package smoke script creates independent temporary virtual environments, installs the artifacts offline and executes public API/CLI consumers outside the source tree. It does not publish anything. See [CONTRIBUTING.md](CONTRIBUTING.md) for the remaining constraints.

## Paid companion

[Handoff Timeline](https://tools.webboss.com.tr/tools/handoff-timeline) is a separate paid product. See which files and lines your branches and git worktrees will collide on, and the order to merge them. Sales are not open yet. This repository stays free under the MIT license.
