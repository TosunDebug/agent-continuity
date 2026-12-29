"""Offline clean consumers of reviewed wheel/sdist artifacts, outside the checkout."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import venv
import zipfile

API_PROBE = r'''
import importlib.metadata, json, sys
from pathlib import Path
import agent_continuity
from agent_continuity import Ledger, initialize_store
module=Path(agent_continuity.__file__).resolve()
assert module.is_relative_to(Path(sys.prefix).resolve()), "checkout import"
meta=importlib.metadata.metadata("tosundebug-agent-continuity")
assert meta["Name"]=="tosundebug-agent-continuity" and meta["Version"]=="0.1.0a3"
assert not meta.get_all("Requires-Dist"), "unexpected runtime dependency"
expected=json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
import hashlib
actual={}
for relative,digest in expected.items():
    p=module.parent/relative
    actual[relative]=hashlib.sha256(p.read_bytes()).hexdigest()
assert actual==expected, "installed module differs from artifact"
initialize_store("api-ledger")
ledger=Ledger("api-ledger")
common={"actor":"api-user","task_id":"api-task","instruction_digest":"a"*64}
created=ledger.execute("create",{**common,"request_id":"create","title":"API consumer"})
owned=ledger.execute("claim",{**common,"request_id":"claim","expected_revision":0,"ttl_ms":30000})
cp={"checkpoint_id":"cp","summary":"Declared consumer checkpoint","next_action":"Review"}
ledger.execute("checkpoint",{**common,"request_id":"cp","expected_revision":1,
                            "token":owned["data"]["token"],"checkpoint":cp})
transferred=ledger.execute("handoff",{**common,"request_id":"handoff","expected_revision":2,
                                      "token":owned["data"]["token"],"next_owner":"api-recipient",
                                      "observed_checkpoint":"cp","ttl_ms":30000})
assert transferred["data"]["task"]["owner"]=="api-recipient"
ledger.execute("release",{**common,"actor":"api-recipient","request_id":"release","expected_revision":3,
                         "token":transferred["data"]["token"]})
exported=ledger.execute("export",{"task_id":"api-task"})
assert exported["data"]["checkpoint"]["declaration"]==cp
assert exported["data"]["task"]["lease_state"]=="unowned"
assert exported["data"]["trust"]=="caller_declared"
assert exported["data"]["referenced_files_read"] is False
print(json.dumps({"module":str(module),"prefix":sys.prefix,"source_independent":True,
                  "version":meta["Version"],"runtime_dependencies":[],
                  "installed_source_sha256":actual,"api_lifecycle":"PASS"}))
'''


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", required=True, type=Path)
    parser.add_argument("--sdist", required=True, type=Path)
    parser.add_argument("--backend-wheel", required=True, type=Path)
    parser.add_argument("--output", type=Path, default=Path("package-smoke-evidence"))
    args = parser.parse_args()
    wheel, sdist, backend = [p.resolve(strict=True) for p in
                             (args.wheel, args.sdist, args.backend_wheel)]
    output = args.output.resolve()
    output.mkdir()
    with zipfile.ZipFile(wheel) as archive:
        expected = {name.removeprefix("agent_continuity/"): hashlib.sha256(archive.read(name)).hexdigest()
                    for name in archive.namelist()
                    if name.startswith("agent_continuity/") and name.endswith(".py")}
    assert len(expected) == 8, "unexpected runtime module inventory"
    expected_file = output / "expected-module-hashes.json"
    expected_file.write_text(json.dumps(expected, indent=2) + "\n", encoding="utf-8")
    allowed = {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "TEMP", "TMP", "PATHEXT",
               "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "USERPROFILE", "HOME"}
    child_env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    child_env.update(PIP_CONFIG_FILE=os.devnull, PIP_NO_INPUT="1",
                     PIP_DISABLE_PIP_VERSION_CHECK="1", PYTHONDONTWRITEBYTECODE="1")
    receipt = {"schema_version": 1, "status": "RUNNING", "network_requested": False,
               "artifacts": [{"path": str(p), "sha256": sha(p), "bytes": p.stat().st_size}
                             for p in (wheel, sdist, backend)],
               "environment": {"PYTHONPATH": "absent", "PYTHONUTF8": "absent",
                               "PYTHONIOENCODING": "absent", "PIP_CONFIG_FILE": os.devnull},
               "commands": [], "consumers": []}

    def run(label, command, cwd, *, payload=None, expected_exit=0, cli=False):
        raw = None if payload is None else (payload if isinstance(payload, bytes) else
                                            json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        process = subprocess.run([str(part) for part in command], cwd=cwd, env=child_env,
                                 input=raw, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 timeout=90)
        (output / (label + ".stdout.log")).write_bytes(process.stdout)
        (output / (label + ".stderr.log")).write_bytes(process.stderr)
        record = {"label": label, "command": [str(part) for part in command],
                  "expected_exit": expected_exit, "exit_code": process.returncode,
                  "stdout_sha256": hashlib.sha256(process.stdout).hexdigest(),
                  "stderr_sha256": hashlib.sha256(process.stderr).hexdigest()}
        receipt["commands"].append(record)
        assert process.returncode == expected_exit, (label, process.returncode)
        if cli:
            assert process.stderr == b"", label + " leaked diagnostics"
            assert len(process.stdout.splitlines()) == 1, label + " emitted multiple documents"
            result = json.loads(process.stdout.decode("utf-8"))
            assert result["schema_version"] == 1 and result["ok"] == (expected_exit == 0)
            record["json_code"] = result["code"]
            return result
        return process

    try:
        with tempfile.TemporaryDirectory(prefix="agent-continuity-package-") as temp:
            temp = Path(temp).resolve()
            for kind, artifact in (("wheel", wheel), ("sdist", sdist)):
                environment = temp / (kind + "-venv")
                venv.EnvBuilder(with_pip=True).create(environment)
                binary = environment / ("Scripts" if os.name == "nt" else "bin")
                python = binary / ("python.exe" if os.name == "nt" else "python")
                executable = binary / ("agent-continuity.exe" if os.name == "nt" else "agent-continuity")
                work = temp / (kind + "-work")
                work.mkdir()
                if kind == "sdist":
                    run(kind + "-install-backend", [python, "-m", "pip", "install", "--no-index",
                        "--no-deps", "--no-compile", "--no-cache-dir", backend], work)
                run(kind + "-install", [python, "-m", "pip", "install", "--no-index", "--no-deps",
                    "--no-build-isolation", "--no-compile", "--no-cache-dir", artifact], work)
                api = run(kind + "-api", [python, "-c", API_PROBE, expected_file], work)
                api_result = json.loads(api.stdout.decode("utf-8"))
                prefix = [executable, "--store", work / "cli-ledger"]
                run(kind + "-init", [*prefix, "init"], work, cli=True)
                common = {"actor": "cli-user", "task_id": "cli-task", "instruction_digest": "b" * 64}
                created = {**common, "request_id": "create", "title": "İşlem ve gözlem"}
                value = run(kind + "-create", [*prefix, "create", "--input", "-"], work,
                            payload=created, cli=True)
                assert value["data"]["task"]["title"] == created["title"]
                claimed = run(kind + "-claim", [*prefix, "claim", "--input", "-"], work,
                              payload={**common, "request_id": "claim",
                                       "expected_revision": 0, "ttl_ms": 30000}, cli=True)
                filtered = run(kind + "-filtered-status", [*prefix, "status", "--input", "-"], work,
                               payload={"owner": "cli-user", "state": "claimed", "lease_state": "active"},
                               cli=True)
                assert [item["task_id"] for item in filtered["data"]["tasks"]] == ["cli-task"]
                cp = {"checkpoint_id": "cp", "summary": "Package checkpoint", "next_action": "Review"}
                run(kind + "-checkpoint", [*prefix, "checkpoint", "--input", "-"], work,
                    payload={**common, "request_id": "cp", "expected_revision": 1,
                             "token": claimed["data"]["token"], "checkpoint": cp}, cli=True)
                exported = run(kind + "-export", [*prefix, "export", "--input", "-"], work,
                               payload={"task_id": "cli-task"}, cli=True)
                assert exported["data"]["checkpoint"]["declaration"] == cp
                handed = run(kind + "-handoff", [*prefix, "handoff", "--input", "-"], work,
                    payload={**common, "request_id": "handoff", "expected_revision": 2,
                             "token": claimed["data"]["token"], "next_owner": "cli-recipient",
                             "observed_checkpoint": "cp", "ttl_ms": 30000}, cli=True)
                assert handed["data"]["task"]["owner"] == "cli-recipient"
                run(kind + "-release", [*prefix, "release", "--input", "-"], work,
                    payload={**common, "actor": "cli-recipient", "request_id": "release", "expected_revision": 3,
                             "token": handed["data"]["token"]}, cli=True)
                replay = run(kind + "-replay", [*prefix, "create", "--input", "-"], work,
                             payload=created, cli=True)
                assert replay["code"] == "REPLAYED" and replay["historical_receipt"]
                assert replay["current_lease_validated"] is False
                conflict = run(kind + "-conflict", [*prefix, "create", "--input", "-"], work,
                               payload={**created, "title": "Different"}, expected_exit=1, cli=True)
                assert conflict["code"] == "IDEMPOTENCY_CONFLICT"
                invalid = run(kind + "-invalid", [*prefix, "create", "--input", "-"], work,
                              payload=b'{"PRIVATE_MARKER":', expected_exit=2, cli=True)
                assert invalid["code"] == "INVALID_JSON" and "PRIVATE_MARKER" not in str(invalid)
                status = run(kind + "-module-status",
                             [python, "-m", "agent_continuity", "--store", work / "cli-ledger", "status"],
                             work, cli=True)
                assert status["data"]["tasks"][0]["lease_state"] == "unowned"
                events = run(kind + "-events", [*prefix, "events"], work, cli=True)
                assert len(events["data"]["events"]) == 5
                receipt["consumers"].append({"kind": kind, "api": api_result,
                                             "cli_utf8_unforced": "PASS", "cli_exits": [0, 1, 2]})
        receipt["status"] = "PASS"
    except BaseException as error:
        receipt["status"] = "FAIL"
        receipt["error_type"] = type(error).__name__
        raise
    finally:
        receipt["command_count"] = len(receipt["commands"])
        receipt["expected_nonzero_count"] = sum(r["expected_exit"] != 0 for r in receipt["commands"])
        (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": receipt["status"], "command_count": receipt["command_count"],
                      "expected_nonzero_count": receipt["expected_nonzero_count"],
                      "installed_module_count_per_consumer": len(expected), "output": str(output)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
