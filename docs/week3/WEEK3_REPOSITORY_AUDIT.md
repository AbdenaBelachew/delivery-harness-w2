# WEEK 3 REPOSITORY AUDIT (audit of the Week 2 harness, input to the Week 3 Operator)

Audit date: 2026-12-21. Method: read the repository, run the suite. Nothing here is copied from older docs without a check against the code. Where an older doc is the only source, the row says so.

## 1. Existing architecture
- Python 3.14.10, FastAPI 0.168, uvicorn, httpx, pydantic 2.14 (installed, but not in `requirements.txt`, which lists only fastapi, uvicorn, httpx, pytest). No SQLAlchemy, psycopg or LangGraph is installed.
- Entry point: `src/harness/api/main.py` (`create_app`). Front door = Factory Contract v1 tools over MCP (`POST /mcp`), a REST shim (`/submit_order`, `/order_status`, ...), `GET /healthz`, `/relay-status`, `/gateway-status`, `POST /webhooks/{product_id}`.
- `src/harness/compose.py` picks a product mode: `refund_desk` (built-in deterministic desk) or `generated` (Pipeline: agent + examiner + mutation gate + blue-green ProcessDeployer).
- Transport: relay worker (`world/relay.py`, polls Sim Hours inbox) or direct HTTPS.
- Storage: ONE SQLite file (`core/db.py`, WAL, `isolation_level=None`, process-wide RLock). Schema = `migrations/001..008_*.sql`, applied by `executescript` on every start (idempotent `IF NOT EXISTS`, no version table).
- Durable tables: orders, molds, stage_ledger, deliveries, releases, audit_events, idem, approvals, approval_events, jobs, relay inbox, stage events, mutations, evidence.
- Existing ledger: `stage_ledger` (tokens, cost_usd, cost_basis, outcome, order_id) plus JSONL under `ledger/`; `docs/week2/RESULTS.md` is generated from it.
- Existing "approvals": `core/approvals.py` is a refund-desk approval handshake keyed to Sim Hours `approval.decided` webhooks. It is NOT an owner approval queue.
- Existing "conversations": `conversations/*.json` are captured Sim Hours transcripts (evidence), not a conversation-management subsystem.

## 2. Factory Contract v1 as actually implemented (`api/main.py`)
This is the interface the Pilot Agent must use. The Week 2 harness is the **receiver** of this contract (Sim Hours is the caller).
| Tool | Required input | Output |
|---|---|---|
| `describe` | none | `{contract_version:"1", name, version, tools}` |
| `submit_order` | `order_id, run_id, kind(new_product\|change), client_name, request_text, world{mcp_url, factory_token, app_token, expires_at}, virtual_now`; `change` also needs `product_id`; optional `model_gateway` | `{accepted, product_id, message}` (REST adds `order_id, state, duplicate`) |
| `order_status` | `order_id` | `{state, release?, note?}`; unknown order -> 404 |
| `deliver` | `product_id, request_id, kind` (+`payload`, `virtual_now`) | `{request_id, status: handled\|deferred\|rejected, summary, served_by_version?}` |
Order states (`orders.state` CHECK): queued, discovering, building, testing, deploying, live, failed.
Auth: Standard Webhooks signature (`core/auth.py`: `webhook-id`, `webhook-timestamp`, `webhook-signature`, HMAC-SHA256, 5 min skew, replayed ids rejected).
Idempotency: `submit_order` is keyed on `order_id`. Same `run_id` -> duplicate (no new job). A different `run_id` for an existing `order_id` RESTARTS the order (state reset to queued, discovery log deleted). `deliver` is keyed `deliver:{product_id}:{request_id}` through `IdempotencyStore.run_once` (a row stuck in `started` is never re-run; it raises "reconcile before retry").

## 3. Verified functionality (tested here, 2026-12-21)
See section 5 for the suite result. Evidence-level labels (VERIFIED live / TESTED LOCALLY / ASSUMED) are those of `docs/week2/IMPLEMENTATION_STATUS.md`; I have not re-verified live items and the official `factory-contract-check` has not been re-run since the local hardening.

## 4. Reusable components (use, do not rewrite)
- `core/idempotency.py` `IdempotencyStore.run_once`: exactly-once-or-raise pattern for the operation-intent flow.
- `core/auth.py` `sign` / `verify`: sign Operator -> Factory calls.
- `api/main.py` `call_tool` (in-process) and the REST `/submit_order`, `/order_status`: Pilot Agent's adapter talks to these.
- `delivery/agents.py` (`redact`, model gateway clients, per-run budget) and the cost basis tracking (`cost_basis=table|placeholder`): the starting point for the model provider adapter.
- `core/db.py` migration loader: extend with Operator migrations; add a schema-version table.
- `core/jobs.py`, `core/inbox.py`: durable job and inbox patterns.

