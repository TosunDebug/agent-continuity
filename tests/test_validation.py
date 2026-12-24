import json
import unittest
from agent_continuity import ContinuityError
from agent_continuity.validation import MAX_INPUT_BYTES, load_json_bytes, validate_request
from tests.support import StoreCase, request


class ValidationTests(StoreCase):
    def test_invalid_fields_never_mutate_state(self):
        valid = request("create", title="Valid")
        changes = [
            {"actor": ""}, {"actor": "../owner"}, {"request_id": "with space"},
            {"task_id": True}, {"instruction_digest": ""}, {"instruction_digest": "A" * 64},
            {"title": ""}, {"title": " "}, {"title": "x" * 201}, {"title": "a\nb"},
            {"title": "\ud800"}, {"unknown": "PRIVATE_MARKER"}, {"scope": ["../file"]},
            {"scope": ["C:/file"]}, {"scope": ["/file"]}, {"scope": ["src\\file"]},
            {"scope": ["src//file"]}, {"scope": ["src/file", "src/file"]},
            {"scope": ["file"] * 129}, {"acceptance": ["same", "same"]},
            {"acceptance": [True]}, {"base_ref": ""},
        ]
        for change in changes:
            with self.subTest(change=repr(change)):
                self.error("INVALID_INPUT", "create", {**valid, **change})
        self.assertEqual([], self.ledger.execute("status")["data"]["tasks"])

    def test_numeric_fields_reject_bool_float_overflow_and_ttl_outside_bounds(self):
        self.create()
        valid = request("claim", expected_revision=0, ttl_ms=1_000)
        for value in [True, 0.0, -1, 2**63, "0", None]:
            with self.subTest(revision=value):
                self.error("INVALID_INPUT", "claim", {**valid, "expected_revision": value})
        for value in [True, 1_000.0, 0, 999, 3_600_001, 2**63, "1000", None]:
            with self.subTest(ttl=value):
                self.error("INVALID_INPUT", "claim", {**valid, "ttl_ms": value})

    def test_checkpoint_unknown_keys_paths_and_reference_types_are_rejected(self):
        claim = self.claim()
        valid = {"checkpoint_id": "cp", "summary": "Declared", "next_action": "Review"}
        for change in [
            {"checkpoint_id": ""}, {"summary": ""}, {"next_action": ""},
            {"verified": True}, {"changed_paths": ["../outside"]},
            {"evidence_refs": [{"kind": "unknown", "ref": "report.json"}]},
            {"evidence_refs": [{"kind": "test", "ref": "report.json", "passed": True}]},
            {"evidence_refs": [{"kind": "test", "ref": "report.json", "digest": "x"}]},
            {"risks": ["x"] * 17},
        ]:
            with self.subTest(change=change):
                self.error("INVALID_INPUT", "checkpoint", request(
                    "cp", token=claim["data"]["token"], expected_revision=1,
                    checkpoint={**valid, **change}))

    def test_input_bound_applies_to_api_before_any_storage_access(self):
        with self.assertRaises(ContinuityError) as caught:
            validate_request("create", request("key", title="x" * (MAX_INPUT_BYTES + 1)))
        self.assertEqual("INPUT_TOO_LARGE", caught.exception.code)

    def test_read_requests_are_strict_and_no_owner_force_flag_exists(self):
        for operation, payload in [
            ("status", {"task_id": "task", "limit": 1}),
            ("status", {"after_task_id": ""}), ("status", {"limit": True}),
            ("events", {"after_seq": -1}), ("export", {}),
            ("export", {"task_id": "task", "copy_files": True}),
            ("release", request("r", force=True)),
            ("reclaim", request("r", expected_revision=0, ttl_ms=1_000,
                                reason="Expired", observed_checkpoint=None, preserve_work=1)),
        ]:
            with self.subTest(operation=operation, payload=payload):
                self.error("INVALID_INPUT", operation, payload)


class JsonTests(unittest.TestCase):
    def test_parser_rejects_duplicates_nonfinite_extra_documents_and_invalid_utf8(self):
        values = [
            b'{"key":1,"key":2}', b'{"nested":{"key":1,"key":2}}',
            b'{"number":NaN}', b'{"number":Infinity}', b'{"number":-Infinity}',
            b'{}{}', b'[]', b'null', b'""', b'', b'\xff', b'\xef\xbb\xbf{}',
        ]
        for value in values:
            with self.subTest(raw=value):
                with self.assertRaises(ContinuityError) as caught:
                    load_json_bytes(value)
                self.assertEqual("INVALID_JSON", caught.exception.code)

    def test_parser_bounds_nested_and_large_input(self):
        for raw, code in [
            (b" " * (MAX_INPUT_BYTES + 1), "INPUT_TOO_LARGE"),
            (b'{"n":' + b"[" * 2000 + b"0" + b"]" * 2000 + b"}", "INVALID_JSON"),
        ]:
            with self.subTest(code=code):
                with self.assertRaises(ContinuityError) as caught:
                    load_json_bytes(raw)
                self.assertEqual(code, caught.exception.code)

    def test_depth_boundary_and_escaped_brackets_inside_strings(self):
        valid = b'{"n":' + b"[" * 15 + b"0" + b"]" * 15 + b"}"
        self.assertIsInstance(load_json_bytes(valid), dict)
        invalid = b'{"n":' + b"[" * 16 + b"0" + b"]" * 16 + b"}"
        with self.assertRaises(ContinuityError) as caught:
            load_json_bytes(invalid)
        self.assertEqual("INVALID_JSON", caught.exception.code)
        value = {"title": "[" * 100 + "\\\"brackets are text\"" + "]" * 100}
        self.assertEqual(value, load_json_bytes(json.dumps(value).encode("utf-8")))

    def test_utf8_roundtrip_and_detached_input(self):
        raw = json.dumps({"title": "İşlem ve gözlem"}, ensure_ascii=False).encode("utf-8")
        self.assertEqual("İşlem ve gözlem", load_json_bytes(raw)["title"])
        payload = request("key", title="Title", scope=["src/one.py"])
        detached = validate_request("create", payload)
        detached["scope"].append("src/two.py")
        self.assertEqual(["src/one.py"], payload["scope"])
