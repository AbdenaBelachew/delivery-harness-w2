# Architecture
Sim Hours → relay worker (or HTTPS) → FastAPI front door (`api/main.py`: auth, idempotency, order table) → `compose.build()` selects a mode:
- `refund_desk`: `RefundDeskProduct` (deterministic desk, policy v1/v2) serves deliveries, in-process, blue-green via Registry.
- `generated`: `Pipeline` (per-order agent + examiner → git repo per product → independent examiner + mutation gate → ProcessDeployer blue-green → report live).
Shared: SQLite (`core/db.py`), idempotency store, approvals, ledger (DB + JSONL), per-order World client (factory token) and app world (app token). See DESIGN.md for the original design and IMPLEMENTATION_STATUS.md for what is actually verified.
