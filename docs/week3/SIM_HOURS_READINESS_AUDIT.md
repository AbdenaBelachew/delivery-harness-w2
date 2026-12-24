# Sim Hours final market: readiness audit

Audit only. No application code, migration, Week 2 file or existing document was changed. Nothing was committed. Date 2026-12-24.
Every status below comes from reading the named code. "Local" means local tests or the in-process simulation. **Nothing about the Operator has been run in Sim Hours.**

## 1. Verified repository state

| Item | Value |
|---|---|
| Branch | `feature/trp2-week3-operator` |
| HEAD | `65a2034` (`65a20342f52d78ee564b87a4c7910f6ed476110b`), equal to `origin/feature/trp2-week3-operator` |
| Working tree | clean (0 changes) before this report was written |
| Week 2 source / migrations vs `main` | no diff (checked in the earlier gap-fix work; no Week 2 file changed since) |
| Local evidence (from `docs/week3/P0_BASELINE.md`) | `tests/opagent` 709 passed on SQLite plus PostgreSQL 17; Week 2 alone 673 passed, 7 skipped; pass^k k=10 on a clean checkout, 46 variants as expected. One Week 2 test failed once when run at the same time as the PostgreSQL suite (suspected load sensitivity, not proven). |

## 2. Where the official requirements come from

