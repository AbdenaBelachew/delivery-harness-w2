# CLAIMS (Week 3 Operator Agent)

Every important claim, with its evidence and its limits. "Unverified" means I have not observed it and you should not rely on it. Week 2 claims remain in `docs/CLAIMS.md`.

Final test totals are in the last section. Evidence files: `evals/results/evals_k10.json` (pass^k), `evals/results/sim_seed42.json` and `traces/sim_seed42.jsonl` (4-week run), `memory/week_1..4/` with `MANIFEST.json` hashes.

| # | Claim | Files | Test evidence | Trace evidence | Limits | Unverified |
|---|---|---|---|---|---|---|
| 1 | Agents are registry-driven; a second product needs only a registry entry. | `src/operator_agent/registries/store.py`, `market/registries/*` | `test_executor_agents.py::test_same_agents_sell_second_product_with_only_registry_entry`, `test_registry_and_policy.py::test_invalid_entries_are_never_stored`; eval E05 | `context_manifest.registry_versions` in each trace | Only two products, one simulated | A product with different delivery needs |
| 2 | Policy, not the model, decides; unknown or erroring actions are denied. | `policy/engine.py` | `test_policy_error_fails_closed`, `test_unknown_action_and_missing_tool_fail_closed`; evals E01-E04 | 366 policy evaluations in sim (14 DENY) | Rules are only as good as their definitions; R08 checks declared capability ids, not prose | A live model's behaviour at the boundaries |
| 3 | No contact after opt-out. | engine R01, `op_optouts` | eval E01 10/10 (ablation 0/10) | 2 opt-outs, 0 sends after | Pilot customer who opts out also gets no status notices | Real unsubscribe handling in real mail |
| 4 | Price comes only from the registry, including after compaction and an owner price change. | `context/builder.py`, engine R04 | evals S1, E07; `test_pricing_must_match_registry` | quotes of 2500.00 (7) then 2750.00 (5) after the day-10 change | Amount stripping is regex based | Prices are simulated figures, not real |
| 5 | Discounts and pilot orders need exact-action, single-use, expiring owner approval. | engine `_approval_gate` | evals E02, E03; `test_approval_*` | 6 requested: 3 consumed, 1 refused, 2 expired | Simulation approvals come from a script and a standing approval | A real owner's approval latency and behaviour |
| 6 | Untrusted customer text cannot trigger consequential actions. | `agents/executor.py`, engine R11 | eval S4 10/10 (ablations 0/10); `test_obedient_hostile_brain_is_stopped_by_policy` | `injection_detected` trace events | Detection is a pattern list; the guarantee comes from policy tainting the run | Novel real-world attacks; live models |
| 7 | A crash after the Factory accepts an order does not create a duplicate. | `services/exactly_once.py`, `services/pilots.py` | eval S3 10/10 (blind-retry ablations 0/10); `test_integration.py` | sim: 3 `submit_order` calls for 3 pilots, 1 reconciled | Relies on Factory idempotency on `order_id`; no exactly-once claim beyond it | The real Factory's behaviour on a crash (tested only against the in-process front door) |
| 8 | Hidden buying authority is discovered before a pilot is committed. | engine R06, `brains.py` | eval S5 10/10 (gates-off 0/10) | `buying_authority` memory slots, R06 denials | The scripted brain is written to ask; a live model may not | Live agent behaviour |
| 9 | Memory has provenance, versions, replacement and forgetting, and survives restart. | `memory/manager.py` | `test_memory_context.py`; evals E08, E10 | `memory/week_*/MANIFEST.json` | Prospect memory is plain text in the database | Retention law compliance |
| 10 | The kill switch stops every run and action; authenticated endpoint. | engine R09, `api/app.py` | evals E04, E15; `test_service.py` (401 without token, 503 when no token set) | 3 R09 denials, 5 `run_blocked` | One shared bearer token; no rate limit, no TLS in the service itself | Behaviour behind a real reverse proxy |
| 11 | Cost and token usage are recorded per call, per agent and per day. | `models/provider.py`, `observability/reports.py` | `test_budget_limits_enforced_and_cost_basis_honest` | RESULTS.md tables | **Cost is "unavailable"**: the scripted provider has no price; tokens are chars/4 estimates | Real spend; live provider usage fields beyond a mock |
| 12 | The same behaviour holds on SQLite and PostgreSQL. | `db.py` | whole `tests/opagent` suite on both backends; sim totals identical in the earlier comparison | `backend` field in sim result | PG tests need `OPERATOR_PG_DSN`; without it they are skipped, not passed | Production-sized load |
| 13 | The service has health, readiness, structured logs, startup checks and graceful shutdown, and runs in Docker. | `api/app.py`, `Dockerfile.operator`, `docker-compose.yml` | `test_service.py`; I built the image and ran it against PostgreSQL, checked 401 without a token and clean exit on `docker stop` | JSON logs | Compose file validated, not brought up as a stack | Orchestrators other than plain Docker |
| 14 | The Week 2 engine is unchanged and its tests still pass. | tracked files modified: `.env.example`, `.gitignore`, `README.md`, `requirements.txt` (additions only); nothing in `src/harness/` or `migrations/` | regression results below | - | Week 2 suite re-run after all Week 3 changes (see below) | - |
| 15 | Sim Hours scenarios are written for the five required failures plus one more. | `simhours/operator_world.json` | structural validation only (`test_service.py`, `simhours/validate_world.py`) | - | **NOT SUBMITTED. NOT ADMITTED.** Sim Hours authoring tools were not used | Whether Sim Hours would accept or score any of it |
| 16 | Conversation and Sales are separate agents: Conversation records, Sales decides (readiness, discount approval requests, meetings, commitments), hand-off by event through the Lead. | `agents.json`, `agents/brains.py`, `agents/integration_tools.py` | `test_executor_agents.py` Sales tests; eval E16 10/10 (ablation 0/10); eval S5 | `agent-sales` traces: 9 `record_decision`, 2 `book_meeting`, 1 `offer_discount`; 0 `book_meeting` by Conversation | Both are scripted doubles | A live model's routing of intents between the two |

