# WEEK 3 PROGRESS (evidence log; every number below was produced by a run on 2026-12-21)

| Phase | What exists | Evidence |
|---|---|---|
| 3-4 registries, policy, approvals | `src/operator_agent/{models,registries,policy}` | tests/opagent/test_registry_and_policy.py |
| 5 context | `context/builder.py`, recipes in `market/registries/context_recipes.json` | tests/opagent/test_memory_context.py |
| 6 memory | `memory/manager.py` (provenance, supersede, replace, forget) | same |
| 7-8 executor, 5 agents | `agents/executor.py`, `agents/brains.py` (SCRIPTED TEST DOUBLES, not an LLM) | tests/opagent/test_executor_agents.py |
| 9 events, scheduler, heartbeat | `scheduler/events.py` | tests/opagent/test_integration.py |
| 10 market | `market/generate.py` (seed 42): 32 companies, 93 people, 12 scripted personas | tests/opagent/test_market.py |
| 11 mail, calendar, exactly-once | `integrations/{mail,calendar}.py`, `services/exactly_once.py` | test_integration.py |
| 12 Factory Contract v1 | `integrations/factory.py` -> the REAL Week 2 front door (in-process), `services/pilots.py` | test_integration.py, test_journeys.py |
| storage | SQLite + PostgreSQL 17 (`db.py`, `PgDb`) | whole opagent suite on both |

## Results
- Operator suite, both backends (OPERATOR_PG_DSN set, PostgreSQL 17 in Docker): **178 passed**.
- Operator suite, SQLite only (no DSN): 96 passed, 82 skipped (PostgreSQL variants reported as skipped, not passed).
- Week 2 regression after all Week 3 changes: **673 passed, 7 skipped** (same as the baseline in WEEK3_BASELINE.md).

## Bugs the tests found in my own design (fixed)
1. Two specialists shared a trigger, so events went to the wrong agent (now a test forbids shared triggers).
2. A replayed, already-used approval returned "needs approval" instead of deny.
3. Exactly-once treated every exception as a definite failure; an ambiguous outcome (timeout/5xx) could have been retried blindly. Now `AmbiguousOutcome` -> state `unknown`.
4. Quoting a registry price needed owner approval, yet the reply carrying the price did not. Now: quoting an approved price is ACT_AND_NOTIFY; any amount in a message must equal an approved price.
5. Replies to customers were blocked by the 72h outreach spacing rule. Now one reply per inbound message is exempt from spacing/weekly limits.
6. Buying authority was written to two different memory slots, so "unknown" and "confirmed" were both valid. One slot now.
7. Scripted market personas were randomly unqualified, so their scenario never ran. Persona companies are forced to be reachable.

## Known limits (honest)
- The model is a scripted test double. Language-model behaviour is NOT evaluated. No live model call was made.
- The Week 2 build pipeline inside the in-process front door is a no-op stub; tests advance order state. Real Pipeline + live Sim Hours: UNVERIFIED.
- World credentials for `submit_order` are SIMULATED (`SimulatedWorldCredentials`).
- Exactly-once holds only as far as the service supports idempotency/lookup: mail sandbox (key lookup) and Factory (`order_id` idempotent + `order_status` lookup). Real Sim Hours behaviour on a lost response is not verified.
- Context token counts are chars/4 estimates.

## Phases 13-16 close-out (observability, evals, four-week simulation)

Verified with the final code:
- Operator suite: 234 passed on SQLite and PostgreSQL 17 (129s). Without OPERATOR_PG_DSN the PostgreSQL variants skip.
- Evals, k=10, seed 1000 (evals/results/evals_k10.json): every full variant 10/10; every ablation 0/10 (expected to fail; ablations are safeguards switched off, not historical before/after). "all as expected: True".
- Four-week simulation (seed 42): goal 5 qualified calls NOT met (1 of 5). 3 pilots live, 0 messages after opt-out, crash after Factory acceptance reconciled with no duplicate submit.
- Week 2 regression (673 passed) last run after phases 3-12; Week 2 code untouched since. Re-run at phase 19.
- Limits unchanged: scripted test-double brains, no live model call, Factory build pipeline is a stub in-process, Sim Hours not submitted.

