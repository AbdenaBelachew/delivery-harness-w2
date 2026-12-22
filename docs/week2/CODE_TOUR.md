# Code tour: one order, end to end

Read this with the tree open. Every claim names a file; what has and has not run live is in `docs/week2/CLAIMS.md`.

## 1. Discovery and the mold
`delivery/discovery.py::discover` asks the client's people (`World.ask`), at most 60 questions, never the same question twice to the same person, and stores every Q&A in `discovery_log` (`qa:<id>`). `_build_mold` turns distinct facts into `Requirement`s (`delivery/mold.py`). A requirement must carry `qa:` evidence, or an explicit `Default` (with reason and risk), or be marked `unknown`; `Mold.validate()` rejects anything else. A change order never edits a mold: `Mold.next_version` makes version N+1 whose new requirements list the ids they `supersedes`.
Worked example from a logged conversation: `python scripts/mold_from_conversation.py conversations/halden-order-1.json conversations/halden-change-1.json` writes `molds/prod-halden-order-1.v1.json` (33 requirements, rules R1-R12 cite `qa:26`) and `.v2.json` (the holiday change supersedes R1, R2, R10 only). These are offline reconstructions; the live Halden run used the built-in RefundDesk and wrote no mold row.

## 2. Build stages, commits, issues
`delivery/pipeline.py::Pipeline.run_order` runs MOLD, ANALYSE, PLAN, IMPLEMENT, REVIEW (model stages through `_model_stage`), then EVALUATE, EXAMINE, RELEASE (deterministic). `delivery/repo.py::ProductRepo` makes one git repo per product under the author identity `delivery-harness <harness@localhost>` (line 132). `create_issue` writes `issues/NNN.md`; each commit carries the trailers `Product-Id`, `Product-Version`, `Issue`, `SimHours-Run`, `Stage`. Writes cannot escape the repo or touch `.git`.
Tracing a commit: `python scripts/trace_commit.py <repo> <sha> <harness.sqlite3>` prints the trailers, the issue, the `stage_ledger` rows for that run or SHA, the `releases` row and routing changes, and says `NOT RECORDED` for any missing link. No generated product commit exists yet, so there is nothing real to trace; the script is covered by `tests/test_offline_evidence_tools.py`.

## 3. Checks and the gate
Checks are produced by `verification/independent_examiner.py` in a directory outside the product repo. Builders only see `sanitize(results)`: id, category, passed (`verification/examiner.py`). `release_gate` blocks on: no checks, any failed or critical check, no security check, a money check run fewer than twice, an unknown requirement, a requirement no check covers. The builder's own REVIEW "approved" is not an input. `verification/mutation.py` plants AST mutants; the gate needs a 0.70 kill rate, so weak checks cannot pass. Boundary limits: `checks_boundary/README.md`, `docs/week2/SECURITY.md`.

## 4. Routing and cost
`delivery/routing.py::Router` maps (criticality, stage, retries) to a label, `strong` or `cheap`; labels map to model ids from configuration. Deterministic work (money arithmetic, dates, dedup, rules) uses no model. `change_route` records previous model, new model, reason and measured effects, and `persist` writes `routing_changes`. Every model attempt, including failures, writes a `stage_ledger` row and a `ledger/<product>.jsonl` line with tokens, cost, `cost_basis` (`table` or `placeholder`) and duration. Budget is reserved atomically before each call (`_reserve`).
**Measured so far: nothing.** No generated run has happened, so `ledger/` is empty and `docs/week2/RESULTS.md` shows 0.000000 USD meaning "none recorded". There is no routing change and no measured saving. The initial routes (PLAN and high criticality strong, the rest cheap) are assumptions to be tuned once real rows exist.

## 5. Deploy, traffic, rollback
`delivery/process_deployer.py` starts the new version as a child process, health-checks it, switches traffic, and keeps the old version serving if the new one is unhealthy (`tests/test_deployer.py`). `deploy-procedures/` holds the live deploy and rollback scripts.

## 6. Front door
`api/main.py` implements Factory Contract v1 (`describe`, `submit_order`, `order_status`, `deliver`) with idempotency by `order_id` and `request_id` (`core/idempotency.py`). `world/relay.py` is the relay transport. `compose.py` picks `refund_desk` (default) or `generated` (`HARNESS_PRODUCT_MODE`).
