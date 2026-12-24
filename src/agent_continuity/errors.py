"""Stable public errors. Messages never interpolate caller input or local paths."""
_ERRORS = {
    "INVALID_INPUT": (2, "The request does not match the command contract."),
    "INVALID_JSON": (2, "Input must be one valid UTF-8 JSON object without duplicate keys."),
    "INPUT_TOO_LARGE": (2, "The request exceeds the input size limit."),
    "OUTPUT_TOO_LARGE": (2, "The result exceeds the output size limit; request a smaller page."),
    "STORE_EXISTS": (2, "The store directory already exists; initialization never overwrites it."),
    "STORE_NOT_FOUND": (2, "The store does not exist."),
    "UNSUPPORTED_PATH": (2, "The store requires a local directory and regular unlinked files."),
    "STORE_IDENTITY_MISMATCH": (2, "The store path or file identity does not match its recorded identity."),
    "STORE_INCONSISTENT": (2, "The store is inconsistent; no automatic repair was attempted."),
    "UNSUPPORTED_SCHEMA": (2, "The store schema or format version is not supported."),
    "STORE_IO": (2, "The store operation could not complete."),
    "BUSY": (2, "The store is busy; retry the same request key after the writer finishes."),
    "CLOCK_ROLLBACK": (2, "The clock is behind the successful-commit watermark; new mutations are blocked."),
    "TASK_EXISTS": (1, "The task already exists."),
    "TASK_NOT_FOUND": (1, "The task was not found."),
    "REVISION_CONFLICT": (1, "The task revision changed; observe current status before retrying."),
    "INSTRUCTION_MISMATCH": (1, "The acknowledged instruction digest does not match the recorded declaration."),
    "STALE_TOKEN": (1, "The token does not identify the current store, task and lease generation."),
    "OWNER_MISMATCH": (1, "The declared actor does not own the current lease."),
    "LEASE_ACTIVE": (1, "The task already has an active lease."),
    "LEASE_EXPIRED": (1, "The lease has expired; an explicit reclaim is required."),
    "NO_LEASE": (1, "There is no recorded owner to reclaim."),
    "RECLAIM_ACK_REQUIRED": (1, "Reclaim requires explicit acknowledgement that existing work is preserved."),
    "CHECKPOINT_CONFLICT": (1, "The checkpoint identifier already exists; history is never overwritten."),
    "CHECKPOINT_CHANGED": (1, "The observed checkpoint does not match current state."),
    "IDEMPOTENCY_CONFLICT": (1, "The request key was already used with a different operation or payload."),
    "COUNTER_EXHAUSTED": (2, "A monotonic counter cannot advance safely."),
    "INTERNAL_ERROR": (2, "The operation did not complete normally."),
    "CANCELLED": (2, "The operation was interrupted; inspect status or retry the same request key."),
}


class ContinuityError(Exception):
    """Stable code and fixed message, without raw OS/SQL/caller diagnostics."""

    def __init__(self, code: str):
        self.code = code
        self.exit_code, message = _ERRORS[code]
        super().__init__(message)

    def envelope(self) -> dict:
        return {"schema_version": 1, "ok": False, "code": self.code,
                "message": str(self)}
