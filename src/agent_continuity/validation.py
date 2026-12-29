"""Bounded request validation shared by the Python API and CLI."""
from __future__ import annotations
import json
import re
import uuid
from .errors import ContinuityError

MAX_INPUT_BYTES = 65_536
MAX_JSON_DEPTH = 16
MAX_OUTPUT_BYTES = 8 * 1024 * 1024
MAX_COUNTER = 2**63 - 1
MIN_TTL_MS = 1_000
MAX_TTL_MS = 3_600_000
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _invalid() -> None:
    raise ContinuityError("INVALID_INPUT")


def integer(value: object, low: int = 0, high: int = MAX_COUNTER) -> int:
    if type(value) is not int or not low <= value <= high:
        _invalid()
    return value


def text(value: object, limit: int, *, empty: bool = False) -> str:
    if type(value) is not str or len(value) > limit:
        _invalid()
    if not empty and not value.strip():
        _invalid()
    if any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        _invalid()
    return value


def identifier(value: object) -> str:
    if type(value) is not str or not _ID.fullmatch(value):
        _invalid()
    return value


def digest(value: object) -> str:
    if type(value) is not str or not _DIGEST.fullmatch(value):
        _invalid()
    return value


def store_id(value: object) -> str:
    try:
        if type(value) is not str or str(uuid.UUID(value)) != value:
            _invalid()
    except (ValueError, AttributeError):
        _invalid()
    return value


def object_keys(value: object, required: set[str], optional: set[str] | None = None) -> dict:
    if type(value) is not dict or any(type(k) is not str for k in value):
        _invalid()
    if not required <= value.keys() or value.keys() - required - (optional or set()):
        _invalid()
    return value


def text_list(value: object, count: int, limit: int, *, paths: bool = False) -> list:
    if type(value) is not list or len(value) > count:
        _invalid()
    for item in value:
        text(item, limit)
        if paths and (item.startswith("/") or "\\" in item or ":" in item
                      or any(part in ("", ".", "..") for part in item.split("/"))):
            _invalid()
    if len(set(value)) != len(value):
        _invalid()
    return value


def token(value: object) -> dict:
    item = object_keys(value, {"store_id", "task_id", "generation", "owner"})
    store_id(item["store_id"])
    identifier(item["task_id"])
    identifier(item["owner"])
    integer(item["generation"], 1)
    return item


def checkpoint(value: object) -> dict:
    item = object_keys(value, {"checkpoint_id", "summary", "next_action"},
                       {"head_ref", "diff_ref", "changed_paths", "evidence_refs", "risks"})
    identifier(item["checkpoint_id"])
    text(item["summary"], 1_000)
    text(item["next_action"], 1_000)
    for key, limit in (("head_ref", 128), ("diff_ref", 512)):
        if key in item:
            text(item[key], limit)
    if "changed_paths" in item:
        text_list(item["changed_paths"], 128, 256, paths=True)
    if "risks" in item:
        text_list(item["risks"], 16, 512)
    if "evidence_refs" in item:
        refs = item["evidence_refs"]
        if type(refs) is not list or len(refs) > 32:
            _invalid()
        for ref in refs:
            object_keys(ref, {"kind", "ref"}, {"digest"})
            if ref["kind"] not in ("test", "diff", "review", "note"):
                _invalid()
            text(ref["ref"], 512)
            if "digest" in ref:
                digest(ref["digest"])
    return item


MUTATIONS = frozenset({"create", "claim", "heartbeat", "checkpoint", "release", "reclaim", "handoff"})
READS = frozenset({"status", "events", "export"})


