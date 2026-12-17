# Security notes
- Secrets: relay key and registration secret only via environment; model keys and world tokens live in the order payload (SQLite). Model-call errors, ledger and audit rows pass through `redact`. `.gitignore` excludes `workdir*/` and `*.sqlite3*`.
- **Incident:** commit `154f9a7` (public GitHub repo) contains SQLite `-wal` files from `workdir_run4/5/6` with Sim Hours world tokens. Those tokens had expired (`run_ended`); the relay key was never committed. History has not been rewritten; that needs a force-push and is the owner's decision.
- Tokens: the factory token is used only for discovery/people/policy/build-complete/report-change; the app token only by the live product. No fallback from app to factory.
- Isolation: ProcessDeployer launches products as separate OS processes with a scrubbed environment and separate state dirs. It is **not** a sandbox: no namespace, filesystem, network or resource limits on Windows. A production Linux deployment needs container isolation (non-root, read-only rootfs, no network or an egress allow-list, CPU/memory/pids limits). Not implemented.
- Examiner checks are kept in a separate directory/repo outside the product; builders only see sanitized results. Same host, same user: separation is by path and environment, not by OS permissions.
- Customer text is treated as data by the refund desk (keyword interpreter, no model).
