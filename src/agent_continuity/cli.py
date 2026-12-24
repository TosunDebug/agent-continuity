"""JSON-only operations; help/version are the explicit human-readable exceptions."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

from . import __version__
from .errors import ContinuityError
from .store import Ledger, initialize_store
from .validation import MAX_INPUT_BYTES, MAX_OUTPUT_BYTES, MUTATIONS, READS, canonical, load_json_bytes


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse's default message can echo sensitive invalid argument values.
        raise ContinuityError("INVALID_INPUT")


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="agent-continuity",
                     description="Single-machine cooperative leases and metadata checkpoints.")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--store", required=True, help="Explicit local store directory.")
    parser.add_argument("--busy-timeout-ms", type=int, default=5_000)
    parser.add_argument("--json", action="store_true", help="JSON is already the operation default.")
    commands = parser.add_subparsers(dest="operation", required=True, parser_class=_Parser)
    commands.add_parser("init", help="Create a new directory; never overwrite a store.")
    for operation in sorted(MUTATIONS | READS):
        sub = commands.add_parser(operation)
        sub.add_argument("--input", required=operation in MUTATIONS or operation == "export",
                         help="UTF-8 JSON file, or - for standard input.")
    return parser


def _input(path: str | None) -> dict:
    if path is None:
        return {}
    try:
        if path == "-":
            handle = getattr(sys.stdin, "buffer", sys.stdin)
            raw = handle.read(MAX_INPUT_BYTES + 1)
            if isinstance(raw, str):
                raw = raw.encode("utf-8")
        else:
            with Path(path).open("rb") as handle:
                raw = handle.read(MAX_INPUT_BYTES + 1)
    except (OSError, UnicodeError, ValueError):
        raise ContinuityError("INVALID_JSON") from None
    return load_json_bytes(raw)


def _discard_stdout() -> None:
    # A failed write can leave buffered bytes. Prevent a second failed flush at
    # interpreter shutdown from printing paths or replacing the intended status.
    try:
        output_fd = sys.stdout.fileno()
        null_fd = os.open(os.devnull, os.O_WRONLY)
        if null_fd != output_fd:
            try:
                os.dup2(null_fd, output_fd)
            finally:
                os.close(null_fd)
    except (OSError, ValueError, AttributeError):
        # A caller can also supply an already closed/non-file stdout stream.
        try:
            sys.stdout.close()
        except (OSError, ValueError, AttributeError):
            pass


def _emit(value: dict) -> bool:
    try:
        encoded = (canonical(value) + "\n").encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise ContinuityError("INTERNAL_ERROR") from None
    if len(encoded) > MAX_OUTPUT_BYTES:
        raise ContinuityError("OUTPUT_TOO_LARGE")
    try:
        if hasattr(sys.stdout, "buffer"):
            sys.stdout.buffer.write(encoded)
            sys.stdout.buffer.flush()
        else:
            sys.stdout.write(encoded.decode("utf-8"))
            sys.stdout.flush()
    except OSError:
        # Windows closed pipes can report EINVAL rather than BrokenPipeError.
        _discard_stdout()
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
        if args.operation == "init":
            result = initialize_store(args.store, busy_timeout_ms=args.busy_timeout_ms)
        else:
            result = Ledger(args.store, busy_timeout_ms=args.busy_timeout_ms).execute(
                args.operation, _input(args.input))
        return 0 if _emit(result) else 2
    except ContinuityError as error:
        return error.exit_code if _emit(error.envelope()) else 2
    except KeyboardInterrupt:
        error = ContinuityError("CANCELLED")
        return error.exit_code if _emit(error.envelope()) else 2
    except SystemExit:
        # argparse's help/version exit before the normal JSON emitter runs.
        try:
            sys.stdout.flush()
        except OSError:
            _discard_stdout()
            return 2
        raise
    except Exception:
        error = ContinuityError("INTERNAL_ERROR")
        return error.exit_code if _emit(error.envelope()) else 2
