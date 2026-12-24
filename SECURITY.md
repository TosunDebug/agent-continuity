# Security and trust boundary

AgentContinuity is a coordination library for cooperating local callers. Actor identifiers and lease tokens are not credentials. Processes with the same filesystem permissions can alter the database directly. API-retained history is not a tamper-proof audit log.

Use fixed error codes for failures; do not attach raw SQL, input values, local paths or environment dumps to errors. Checkpoint/evidence references are declarations and are not read by the core.

The product has no network or external-command feature. Local filesystem locking/durability, a stable canonical store and callers honoring the fencing protocol are prerequisites. An old owner can still perform external file/API effects outside this protocol.

Same-inode/file-identity snapshot overwrite and whole-filesystem rollback are unsupported and can evade copy detection. Do not restore a database and assume its old lease tokens are safe.

For a concrete issue in this project, use GitHub private vulnerability reporting when enabled. If it is unavailable, open a minimal issue requesting a private contact without publishing sensitive data. Scope changes require independent review.