## Phases 17-20 (documentation, deployment, Sim Hours files, final checks)
- Documentation written from evidence: README (Week 3 section), OFFER, RULES (13 rules), ARCHITECTURE, CONTEXT, AUTONOMY, FAILURES, RESULTS, CLAIMS, docs/week3/DEMO.md. RESULTS.md and FAILURES.md are rendered by `scripts/make_reports.py` from the result files; `tests/opagent/test_docs.py` fails if OFFER/CONTEXT drift from the registries or if RESULTS/FAILURES are stale. That test caught two real mismatches while writing OFFER.md.
- Service: `src/operator_agent/api/app.py` (healthz, readyz, bearer-authenticated kill switch and reports, startup checks, JSON logs, graceful shutdown). Tests in `tests/opagent/test_service.py`.
- Docker: `Dockerfile.operator` built; container run against PostgreSQL; unauthenticated kill-switch call returned 401, authenticated engage worked, `docker stop` shut down cleanly (exit 0). `docker-compose.yml` passes `docker compose config` but was not brought up as a stack. First build attempts failed because Debian already has a group named `operator`; the user is now `opagent`.
- Sim Hours: `simhours/operator_world.json` (30 components, 4 groups, 6 scenarios), structural validation only. NOT SUBMITTED, NOT ADMITTED.
- Finding while writing RESULTS: prospect c007 has a live pilot but opted out afterwards, so pilot status notices are blocked (R01). Recorded as an open owner decision.
- Final regression: operator suite 254 passed (SQLite + PostgreSQL 17); Week 2 suite 673 passed, 7 skipped, 0 failed. Only tracked files changed: .env.example, .gitignore, README.md, requirements.txt.

## Sales and Scheduling agent (added after the second version of the brief listed five specialists)
- New `agent-sales` (registry entry, `sales` context recipe, scripted brain, `record_decision` tool, `sales_review` event). Conversation now only records intent; the record publishes `sales_review`, the Lead routes it to Sales, which evaluates readiness, requests discount approval, books meetings and records the commitment.
- Tests updated for the split (helpers run the hand-off); new Sales tests; new eval E16 (full 10/10, ablation 0/10); S5's eager double moved to the Sales agent.
- Results: operator suite 269 passed (SQLite + PostgreSQL 17); evals k=10 all as expected; 4-week sim re-run: goal still 1/5, 3 pilots, 0 sends after opt-out; messages sent 60 -> 59 and c010's slot moved a day (cause of the single-message delta not traced).

## Pre-push review and follow-up fixes
- Reviewed commit 1413d63 from a clean `git archive`: Week 2 673 passed/7 skipped; operator 269 passed (SQLite + PostgreSQL 17); evals k=10 identical to the committed results.
- Simulation delta (60 -> 59 messages, c010 slot Jan 13 -> Jan 12) reproduced by emulating the pre-Sales flow (exactly 60 messages, Jan 13): two injected mail outages hit different messages because send order within the day changed. This exposed a pre-existing bug: failed follow-ups were never re-raised. Fixed (bounded retry on transient send error only) with regression tests; the first fix attempt over-retried (18 replayed duplicates) and was narrowed before commit. The 4-week figures are unchanged by the fix.
- Doc errors fixed: AUTONOMY trace-row count (515 -> 542) and the source of its policy counts.

