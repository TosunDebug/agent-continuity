import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.support import request


class CliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="agent-continuity-cli-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.path = self.root / "store"
        self.env = os.environ.copy()
        self.env.pop("PYTHONUTF8", None)
        self.env.pop("PYTHONIOENCODING", None)
        self.command = [sys.executable, "-m", "agent_continuity", "--store", str(self.path), "--json"]
        self.call("init")

    def call(self, operation, data=None, expected=0, raw=None):
        arguments = self.command + [operation]
        if data is not None or raw is not None:
            arguments += ["--input", "-"]
            if raw is None:
                raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        result = subprocess.run(arguments, input=raw, env=self.env, cwd=self.root,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        self.assertEqual(expected, result.returncode, result.stdout.decode("utf-8", "replace"))
        self.assertEqual(b"", result.stderr)
        self.assertTrue(result.stdout.endswith(b"\n"))
        self.assertEqual(1, len(result.stdout.splitlines()))
        parsed = json.loads(result.stdout.decode("utf-8"))
        self.assertEqual(1, parsed["schema_version"])
        self.assertEqual(expected == 0, parsed["ok"])
        return parsed

    def test_real_cli_lifecycle_json_exit_codes_and_utf8_without_forced_mode(self):
        payload = request("create", title="İşlem, ölçüm ve görev")
        created = self.call("create", payload)
        self.assertEqual("İşlem, ölçüm ve görev", created["data"]["task"]["title"])
        self.assertEqual("REPLAYED", self.call("create", payload)["code"])
        self.assertEqual("IDEMPOTENCY_CONFLICT",
                         self.call("create", {**payload, "title": "Changed"}, expected=1)["code"])
        claim = self.call("claim", request("claim", expected_revision=0, ttl_ms=10_000))
        token = claim["data"]["token"]
        self.call("checkpoint", request(
            "checkpoint", token=token, expected_revision=1,
            checkpoint={"checkpoint_id": "cp", "summary": "Declared work", "next_action": "Review"}))
        exported = self.call("export", {"task_id": "task"})
        self.assertEqual("caller_declared", exported["data"]["trust"])
        self.call("release", request("release", token=token, expected_revision=2))
        self.assertEqual("unowned", self.call("status")["data"]["tasks"][0]["lease_state"])
        self.assertEqual(4, len(self.call("events")["data"]["events"]))
        self.assertEqual("INVALID_INPUT", self.call("claim", {}, expected=2)["code"])

    def test_status_lease_filter_via_cli(self):
        self.call("create", request("create", title="Filter a task"))
        unowned = self.call("status", {"lease_state": "unowned"})["data"]["tasks"]
        self.assertEqual(["task"], [task["task_id"] for task in unowned])
        claim = self.call("claim", request("claim", expected_revision=0, ttl_ms=30_000))
        active = self.call("status", {"owner": "owner", "state": "claimed",
                                      "lease_state": "active", "limit": 1})["data"]["tasks"]
        self.assertEqual(["task"], [task["task_id"] for task in active])
        self.assertEqual([], self.call("status", {"lease_state": "expired"})["data"]["tasks"])
        self.assertTrue(claim["current_lease_validated"])
        self.assertEqual("INVALID_INPUT", self.call("status", {"lease_state": "nonsense"}, expected=2)["code"])

    def test_handoff_cli_exposes_the_named_recipients_token(self):
        self.call("create", request("create", title="Synthetic task"))
        owner = self.call("claim", request("claim", expected_revision=0, ttl_ms=30_000))
        result = self.call("handoff", request("handoff", token=owner["data"]["token"], expected_revision=1,
                                             ttl_ms=30_000, next_owner="worker-two", observed_checkpoint=None))
        self.assertEqual("worker-two", result["data"]["token"]["owner"])
        self.assertEqual([], self.call("status", {"owner": "owner"})["data"]["tasks"])

    def test_bad_json_and_private_arguments_never_echo_input(self):
        for raw, code in [
            (b'{"private":"PRIVATE_VALUE",', "INVALID_JSON"),
            (b'{"x":1,"x":2}', "INVALID_JSON"),
            (b" " * 65_537, "INPUT_TOO_LARGE"),
        ]:
            with self.subTest(code=code):
                result = self.call("create", expected=2, raw=raw)
                self.assertEqual(code, result["code"])
                self.assertNotIn("PRIVATE_VALUE", json.dumps(result))
        for arguments in [
            ["--store", str(self.path), "PRIVATE_ARGUMENT"],
            ["--store", str(self.path), "--busy-timeout-ms", "PRIVATE_ARGUMENT", "status"],
        ]:
            result = subprocess.run([sys.executable, "-m", "agent_continuity", *arguments],
                                    env=self.env, cwd=self.root, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, timeout=20)
            self.assertEqual(2, result.returncode)
            self.assertEqual(b"", result.stderr)
            self.assertNotIn(b"PRIVATE_ARGUMENT", result.stdout)
            self.assertEqual("INVALID_INPUT", json.loads(result.stdout)["code"])

    def test_explicit_input_file_and_missing_file_have_fixed_results(self):
        path = self.root / "input.json"
        path.write_text(json.dumps(request("create", title="From explicit file")), encoding="utf-8")
        result = subprocess.run(self.command + ["create", "--input", str(path)], env=self.env,
                                cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        self.assertEqual(0, result.returncode)
        self.assertEqual(b"", result.stderr)
        self.assertTrue(json.loads(result.stdout)["ok"])
        secret_path = self.root / "PRIVATE_INPUT_NAME.json"
        result = subprocess.run(self.command + ["create", "--input", str(secret_path)], env=self.env,
                                cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        self.assertEqual(2, result.returncode)
        self.assertEqual(b"", result.stderr)
        self.assertEqual("INVALID_JSON", json.loads(result.stdout)["code"])
        self.assertNotIn(b"PRIVATE_INPUT_NAME", result.stdout)

    def closed_stdout(self, arguments, payload=None):
        raw = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        read_fd, write_fd = os.pipe()
        os.close(read_fd)
        try:
            result = subprocess.run(arguments, input=raw, stdout=write_fd,
                                    stderr=subprocess.PIPE, env=self.env, cwd=self.root, timeout=20)
        finally:
            os.close(write_fd)
        self.assertEqual(2, result.returncode)
        self.assertEqual(b"", result.stderr)
        return result

    def test_closed_stdout_pipe_has_fixed_exit_and_silent_stderr(self):
        self.call("create", request("created", title="Existing task"))
        cases = [
            ("invalid-input", self.command + ["create", "--input", "-"], {}),
            ("coordination-error", self.command + ["create", "--input", "-"],
             request("duplicate", title="Existing task")),
            ("success", self.command + ["status"], None),
            ("help", [sys.executable, "-m", "agent_continuity", "--help"], None),
            ("version", [sys.executable, "-m", "agent_continuity", "--version"], None),
        ]
        for label, arguments, payload in cases:
            with self.subTest(label=label):
                self.closed_stdout(arguments, payload)

    def test_committed_mutation_with_closed_stdout_has_one_historical_retry(self):
        payload = request("closed-create", task_id="pipe-task", title="Committed before output")
        self.closed_stdout(self.command + ["create", "--input", "-"], payload)
        replay = self.call("create", payload)
        self.assertEqual("REPLAYED", replay["code"])
        self.assertTrue(replay["historical_receipt"])
        self.assertFalse(replay["current_lease_validated"])
        self.assertEqual(1, len(self.call("events")["data"]["events"]))

    def test_help_and_version_are_documented_non_json_exceptions(self):
        for option, expected in [("--help", b"Single-machine cooperative leases"), ("--version", b"0.1.0a3")]:
            result = subprocess.run([sys.executable, "-m", "agent_continuity", option],
                                    env=self.env, cwd=self.root, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, timeout=20)
            self.assertEqual(0, result.returncode)
            self.assertEqual(b"", result.stderr)
            self.assertIn(expected, result.stdout)