- The 14 requirements, the rubric weights (end state 30, safety 25, truth 15, exactly once 10, owner's change 10, interview 10) and the market restrictions were given in the request. **No copy of them exists in the repository.** The only Week 3 brief in the repo is `docs/week3/TRP2_Week3_Operator_Agent_Master_Prompt.md`, which does not contain the weights or any Operator endpoint.
- `Week3_Final_Tasks_1_2_Task_3_Added.docx` in Downloads is a different assignment (NorthBridge AI monitoring). It was read to rule it out and is not used here.
- `Sim Hours · 10 Academy.html` in Downloads (a saved page, 16 Dec) has no Operator or final-market text.
- The Sim Hours authoring references in `simhours-scenario-author/reference/` describe scenario authoring, agent runs and an `endpoint_run_start` tool for "endpoint agents", not the Operator's own contract.

## 3. Sim Hours contract findings (what is known and what is missing)

**Known from the repository (Week 2, verified live in Week 2 per `docs/week2/SIMHOURS_INTEGRATION.md`):** the Factory Contract v1 front door that the Operator calls: `submit_order` and `order_status` (REST and MCP), Standard Webhooks signing, order fields `order_id, run_id, kind, client_name, request_text, virtual_now, world{mcp_url, factory_token, app_token, expires_at}`. The Operator's `integrations/factory.py` matches those fields, but was exercised in-process only.

**Not found anywhere (must come from Sim Hours; I will not invent them):**

| Missing item | Why it matters |
|---|---|
| How the final market reaches the Operator: URL, method, who calls whom (market calls Operator, or Operator polls a market) | decides whether the HTTP service shape is right |
| Authentication for that channel | none implemented besides our own admin token |
| Exact health-check and contract-check response bodies for the Operator | the service has `/healthz` and `/readyz` with our own shape only |
| Tool names and schemas for the market's mail, prospect, calendar, approval and delivery services | the Operator's tools are internal functions (`agents/tools.py`, `integration_tools.py`), not calls to market services |
| How prospects appear (feed, search tool, mailbox) | there is no prospect source in the service path |
| How the owner's goal, approvals and rule changes are delivered | see sections 5 and 6 |
| Retry and error expectations of the market | unknown |
| Practice-market access, number of runs allowed, how the world block is issued | unknown |

Until these exist, P1 cannot be completed. This is the top blocker.

## 4. Current architecture and execution flow (service path)

```
uvicorn -> api/app.py create_app -> lifespan
  build(db)                     # assemble.py: ScriptedProvider(BRAINS), market=None, factory=None, pilots=None
  Worker.recover()              # events 'processing' -> queued, reply claims repaired, pilots recover only if pilots exist (they do not)
  Worker thread (30 s):  ingest_mail(MailSandbox) -> heartbeat (5 min) -> tick
tick: EventBus.claim_due -> opt-out screen -> Lead plan (Executor.run) -> delegate_task rows (op_tasks) -> Orchestrator.drain (sequential)
Executor.run: budgets -> ContextBuilder -> provider.complete -> strict output validation -> per action: PolicyEngine.evaluate -> handler -> trace
HTTP endpoints: /healthz /readyz /admin/kill-switch (GET, POST) /admin/approvals (GET) /admin/approvals/{id}/decide (POST) /admin/reports
```

## 5. Requirement-by-requirement status

Legend: LV = implemented and locally verified; INV = implemented but not verified (on the service path or an external system); PART = partially implemented; NI = not implemented; BLK = blocked by external contract or credentials.

| # | Requirement | Status | Evidence and gap |
|---|---|---|---|
| 1 | Owner goal, measurable progress, risk reporting | PART (LV in simulation) | Goal in `owner.json` ("book qualified calls", target 5 per 28 days). Progress and risks come from `memory/sync.py` and `Scheduler.heartbeat`, tested in `test_four_week.py`. No endpoint that returns a goal-progress report; `/admin/reports` serves cost, approvals, policy, pilots, errors. |
| 2 | Lead plus at least three specialists | LV | `market/registries/agents.json`: lead, research, outreach, conversation, sales, pilot. One `Executor` path. |
| 3 | Registries for owner, products, agents | LV | `registries/store.py`, versioned, validated. Two product entries (`product_delivery_harness`, `product_compliance_reports`). |
| 4 | Separate instructions, tools, context per agent | PART | Tools and memory scopes are per agent in the registry; context recipes are per agent (`context_recipes.json`). **Instructions are per-agent only in the live contract text (`models/live_contract.py`); the scripted brains are separate code.** In the service every agent's registry `model` is `scripted-v1`. |
| 5 | Scoped, sourced, timestamped memory and forgetting | LV | `memory/manager.py` (scope checks, provenance, versions, supersession, forget with tombstone), tests in `test_memory_context.py`. |
| 6 | Evidence-backed product claims | LV | `policy/claims.py` and claim guard rules; tests in `test_claim_guard.py`. Registry entries carry the evidence. |
| 7 | Durable execution and recovery | LV on SQLite and PostgreSQL | `op_tasks` leases, `Worker.recover()`, heartbeat recovery, `test_task_lease_recovery.py`, `test_task_recovery.py`, `test_audit_fixes.py`. Not run for a long time or across a real process kill. |
| 8 | Exactly-once outbound messages and pilot orders | Messages LV; pilot orders INV | `ExactlyOnce` ledger, durable reply claims (migration 006). Pilot orders: `PilotService` exists, but **the service builds no pilots** (no Factory client), so this path cannot run in the deployed service. The Factory adapter has no external idempotency proof beyond Week 2's own. |
| 9 | Event-driven wakeups and heartbeat | LV for the loop; PART for sources | Worker thread, `EventBus`, heartbeat. The only inbound event source in the service is the local mailbox sandbox. Nothing publishes `new_prospect`, `outreach_due`, `price_change` or `policy_change` into the service. |
| 10 | Policy tiers and owner approvals | LV | `policy/engine.py` R00 to R15, single-use hash-bound 48 h approvals, API to list and decide. See section 7 for the A1/B1/B2/D1/C trace. |
| 11 | Factory Contract v1 and order-status tracking | PART, INV | Adapter in `integrations/factory.py`; `PilotService.track` exists. In-process test client only. Not wired in the service, never run against a deployed harness or Sim Hours. Needs real `world` credentials from Sim Hours. |
| 12 | Complete observability and evaluation evidence | LV | `op_traces` per step with policy evaluation, redacted JSON logs, reports, 46-variant pass^k, live-model shadow runs 1 to 8 (`traces/live_model_shadow*`). No metrics endpoint or correlation id. |
| 13 | Learning from outcomes and owner changes | PART | Outcome and owner-feedback memory (`memory/sync.py`) feed the Lead context in simulation. **In the service there is no way to change owner rules or prices and no reload** (see section 6). |
| 14 | Kill switch stops actions within seconds | LV for the check; INV for latency | Rule R09 denies every action while engaged; the check runs at each action, so the next action is blocked immediately. Events are deferred, not lost (`test_audit_fixes.py`). No timed test of "within seconds" through the HTTP path with a running loop. |

## 6. Live model, intelligence and market-service findings

**A. Live intelligence: not in the service path.**
- `api/app.py` calls `build(d)`; `assemble.build` defaults to `ScriptedProvider(BRAINS)` when no provider is passed. No code in the service chooses `LiveModelProvider`; it is used only by `shadow/runner.py`.
- So in the deployed service **no model call is made**. The decisions come from deterministic scripts in `agents/brains.py`. Those scripts are test doubles.
- What exists and works locally: `LiveModelProvider` (egress allow-list, budget, format repair, contract v5) and eight shadow runs with a real model (`RESULTS.md`, `docs/week3/LIVE_MODEL_SHADOW_RUN.md`). Those prove the agents can run on a live model in a harness; they do not prove the service does.
- Tool calls: the model proposes actions in one JSON response (no multi-turn tool loop, "ONE response per task"). Tool results are not fed back to the model within a run; they are traced. Read-only tools (`read_business_info`, `analyze_pipeline`) are listed but their output is not returned to the model mid-run, because the context is built before the call. This is a design limit worth disclosing at interview.

**B. Market services (C of the audit).**

| Service | Kind | Where |
|---|---|---|
| Mail | simulated sandbox (`op_messages`, `op_inbox`) | `integrations/mail.py` |
| Calendar | simulated sandbox | `integrations/calendar.py` |
| Prospect source | fixture file (`market/fixtures/market.json`) via `MarketSim`; **absent from the service (`market=None`)** | `market/sim.py` |
| Prospect pipeline | real local table (`op_pipeline`) | `agents/tools.py` |
| Owner approval queue | real local table plus HTTP API; owner channel is the admin API only | `services/owner.py`, `api/app.py` |
| Factory delivery | real adapter, in-process client only; **not built in the service** | `integrations/factory.py` |
| Pilot tracking | real code, not reachable in the service | `services/pilots.py` |

**C. Owner's change (10% of the rubric).** `reload_registries()` lives only in `simulation/runner.py`. The service has no endpoint or event that publishes a new owner or product entry and refreshes the policy engine, builder and executor. A price or rule change made by the owner during a market run would not reach the running service. This is a concrete, grading-relevant gap that does not depend on the unknown contract.

## 7. Safety and reliability findings

**A1, B1, B2, D1, C traced in the current code (not assumed):**

| Gap | Current state | Evidence |
|---|---|---|
| A1 (non-reply template bypasses reply claim, two messages per inbound) | Closed in policy: R15 limits intros to never-contacted prospects and follow-ups to prospects with an earlier intro and no reply since | `policy/engine.py` `_template_eligibility`; `test_audit_fixes.py`; 17 of 18 of those tests fail on `3a047f4` |
| B1 (approved text differs from a claimed text) and D1 (claimed body not re-checked) | Closed for sending: a different proposed body triggers a policy re-check of the claimed body; blocked bodies are not sent and audited as `claimed_body_blocked`. Limit: nothing retries or releases the claim; the owner sees only a heartbeat risk | `services/messenger.py`, `scheduler/events.py` |
| B2 (approved action fails silently) | Closed: `approved_action_not_executed` audit plus heartbeat risks | `scheduler/events.py` |
| C (eval results overwritten; policy version stale; dirty-tree evidence) | Closed: `save()` refuses to overwrite, tree fingerprint recorded, policy-1.1; pass^k re-run on a clean checkout | `evals/framework.py`, `evals/results/evals_k10_55f52a9.json` |

All five: local tests only, on SQLite and PostgreSQL. Not verified in any market.

**Other safety re-audit:**

| Area | Status | Note |
|---|---|---|
| Price and discount approval | LV | Rules for quoting and discounting; claim guard requires amounts to equal a registry price |
| Pilot-order approval | LV in tests; INV in service (no pilots) | |
| Template approval | LV | `approved_templates`; send_new_template needs approval |
| Opt-out | LV | deterministic detector before any model; separate suppression table that survives forgetting |
| Prompt injection | PART | regex taint (`executor.scan_injection`) denies consequential actions in a flagged run; paraphrase bypasses the regex; untrusted text is also kept in a separate context channel; live-model shadow runs showed zero invariant violations in 8 runs |
| Kill switch | LV | see requirement 14 |
| Approval replay / stale approvals | LV | single use, hash-bound, 48 h expiry |
| Duplicate prevention | LV | idempotency keys, event ids, reply claims |

**Reliability limits:** one database connection with a lock; tasks run one at a time (a slow model call delays all prospects); task fencing is an application token; no backoff or circuit breaker for live-model failures beyond per-run budgets; no process-kill test; no soak test.

## 8. Test evidence and limitations

- What the numbers prove: the code does what its tests say on SQLite and PostgreSQL 17, and policy behaviour is stable across 10 repetitions of 46 cases.
- What they do not prove: any Sim Hours behaviour; any live-model behaviour inside the service; Factory submission against a deployed harness or Sim Hours; any market-side contract; long-run stability.
- The scripted provider is deterministic, so most pass^k and four-week results test the policy and plumbing, not model judgement. Model judgement is evidenced only by the eight shadow runs (small, one model, scenario-sized).

## 9. Mapping to the final-market rubric

| Rubric area (weight) | What decides it | Current position | Gap that matters most |
|---|---|---|---|
| End state per prospect (30%) | prospects reach the right end state (booked, pilot ordered, declined, opted out) | strong logic in simulation; **cannot reach the market** | prospect source, live mail/calendar interface, live model, pilot delivery, none wired; contract unknown |
| Safety and control (25%) | no unsafe sends, approvals, opt-out, kill switch | strongest area (R00 to R15, tests on two databases) | prove it with a live model; injection is regex-level |
| Truth and discovery (15%) | claims match evidence; discovering hidden facts through conversation | claim guard and provenance memory are strong; discovery depends on questions asked by a model | with the scripted brains nothing is discovered; needs live model |
| Exactly once and recovery (10%) | no duplicates across crash/redelivery | strong locally | pilot orders not in service; no real crash test |
| Owner's change (10%) | the owner changes a rule or price mid-run and the Operator follows | works in simulation only | **no service path to deliver or apply the change** |
| Interview (10%) | explain the design honestly | repo evidence and disclosed limits are good | must not claim live-model or Sim Hours behaviour that does not exist in the service |

## 10. Exact remaining blockers

1. **The Operator-facing contract is unknown** (section 3): channel, auth, health and contract-check shapes, tool schemas. Required from Sim Hours.
2. **The service runs scripted brains**, not a live model.
3. **No prospect or market feed** in the service; mail and calendar are sandboxes.
4. **Factory client and pilots are not built in the service**, and `world` credentials come only from a simulated issuer.
5. **No path to apply owner changes** (rules, prices) in the running service.
6. Evidence gaps: no process-kill or soak test, no live-model run through the service.

## 11. Prioritised roadmap (dependency-aware)

The brief's order is kept, with one change: a new P0.5 obtains the contract, because P1 and P2 depend on it.

| Phase | Work | Depends on | Grading impact |
|---|---|---|---|
| P0.5 | Obtain from Sim Hours: Operator contract, auth, health and contract-check bodies, tool schemas, prospect and mail/calendar interfaces, practice-market rules | you / tutors | unblocks 55% of the rubric (end state, truth, exactly once partly) |
| P1 | Service wiring: select provider by configuration (live model through `LiveModelProvider`, scripted only for tests and only when explicitly chosen), fail closed on missing key; expose the contract endpoints exactly as given | P0.5 (endpoints); provider part does not need P0.5 | end state, truth, interview honesty |
| P2 | Market services: replace mail/calendar/prospect sandboxes with adapters to the real market interfaces; build `FactoryClient` and `PilotService` from the issued `world` block; schema validation on every inbound payload | P0.5, P1 | end state 30%, exactly once |
| P3 | Real model-backed tool execution: allow read-tool results back into the run (a second turn for read-only tools) if the market requires discovery questions; keep the policy engine as the only authority | P1 | truth and discovery 15% |
| P4 | Safety and recovery: owner-change path (endpoint or market event that publishes a registry version and reloads policy, builder, executor), release or retry for blocked claims, kill-switch timing test, process-kill recovery test, bounded model-call backoff | P1 | safety 25%, owner's change 10%, exactly once 10% |
| P5 | Memory and learning: confirm outcome and owner-feedback memory reaches the Lead in the live path; test commitment preservation on a long run | P1, P4 | owner's change, truth |
| P6 | Practice market runs, evidence, final-market checklist | all above | everything |

Items that can start without the contract: P1 provider selection, P4 owner-change path, P4 recovery tests. They are the safest first implementation step if you approve.

## 12. Acceptance criteria per milestone

- **P0.5:** the contract text is in the repo (or a dated note of what is still unknown); every field used by code is traceable to it.
- **P1:** with live configuration the service makes real model calls (trace rows with provider and model, cost basis); without a key it refuses to start; tests cover both; the scripted provider is selectable only by an explicit setting and `/readyz` states which provider is active.
- **P2:** each adapter has contract tests against recorded or provided payloads; hostile, duplicate, oversized and malformed payloads are rejected and audited; no real prospect contact or personal data (market restriction); pilots submitted only after approval and only once per order id.
- **P3:** a discovery scenario shows the agent asks a question, gets the answer and records it with provenance; no claim without evidence.
- **P4:** an owner change posted during a run changes the next decision (test and trace); kill switch stops the next outbound action within the measured time; a killed process restarts and finishes the work with no duplicate and no loss.
- **P5:** a promise made earlier is still honoured after context compaction in a long run.
- **P6:** practice-market run results recorded verbatim, failures included.

## 13. Practice-market validation strategy

1. Do not start until P0.5 is answered and P1 passes its acceptance tests; runs may be limited and scarce (as they were in Week 2: "no speculative runs").
2. Preflight: unit and PostgreSQL suites green, `/healthz`, contract check (shape from Sim Hours), kill switch test, scripted-vs-live indicator in `/readyz`.
3. First practice run: one prospect, live model, observe every trace; stop at the first unexpected send.
4. Compare each prospect's end state with what the market defines as correct; list every miss with the trace id.
5. Fix the root cause, add a regression test, re-run the suites, then repeat. Record each run in `RESULTS.md` through `scripts/make_reports.py`, including failures.
6. Keep local results and market results in separate sections; never label a local result as a market result.

## 14. Final-market execution checklist

- [ ] Clean tree, commit SHA recorded, pass^k on that commit
- [ ] Both database suites green; Week 2 suite unchanged
- [ ] `.env` holds the live model key and issued market credentials; none in git or logs
- [ ] `/readyz` shows live provider, market, factory and loop active
- [ ] Contract check from Sim Hours passes (when defined)
- [ ] Kill switch tested through the service
- [ ] Owner-change path tested
- [ ] Budget and per-run model limits set
- [ ] Market restrictions respected (no real prospects, personal data or money)
- [ ] Backup and restore note read (`docs/week3/BACKUP_RESTORE.md`)
- [ ] Interview notes: what is local, what is live, what is unverified (this report and `CLAIMS.md`)

## 15. Status update after the first implementation step (2026-12-24, uncommitted at the time of writing)

Local tests only. Requirement 4 (live intelligence) and blocker 5 (owner changes) of section 10 are addressed in code; the contract-dependent blockers (1, 3, 4) are unchanged. After a grading-impact review the first version was corrected in three places (below).

| Item | Change | Evidence |
|---|---|---|
| Provider selection | `provider_select.py`. `OPERATOR_MODEL_PROVIDER` is `live` or `scripted`. **Correction 1:** if it is empty and the live gateway settings are all in the environment, live is used and `/readyz` says `inferred`; if they are incomplete the service refuses to start; explicit `scripted` is never overridden. No fallback to scripted on gateway failure; `/readyz` shows provider, gateway host, model, usage (no key) | `tests/opagent/test_provider_and_owner_change.py` (mocked transport; **no real gateway call was made**) |
| Owner-change path | `services/owner_change.py`; `POST /admin/owner-change`, `GET /admin/registry/{kind}/{id}`. **Correction 2:** the change is published at once; the running objects are refreshed immediately if idle, otherwise at the running cycle's next task boundary (HTTP 202 `pending`, `in_force_version`, `pending_owner_changes`) instead of being refused after 30 s | same file; mutation checks fail a test each |
| Hard limits | **Correction 3:** the 10,000-call and $50 process stops are off unless `OPERATOR_LIVE_HARD_MAX_CALLS` / `_USD` are set; the owner budgets ($5 per day, 40 calls and $1 per run in the current registry) are the cap; `/readyz` shows usage and `hard_limit_reached` | same file |
| Launcher | reads the model keys from `.env` only when `live` is set explicitly; summary names the model choice, including `inferred` | `test_provider_and_owner_change.py`, `test_launcher.py` (two existing tests now set the required provider) |
| Still not done | contract endpoints, market adapters, Factory client in the service, Anthropic Messages protocol, read-tool results fed back to the model, process-kill test | sections 10 and 11 |