## 5. Tests and results
- Suite: 60+ files under `tests/`. Documented in `docs/week2/IMPLEMENTATION_STATUS.md` as 605 passed, 7 skipped (POSIX-only) on 2026-12-20.
- Baseline for Week 3 (this session): **673 passed, 7 skipped, 0 failed** in 530s, see `docs/week3/WEEK3_BASELINE.md`. The 605 in IMPLEMENTATION_STATUS.md is stale.
- Environment note: plain `pytest` crashes at exit on this host with `PermissionError` cleaning `%TEMP%\pytest-of-abdio\pytest-current`. Run with `--basetemp=<own dir> -p no:cacheprovider`.

## 6. Technical limitations that affect Week 3
1. **SQLite, not PostgreSQL.** The brief requires PostgreSQL as the durable memory store. No PostgreSQL client library or server is installed; Docker is available. See the decision below.
2. **No LangGraph / workflow library** is installed or used. Checkpointing would be built on our own tables unless LangGraph is added to a Python 3.14 environment.
3. `RuntimeError("operation ... unknown state; reconcile before retry")` is raised on a stuck `started` idem row, but nothing reconciles it. The Operator needs a reconciler (ask `order_status`, then decide).
4. `submit_order` has a **restart-on-new-run_id** behavior. The Operator must hold ONE `run_id` per pilot for its whole life, or a retry with a new run_id resets a live order.
5. `submit_order` requires `world{mcp_url, factory_token, app_token, expires_at}`: tokens issued by Sim Hours. The Operator has no source for them. For the simulation they must come from an isolated test adapter (labelled, not live). Live Factory submission is therefore UNVERIFIED unless Sim Hours credentials are supplied.
6. `generated` mode has never served a real order (IMPLEMENTATION_STATUS). A pilot order through the real Pipeline needs a model key and git remote; local runs use the built-in `refund_desk` mode.
7. Product capability evidence for the Delivery Harness is limited to what `docs/week2/CLAIMS.md` and the tests support; several rows there are "not re-run".
8. Migrations have no version table and run on every connection.

## 7. Integration requirements for Week 3
- Operator calls the Factory through its public tools (`submit_order`, `order_status`, via `call_tool` in process or REST/MCP over HTTP with a Standard Webhooks signature). Never write to `orders`, `jobs` or `idem` directly.
- Operator persistence lives in NEW tables with an `op_` prefix, in new migrations, so Week 2 tables are untouched.
- One `run_id` and one `order_id` per pilot, persisted before the call.

## 8. Must not be rewritten
`api/main.py` front door, `core/*`, `delivery/*`, `verification/*`, `world/*`, `product/*`, `compose.py`, existing migrations 001-008, existing tests.

## 9. Needs extension (additively)
- `requirements.txt`: add pydantic (already imported indirectly), plus the DB driver and orchestration choice below.
- `core/db.py`: optional schema-version tracking (additive).
- `.env.example`, `Dockerfile`, CI: add Operator settings, Postgres service.
- `docs/week2/CLAIMS.md`: add Week 3 claims (new root CLAIMS.md is requested by the brief; I will link the two).

## 10. Open decisions (Week 3 blockers I will not silently resolve)
1. **PostgreSQL vs SQLite.** Brief: PostgreSQL. Reality: nothing installed. Proposal: a storage interface with a PostgreSQL implementation run via Docker Compose (psycopg 3) AND SQLite for the fast local test double, both exercised by the same persistence tests; results reported separately. Needs Docker Desktop running.
2. **LangGraph vs own checkpointing.** Proposal: own small checkpointed workflow runner over the operation tables (the exactly-once flow in section 11 of the brief is table-driven anyway), and document LangGraph as not used. Reason: unverified support on Python 3.14 here, and a new dependency would add risk for no rubric gain.
3. **Model provider.** Deterministic scripted provider for evals plus the existing OpenAI-compatible/Anthropic gateway code as live adapters (live calls need a key; none will be fabricated).
4. **Sim Hours scenario authoring** needs the Sim Hours authoring tools and an account. Not available in this session; scenarios will be written as local files and marked NOT SUBMITTED / NOT ADMITTED.