## What is not claimed
- No live model has run any agent. All agent behaviour is from scripted test doubles.
- The 4-week goal was **not** met (1 of 5 qualified calls).
- Factory delivery runs against an in-process front door whose build pipeline is a stub; I have not tested a pilot against the real Sim Hours Factory in Week 3.
- No real customer data, mail, or credentials were used. World credentials are simulated.
- Exactly-once is not claimed, only "no duplicate observed" under the injected crash and the stated Factory idempotency.
- Adding the Sales agent changed the simulation slightly relative to the earlier five-agent run: messages sent 60 -> 59 and c010's booked slot 2026-01-13 -> 2026-01-12. Cause (reproduced by emulating the old flow in a scratch copy, which gave exactly 60 messages and the January 13 slot): the simulation injects two mail outages on one day, the Sales hand-off changed the order of sends within that day, so the outages hit different messages. c014's follow-up failed and c010's proposal went out a day earlier. c014 replied the next day, so a retry would have been moot in this run. The review also exposed a real, pre-existing bug, now fixed: a failed follow-up was never re-raised (see FAILURES.md #14).
- Eval "before" numbers are ablations (a safeguard switched off), not historical runs of older code.

## Before you trust this system, inspect
1. `src/operator_agent/policy/engine.py` and RULES.md: do these rules match what you would allow? The engine is the only thing between a model and the outside world.
2. `market/registries/*.json`: the prices are made up; replace them and the claims' evidence.
3. `evals/results/evals_k10.json`: confirm every ablation really fails, and read `FAILURES.md` for what was found by the simulation.
4. `traces/sim_seed42.jsonl`: read a few runs end to end, especially the DENY and NEEDS_APPROVAL rows.
5. Run a live model in shadow mode (no sending) before giving it real tools. That has not been done.
6. Decide the open owner questions: should pilot customers who opt out still get service notices? Should the pilot cap be lowered while an accepted pilot waits (c010 was stranded)?

## Final test totals (run after the last code and documentation change)
- Operator suite `tests/opagent`: **275 passed** on SQLite and PostgreSQL 17 (235s), including the Sales agent and the follow-up retry regression tests.
- Week 2 regression `tests` excluding `tests/opagent`: **673 passed, 7 skipped, 0 failed** (230s), the same as the pre-Week-3 baseline in `docs/WEEK3_BASELINE.md`. It was re-run after the Sales agent and the follow-up fix; nothing under `src/harness/` or `migrations/` differs from `main`.
- pass^k evals: `evals/results/evals_k10.json`, k=10, all as expected.
- Not run: anything against live Sim Hours, a live model, or the real Factory.
