# PROGRESS REPORT: Verified Delivery Harness (TRP2 Week 2)

Status date: 2026-12-15. Local test suite: **98 tests passing**.

**Important:** everything below was tested only with test doubles (fake world, fake agents, mocked gateway).
Nothing has run against Sim Hours. The three official documents were not available, so every Sim Hours-specific
shape (contract fields, signature format, rule details, product contract) is an **ASSUMPTION** and is marked
UNVERIFIED in `IMPLEMENTATION_STATUS.md` and `CLAIMS.md`.

---

## 1. What is done

| # | Step | Result | Main files |
|---|---|---|---|
| 1 | Project scaffold | Dockerfile (linux/amd64, `$PORT`, not yet built), `.env.example`, `requirements.txt`, SQL migrations 001-005, `ledger/`, `conversations/`, `deliveries/` folders | `Dockerfile`, `migrations/` |
| 2 | Audit documents | Honest audit of an empty repo, status table, gap analysis, development plan, claims table | `AUDIT.md`, `IMPLEMENTATION_STATUS.md`, `GAP_ANALYSIS.md`, `DEVELOPMENT_PLAN.md`, `CLAIMS.md` |
| 3 | Authentication | Bearer token + HMAC-SHA256 over raw body, constant-time compare, timestamp freshness | `src/harness/auth.py` |
| 4 | Refund policy engine | Rules R1-R4, R8-R12 as stated in the master prompt; v2 holiday change (45-day window, $150 threshold, 10% late bonus) applied only to tickets opened after the change; **R5, R6, R7 implemented on assumptions** | `src/harness/policy.py` |
| 5 | Durable idempotency + approvals | SQLite unique-key exactly-once; approval request never moves money; duplicate events ignored; expiry; survives restart | `idempotency.py`, `approvals.py`, `db.py` |
| 6 | Factory front door | `describe`, `submit_order`, `order_status`, `deliver` (assumed shapes), auth on every call, duplicate orders never reprocessed, deliver is exactly-once and records the serving version | `src/harness/main.py` |
| 7 | Mold + discovery engine | Topic-driven questions to client people, max 60, no repeats, retry/backoff, durable resumable Q&A log, conversation files, traceable mold (evidence or marked default), change orders create a new version | `mold.py`, `discovery.py`, `world.py` |
| 8 | Build pipeline | ANALYSE / PLAN / IMPLEMENT / REVIEW (model, routed) + EVALUATE / VERIFY / RELEASE (deterministic); bounded retries, budget guard, stage ledger, real git repos with traceable commits, push to remote, atomic order claim | `pipeline.py`, `agents.py`, `routing.py`, `repo.py` |
| 9 | Independent examiner + mutation tests | Checks generated from the mold, stored in a separate repo, run in a sandboxed subprocess, release gate (coverage, security, money checks run 2x+), AST mutation testing with planted-bug records | `independent_examiner.py`, `mutation.py`, `examiner.py`, `contract.py` |
| 10 | Process deployer | Each product version runs as its own process; blue-green switch, rollback, crash restart, drain before retire, recovery after harness restart; no dropped requests in the switch test | `process_deployer.py`, `registry.py` |
| 11 | Evidence generators | `RELEASES.md`, `RESULTS.md`, `deliveries/<run>.csv` generated only from database rows, cross-checked against ledger files, git and conversations; tampering is detected | `evidence.py` |

Test files: `test_auth`, `test_core`, `test_policy`, `test_front_door`, `test_pipeline`, `test_examiner`,
`test_deployer`, `test_evidence`.

---

## 2. What is NOT done

**Needs the official documents or Sim Hours access**
- Exact Factory contract v1 shapes, signed-message format, delivery deadline handling, `run_id` field name.
- Real details for R5 (shipping), R6 (refund/credit cap), R7 (incomplete returns), label fee, kit formula.
- Official rubric wording (GAP_ANALYSIS uses the categories from the master prompt).
- HTTP client for the world tools (`world_brief`, `world_ask`, `report_change_live`): endpoints not invented.
- Registration in Sim Hours and the official contract check.
- Real model-gateway run: prices, model ids and request format are placeholders.
- Docker image build and the sandbox end-to-end run.

**Engineering gaps**
- No CPU/memory limits; no OS-level isolation of builders or product code (separation is by folders, env and copies).
- Leftover product processes are not cleaned up if the harness is hard-killed.
- Deliver deadline is not enforced; requests stuck in flight are answered `deferred`, not reconciled.
- Remote repository creation; issues are local files only.
- Every change order rebuilds everything (no targeted rebuild).
- Mutation testing is Python-only and capped at 25 mutants; 0.7 pass threshold is a judgement.
- Discovery uses fixed question templates (no model follow-ups).
- Routing-change effects are stored only if measured values are supplied.

