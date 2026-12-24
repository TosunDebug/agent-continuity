# Contributing

Use an isolated Python 3.12-or-newer environment. Install the package from the checkout, then run python -m unittest discover -v. Keep real multiprocess tests enabled. Do not replace the 12-process races with threads or silence Windows identity/cleanup failures.

Build with the pinned setuptools backend in pyproject.toml. Runtime dependencies remain empty. Run the offline package smoke script on both wheel and source archive; tests that only import the checkout do not establish package usability.

Keep task state, event and idempotency receipt atomic. New write operations must preserve current token/revision/instruction/expiry checks and fixed error output. Do not treat a replayed receipt as a renewed lease. Status/export must not open referenced files or advance the commit watermark.

Any new migration, move/restore, remote storage, Git adapter or agent controller needs a separate design and evidence. In particular, do not add a second authoritative sidecar counter without a coherent crash/commit protocol.

Report test commands and actual environments. A CI configuration is not a successful run. Preserve failed observations until their cause and correction are reviewable. Public source/artifacts must contain no working databases, credentials, private evidence or absolute machine paths.