def validate_request(operation: str, request: object) -> dict:
    """Return a detached copy; no defaults are added to the idempotency payload."""
    if type(operation) is not str or operation not in MUTATIONS | READS or type(request) is not dict:
        _invalid()
    try:
        encoded = canonical(request).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError):
        _invalid()
    if len(encoded) > MAX_INPUT_BYTES:
        raise ContinuityError("INPUT_TOO_LARGE")
    bounded_json_depth(encoded, "INVALID_INPUT")
    data = json.loads(encoded)
    if operation in READS:
        if operation == "status":
            object_keys(data, set(), {"task_id", "after_task_id", "limit", "owner", "state", "lease_state"})
            if "task_id" in data and any(k in data for k in ("after_task_id", "limit", "owner", "state", "lease_state")):
                _invalid()
            if "owner" in data:
                identifier(data["owner"])
            if "state" in data and data["state"] not in ("planned", "claimed", "in_progress"):
                _invalid()
            if "lease_state" in data and data["lease_state"] not in ("unowned", "active", "expired", "clock_unknown"):
                _invalid()
            for key in ("task_id", "after_task_id"):
                if key in data:
                    identifier(data[key])
            if "limit" in data:
                integer(data["limit"], 1, 100)
        elif operation == "events":
            object_keys(data, set(), {"task_id", "after_seq", "limit"})
            if "task_id" in data:
                identifier(data["task_id"])
            if "after_seq" in data:
                integer(data["after_seq"])
            if "limit" in data:
                integer(data["limit"], 1, 100)
        else:
            object_keys(data, {"task_id"}, {"checkpoint_id"})
            identifier(data["task_id"])
            if "checkpoint_id" in data:
                identifier(data["checkpoint_id"])
        return data
    common = {"actor", "request_id", "task_id", "instruction_digest"}
    if operation == "create":
        object_keys(data, common | {"title"}, {"scope", "acceptance", "base_ref"})
        text(data["title"], 200)
        if "scope" in data:
            text_list(data["scope"], 128, 256, paths=True)
        if "acceptance" in data:
            text_list(data["acceptance"], 16, 512)
        if "base_ref" in data:
            text(data["base_ref"], 128)
    elif operation == "claim":
        object_keys(data, common | {"expected_revision", "ttl_ms"})
    elif operation == "reclaim":
        object_keys(data, common | {"expected_revision", "ttl_ms", "reason",
                                   "observed_checkpoint", "preserve_work"})
        text(data["reason"], 1_000)
        if data["observed_checkpoint"] is not None:
            identifier(data["observed_checkpoint"])
        if type(data["preserve_work"]) is not bool:
            _invalid()
    else:
        required = common | {"expected_revision", "token"}
        if operation == "heartbeat":
            required.add("ttl_ms")
        if operation == "checkpoint":
            required.add("checkpoint")
        if operation == "handoff":
            required.update({"next_owner", "observed_checkpoint", "ttl_ms"})
        object_keys(data, required)
        token(data["token"])
        if operation == "checkpoint":
            checkpoint(data["checkpoint"])
        if operation == "handoff":
            identifier(data["next_owner"])
            if data["next_owner"] == data["actor"]:
                _invalid()
            if data["observed_checkpoint"] is not None:
                identifier(data["observed_checkpoint"])
    for key in ("actor", "request_id", "task_id"):
        identifier(data[key])
    digest(data["instruction_digest"])
    if "expected_revision" in data:
        integer(data["expected_revision"])
    if "ttl_ms" in data:
        integer(data["ttl_ms"], MIN_TTL_MS, MAX_TTL_MS)
    return data



def bounded_json_depth(raw: bytes, code: str = "INVALID_JSON") -> None:
    """Bound nesting before decoding; brackets inside JSON strings are data."""
    depth = 0
    quoted = escaped = False
    for byte in raw:
        if quoted:
            if escaped:
                escaped = False
            elif byte == 92:
                escaped = True
            elif byte == 34:
                quoted = False
        elif byte == 34:
            quoted = True
        elif byte in (91, 123):
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise ContinuityError(code)
        elif byte in (93, 125):
            depth -= 1
            if depth < 0:
                raise ContinuityError(code)


def load_json_bytes(raw: bytes) -> dict:
    if len(raw) > MAX_INPUT_BYTES:
        raise ContinuityError("INPUT_TOO_LARGE")

    bounded_json_depth(raw)

    def pairs(items: list[tuple[str, object]]) -> dict:
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate")
            result[key] = value
        return result

    def bad_constant(_: str) -> None:
        raise ValueError("non-finite")

    try:
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                            parse_constant=bad_constant)
        if type(result) is not dict:
            raise ValueError("object required")
        return result
    except (ValueError, UnicodeError, RecursionError):
        raise ContinuityError("INVALID_JSON") from None