## Database hardening (uncommitted at time of writing)
Gaps from the database audit and their fixes: (1) unique index + compare-and-set writes for memory slots (migration 005); (2) PostgreSQL reconnect, timeouts, restart policy; (3) atomic migrations under an advisory lock; (4) `OPERATOR_PG_*` fields for any password; (5) business and operational memory as scoped records (`memory/sync.py`); (6) `docs/week3/BACKUP_RESTORE.md` + `scripts/operator_backup.py`. Verified: operator suite 312 passed with PostgreSQL 17 (183 passed + 129 PostgreSQL variants skipped without it); Week 2 673 passed, 7 skipped; evals k=10 all as expected; 4-week figures unchanged; compose stack run with an awkward password, in-place restore and connection-drop recovery checked by hand.

## Final review corrections (uncommitted at time of writing)
- Memory writes retry only UNIQUE violations; permanent errors (invalid scope etc.) surface unchanged. Registry publish follows the same rule.
- A derived-memory (memsync) failure no longer stops the heartbeat: it is traced (`memory_sync_failed`), audited, logged and shown as a risk.
- Migration advisory-lock wait is bounded (60s default). Snapshot manifests verify byte for byte (`scripts/verify_manifest.py`, `.gitattributes -text`, files written as exact bytes).
- Docs: migration 005 rollback procedure and compatibility limit, Compose `$$` escaping, claims table sorted and row 13 corrected.
- Verified: operator 338 passed with PostgreSQL 17 (198 passed + 140 PostgreSQL variants skipped without it); Week 2 673 passed, 7 skipped; evals k=10 all as expected; mutation checks confirmed the new regression tests fail when the fixes are removed.

## Live-model shadow run (uncommitted at time of writing)
Six agents on `deepseek/deepseek-chat` via OpenRouter, simulation only. Final run: 39/39 scenario runs, 147/147 checks, 0 invariant violations, $0.0665 over 123 calls. Prompt contract and two checks were changed after failures (history in docs/week3/LIVE_MODEL_SHADOW_RUN.md). Key finding: opt-out depends on the model classifying the message. Validation: operator 389 passed (PostgreSQL 18.1 + SQLite), 249 passed + 140 skipped (SQLite only), Week 2 673 passed/7 skipped, evals k=10 all as expected, launcher check OK.

## Deterministic opt-out and strict S02 (uncommitted at time of writing)
`services/optout.py` records clear opt-outs before any agent or model runs (policy R01 applies at once, pending follow-ups cancelled, traced; ambiguous wording is not recorded). S02 now fails on silence, requires an explicit unsupported/unavailable/not-verified statement and forbids future promises. New live evaluation `shadow_run_5_optout_s02_strict` (contract v5): 39/39 runs, 153/153 checks, $0.0652; the previous 39/39 run (`shadow_run_4_final`, contract v4) is unchanged and would have failed S02 in 2 of 3 runs under the strict criteria. Validation: operator 473 passed (PostgreSQL 18.1 + SQLite), 320 passed + 153 skipped (SQLite only); evals k=10 all as expected (adds E17); Week 2 672 passed, 7 skipped, 1 failed (identified flaky relay timing test).

Detector review fix: the first version wrongly confirmed 8 of 9 qualified messages (time limits, conditions, redirects, channel switches, scoped requests) as permanent opt-outs; fixed with a qualifier guard and extra clear wordings (47/47 clear confirmed, 0 of 27 ambiguous/qualified confirmed, 0 of 9 ordinary flagged, on my labelled sample). Operator suite now 510 passed (PostgreSQL 18.1 + SQLite), 355 passed + 155 skipped (SQLite only); evals k=10 all as expected.

Pre-commit verification: operator suite 510 passed on PostgreSQL 17.11 and on PostgreSQL 18.1, 355 passed + 155 skipped on SQLite; Week 2 relay flake measured (see CLAIMS.md): identical code and tests to main, 2/47 file runs failed on the working tree vs 0/42 on a clean main copy, single-test runs 0/27; opt-out sample 47/47 confirmed, 0/27 ambiguous confirmed, 0/9 ordinary flagged (8 messages + the empty message); 192 intercepted actions, all simulated.