**Documents still stubs or hand-written**
- Root `RELEASES.md` and `RESULTS.md` are placeholders until a real run; regenerate with
  `PYTHONPATH=src python -m harness.evidence --db <workdir>/harness.sqlite3 --workdir <workdir> --out .`
- `README.md`, `DESIGN.md`, `CLAIMS.md` need final content from a real run.
- `conversations/` and `ledger/` are written into the work directory and must be copied into the submission repo.

---

## 3. Next steps

1. Provide the three official documents -> reconcile every assumption (auth, contract, rules, product contract).
2. Provide Sim Hours credentials -> Docker build, real gateway/world run, sandbox end-to-end test.
3. Run a real-model trial of the builders and examiner; measure real cost and routing effects.
4. Generate the evidence files from the real run; finalise `README.md`, `DESIGN.md`, `CLAIMS.md`.
5. Do a line-by-line check against the three submission rubrics.

---

## 4. How to run what exists

```
pip install -r requirements.txt
PYTHONPATH=src python -m pytest -q tests       # Windows PowerShell: $env:PYTHONPATH="src"
```
Estimated scores are not official Sim Hours scores; anything depending on the Sim Hours environment is **UNVERIFIED**.

## Reconciliation with the official brief (interim + finals)

Done (107 tests pass):
- Signing: Standard Webhooks (`webhook-id`, `webhook-timestamp`, `webhook-signature: v1,<b64 HMAC>` over `<id>.<ts>.<body>`, `whsec_` key, 5-min skew). Replaces my assumed scheme.
- Policy R1-R12 now follows the official text: $8 label fee, R2 reject after day 60, R3 1-year defects with refund fallback, R5 merchant error, R7 15%, R10 on credits too, R11 open dispute, R12 rounding. All ten official examples (E1-E10) and the change-order figures ($172 needs approval, $167.20 credit) are tests.

NOT done / differs from the contract (must fix before any Sim Hours run):
- Front door is REST POST; contract requires an MCP server over Streamable HTTP (tools describe, submit_order, order_status, deliver).
- Field names: submit_order (`world{...}`, `kind`), deliver output (`served_by_version`, `summary`), order_status states (queued/discovering/building/testing/deploying/live/failed) and `release` string need mapping.
- No world MCP client (view, ask_person, mark_build_complete, report_change_live) and no scenario-service tools; no approval.decided / refund.settled webhook receiver at the release webhook_url.
- Env vars for the sandbox image: SIMHOURS_MODEL_*; check config.py names. Docker image still not built (Docker Hub 429).
- Deduplicate on webhook-id (SeenIds) not yet wired; deliver deadline 120s; Friday commits must be dated after Friday 06:00 UTC.

## Built-in deterministic refund desk (done)
- `services.py` (typed access to helpdesk/payments/teamchat tools), `refund_desk.py` (RefundDesk: policy.decide on order facts, approvals, idempotent side effects, prompt-injection-safe interpreter), `builtin.py` (provisioning: v1, change orders parsed from the request text, recover after restart), wired as the container default (`main.default_app`).
- 27 new tests (E1-E10, approval flow incl. duplicate/rejected/mismatched events, 503 defer then resend, injection, change order cutover, concurrency, full shift through the MCP door).
- UNVERIFIED guesses to confirm against the real world's `tools/list` schemas: ticket.created payload shape (ticket_id), ticket/order/line field names, amount unit (dollars default, HARNESS_AMOUNT_UNIT=cents), tool argument names, approval channel arg.
- Not a generated product: no commit/repo; release record sent without commit_sha. Must be disclosed in CLAIMS.md.

## Relay transport (done, unverified against real relay)
- `relay.py` RelayWorker: outbound long-poll (endpoint_inbox_next -> endpoint_inbox_ack -> endpoint_reply), kinds call/health/probe/webhook, 2 pollers + 8 workers, re-offered message_id gets the same stored reply (no rerun), 64 KiB output cap, backoff on relay errors, key never logged. Enabled by `HARNESS_RELAY_URL` (https://<host>/api/mcp/relay) + `HARNESS_RELAY_KEY` (swrelay.v1...); HTTPS door still works alongside.
- main.py now exposes one tool dispatcher and one webhook dispatcher shared by /mcp, /webhooks and the relay.
- UNVERIFIED: relay item field names/envelope (tool|name, arguments|input|args, body|payload|event, product_id) and run_webhook_send arguments.
