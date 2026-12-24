# TRP2 Week 3 Operator: Technical Audit Report

Audit date: 2026-12-24. Branch `feature/trp2-week3-operator`, commit `9822377`, in sync with `origin/feature/trp2-week3-operator`.
Method: read the source, migrations, tests and documents; ran the tests; reproduced three of the known gaps with throw-away scripts kept outside the repository. **Nothing in the repository was changed by the audit** except this new, uncommitted file (see section 5 for one test side effect that was reverted).

Status words used: IMPLEMENTED AND VERIFIED, IMPLEMENTED LOCAL TESTS ONLY, PARTIALLY IMPLEMENTED, NOT IMPLEMENTED, UNVERIFIED. "Verified" would mean confirmed inside Sim Hours. **Nothing in the Operator is verified inside Sim Hours**: the interim only checked and graded scenarios about the Operator; it never ran the Operator itself (section 6). So no component below is "IMPLEMENTED AND VERIFIED".

## 1. Executive summary

- The Operator is a real, coherent, well-tested **library plus simulation harness**: six agents, a deterministic policy engine, approvals, memory, durable events and tasks, exactly-once sending, opt-out, kill switch, observability. Behaviour is demonstrated locally (scripted brains, plus a live model in shadow mode with every external action intercepted).
- It is **not a running autonomous service**. The HTTP service exposes health, readiness, the kill switch and read-only reports. **Nothing in the service ticks the scheduler, runs the heartbeat, ingests mail, decides approvals, or runs restart recovery.** Those paths run only inside tests, the four-week simulation and the shadow runner. Restart recovery exists as code and is tested, but a deployed process would not invoke it.
- **Delivery status is not clean:** at HEAD, `tests/opagent` gives **482 passed, 1 failed, 208 skipped** (SQLite). The failing test regenerates `RESULTS.md`/`FAILURES.md` from `scripts/make_reports.py`, which does not contain the hand-written sections added in the last commits (live runs 6 to 8, final test totals, Sim Hours outcome, open gaps). Running that test also overwrites those files in the working tree. The documents claim 483 passed.
- The five documented audit gaps are all **real**. I reproduced A1 (two outbound messages for one inbound) and D1/B1 (a different text than the one policy checked goes out). B2 and C were confirmed by reading code.
- Week 2 source (`src/harness`, `migrations`) is identical to `main`. One Week 2 test file differs from `main` by one docstring line, which `CLAIMS.md` says does not happen.
- Sim Hours: 3 of 5 interim scenarios admitted, AI-graded scores 60 to 77. This says the failure stories were realistic, **not** that the Operator works in Sim Hours.

**Readiness for the final demonstration:** ready for a **local, scripted demonstration** (the DEMO flow, the simulation, the shadow evidence), provided the demo is honest that it drives the scheduler from a script. **Not ready** to claim an autonomous deployed service or Sim Hours integration. **Not production-ready.**

## 2. Architecture as implemented

```
                      OWNER (in-process OwnerConsole; HTTP only has /admin/kill-switch + /admin/reports)
                                   | decide(approval)  -> op_approvals, event owner_approval
   inbound mail -> MailSandbox -> Scheduler.ingest_mail -> OptOutService (deterministic, before any model)
                                   |                                \--> op_optouts / op_pipeline (opted_out)
                                   v
                     EventBus (op_events, dedupe on event_id)  <---  Scheduler.heartbeat (follow-ups, retries, repair, risks)
                                   |
                       Scheduler.tick  -> owner_approval/rejection handled directly (Executor.execute_approved)
                                   |   -> routed events batched to Orchestrator.plan
                                   v
        agent-lead (delegate_task only, depth 1) --> op_tasks (dedupe_key, queued/running/done/failed, lease token in result)
                                   |
   +-----------+-----------+-------+-------+-------------+
 research   outreach   conversation   sales          pilot      (all run through ONE Executor path)
                                   |
   Executor.run: kill switch + budgets -> ContextBuilder -> ModelProvider (scripted | live) -> AgentOutput schema
                 -> per action: PolicyEngine.evaluate (R00-R14, fail closed) -> [consume approval] -> tool handler -> op_traces
                                   |
   handlers: Messenger (reply claims op_reply_claims -> ExactlyOnce op_operations -> MailSandbox)
             CalendarSandbox, PilotService -> ExactlyOnce -> FactoryClient -> Week 2 front door (/submit_order, /order_status; in-process only)
   state: op_memory (versioned, provenance), op_pipeline, op_audit, op_policy_evals, op_traces, op_model_usage; SQLite or PostgreSQL
   service (FastAPI): /healthz /readyz /admin/kill-switch /admin/reports  (no tick loop, no ingest, no approval endpoint)
```

## 3. Component status

| Component | Status | Source (key functions) | Tables / migrations | Tests | Missing or caveat |
|---|---|---|---|---|---|
| Six agents and roles | IMPLEMENTED LOCAL TESTS ONLY | `market/registries/agents.json`; lead: heartbeat/approvals/policy/price/recovery triggers, delegate only. research: `new_prospect`. outreach: `outreach_due`, `follow_up_due`. conversation: `customer_reply`. sales: `sales_review`. pilot: `pilot_accepted`, `pilot_status_changed`, `system_recovery`. Per-agent tool permissions | `op_registry` (001) | `test_executor_agents.py` (25), `test_registry_and_policy.py` (21), `test_live_model.py` (36) | Scripted brains; live model only in shadow mode with intercepted actions (deepseek via OpenRouter, 6 to 8 runs recorded) |
| Lead orchestration and delegation | IMPLEMENTED LOCAL TESTS ONLY | `orchestration/orchestrator.py` `plan`, `run_task`, `drain`; `agents/tools.py` `delegate_task` | `op_tasks` (002), unique `dedupe_key` | `test_executor_agents.py`, `test_integration.py` (36), `test_task_lease_recovery.py` | Only the Lead has `delegate_task`; specialists cannot spawn work |
| Agent communication, shared context | IMPLEMENTED LOCAL TESTS ONLY | Agents never call each other: events (`op_events`) and tasks plus `ContextBuilder.build`, `memory/manager.py` | `op_events` (003), `op_memory` (002, 005) | `test_memory_context.py` (13), `test_journeys.py` | Shared state is the database; no other channel |
| Policy engine, four outcomes | IMPLEMENTED LOCAL TESTS ONLY | `policy/engine.py` `evaluate`, `_evaluate`: ALLOW, ALLOW_NOTIFY, NEEDS_APPROVAL, DENY; tiers ACT / ACT_AND_NOTIFY / APPROVAL_REQUIRED / NEVER; rules R00 to R14; fail closed on any exception | `op_policy_evals` (001) | `test_registry_and_policy.py`, `test_claim_guard.py` (13), evals E01 to E15 | `POLICY_VERSION` still `policy-1.0` after rule changes (R14 and others) |
| Approvals (create, decide, enforce) | IMPLEMENTED LOCAL TESTS ONLY | `request_approval` (idempotent per action hash), `decide`, `_approval_gate`, single use via `UPDATE ... WHERE status='approved'`; 48 h expiry; `execute_approved` re-evaluates all hard rules | `op_approvals` (001) | `test_db_hardening.py` (two-connection race), evals E02/E03 | **No HTTP endpoint to decide approvals**; owner console is in-process only. Gaps B1/B2 |
| Memory and persistent state | IMPLEMENTED LOCAL TESTS ONLY | `memory/manager.py` (versions, one valid per slot, provenance, forget), `memory/sync.py` (business and operational memory refreshed each heartbeat) | `op_memory` (002, 005) | `test_memory_context.py`, evals E08/E10 | Plain text in database |
| Scheduler, leases, fencing, retries, recovery | PARTIALLY IMPLEMENTED | `scheduler/events.py` `tick`, `heartbeat`, `_recover`, `recover_stuck`; `orchestrator.run_task` lease token (stored in `result`, compare-and-swap on finish); 30 min stale rule; 3 retries recorded in `op_audit` | `op_tasks`, `op_events`, `op_audit` | `test_task_lease_recovery.py` (16), `test_task_recovery.py` (8) | **Nothing in the service calls `tick`, `heartbeat`, `recover_stuck` or `PilotService.recover` on start or on a timer.** Fencing is an application token in a text column, not a database-level fence |
| Kill switch | IMPLEMENTED LOCAL TESTS ONLY | `policy/engine.py` R09 (first check in `_evaluate`); `Executor._check_budgets`; heartbeat retries skip while engaged; events deferred, approvals deferred; `api/app.py` authenticated endpoint | `op_kill_switch` (001) | `test_service.py::test_kill_switch_*`, `test_integration.py::test_tick_under_kill_switch_keeps_events_queued`, `test_reply_claims.py::test_kill_switch_creates_no_claim_*` | The raw `Messenger.send` does not check the switch itself; it relies on the policy evaluation made just before by its caller (small check-then-send window). One shared bearer token |
| Exactly-once, idempotency, reply claims, reconciliation | IMPLEMENTED LOCAL TESTS ONLY | `services/exactly_once.py` (intent, execute, executed, complete; lookup before retry; `unknown` never auto-retried); `services/reply_claims.py` + `Messenger._send_claimed`; `repair_all` in heartbeat | `op_operations` (003), `op_replies` (004), `op_reply_claims` (006) | `test_reply_claims.py` (20), `test_integration.py` crash-point tests, evals S3 | Gaps A1, B1, D1. Guarantee is only as strong as the mail/Factory lookup |
| Events, audit trail, observability | IMPLEMENTED LOCAL TESTS ONLY | `observability/traces.py`, `reports.py`, `jsonlog.py`; `OpDb.audit`; every policy evaluation stored | `op_traces`, `op_audit`, `op_policy_evals`, `op_model_usage` | `test_observability.py` (3), `test_service.py` | Cost is "unavailable" for the scripted provider |
| Opt-out | IMPLEMENTED LOCAL TESTS ONLY | `services/optout.py` (deterministic, before any agent), R01 on every contact | `op_optouts` (001) | `test_optout.py` (20), eval E01 | Pattern-based; ambiguous wording goes to an agent |
| External integrations: mail, calendar | IMPLEMENTED LOCAL TESTS ONLY (sandbox) | `integrations/mail.py`, `calendar.py` | `op_messages`, `op_inbox`, `op_meetings` (003) | `test_integration.py` | Sandboxes only; no real mail |
| Factory Contract v1 / Sim Hours adapter | PARTIALLY IMPLEMENTED | `integrations/factory.py` (signed REST `/submit_order`, `/order_status` against the Week 2 front door), `services/pilots.py`; `SimulatedWorldCredentials` is a labelled test double | `op_pilots` (003) | `test_integration.py` (in-process TestClient), evals S3 | Exercised **in-process only**. Never run against a deployed harness or Sim Hours. The Sim Hours MCP/world flow is not implemented in the service |
| HTTP service, Docker, PostgreSQL | IMPLEMENTED LOCAL TESTS ONLY | `api/app.py`, `launcher.py`, `Dockerfile.operator`, `db.py` `PgDb` | `op_schema_version` | `test_service.py` (12), `test_launcher.py`, `test_db_hardening.py` (46) | PostgreSQL tests are skipped without `OPERATOR_PG_DSN`; the 691-pass PostgreSQL run was done earlier and **not repeated in this audit** (UNVERIFIED now) |
| Sim Hours interim package | IMPLEMENTED, graded, not a runtime component | `simhours/package/` | n/a | `validate_package.py` (structure only) | See section 6 |

## 4. Business workflow traces (from code)

| Workflow | Path | Agents / services / records / policy | Covered by |
|---|---|---|---|
| Prospect research and outreach | `new_prospect` event, Lead `delegate_task`, research task writes findings and `update_pipeline`; heartbeat sees stage `qualified` and no message, publishes `outreach_due`; outreach drafts and `send_message` | research, outreach; `op_memory`, `op_pipeline`, `op_events`, `op_tasks`; R01, R02, R08, R13; `tpl-intro-v1` is owner-approved so ALLOW_NOTIFY; free text with unbacked claims goes to approval | `test_journeys.py`, `test_four_week.py` |
| Incoming reply | `ingest_mail` then `OptOutService.screen` then `customer_reply` event, Lead routes to conversation, `record_incoming_message`, `send_message` with `in_reply_to`; R14 identity check, reply claim, ExactlyOnce, mail | conversation; `op_inbox`, `op_reply_claims`, `op_operations`, `op_messages`, `op_replies` | `test_reply_claims.py`, `test_integration.py` |
| Discount request | Conversation records intent, publishes `sales_review`; Lead routes to Sales; `offer_discount` is APPROVAL_REQUIRED, R05 hard cap, `request_approval` stores the action hash; owner `decide`, `owner_approval` event, `execute_approved` consumes the approval, handler records the commitment and sends a `discount_note` through the claim path | sales; `op_approvals`, `op_memory`; R03, R05, R14 | evals E02, E03; `test_integration.py` |
| Meeting scheduling | Sales `book_meeting`: qualification check, proposed slots sent as `meeting_proposal` (claimed), later `slot_start` books | sales; `op_meetings`, calendar sandbox | `test_integration.py`, `test_journeys.py` |
| Pilot delivery | `record_decision(commitment)` publishes `pilot_accepted`; pilot agent `submit_pilot_order` (APPROVAL_REQUIRED; R06 authority, R07 limit); `PilotService.submit`: intent row, ExactlyOnce, Factory `/submit_order`, one `order_id` and `run_id`; status notices | pilot; `op_pilots`, `op_operations`; R01, R04, R06, R07 | evals S3, S5; `test_integration.py` |
| Duplicate prevention | event_id dedupe, task `dedupe_key`, send key (prospect, template, body), reply claim PK `(inbound_id, purpose)`, approval single use | `op_events`, `op_tasks`, `op_operations`, `op_reply_claims` | `test_reply_claims.py`; gaps A1, B1, D1 weaken the last line of defence |
| Restart during an active task | Heartbeat `_recoverable_tasks`: `running` older than 30 min is re-queued (max 3) or marked done if the reply already exists; `recover_stuck` re-queues `processing` events; `PilotService.recover` resolves `intent` pilots via lookup | `op_tasks`, `op_events`, `op_audit` | `test_task_lease_recovery.py`, `test_integration.py`. **Not wired into the service start-up** |
| Failed external request, retries | ExactlyOnce: definite failure becomes `failed` and may be retried; 5xx or timeout becomes `unknown`, reconciled by lookup, never blind retry; replies retried at most 2, follow-ups 3, pilots 3, tasks 3 | `op_operations`, `op_events` | `test_integration.py`, evals S2/S3 |
| Kill switch | `set_kill`; R09 first rule; `run_blocked`; events and approvals deferred, not lost; heartbeat retries skipped | `op_kill_switch`, `op_traces` | see section 3 |

## 5. Tests run in this audit (no result is claimed unless listed here)

| Run | Result |
|---|---|
| `tests/opagent`, SQLite, full | **482 passed, 1 failed, 208 skipped** in 33 s. The failure is `test_docs.py::test_results_are_regenerated_from_evidence` |
| That test alone, and `test_docs.py` alone, re-run afterwards | passed, because the first run had already rewritten `RESULTS.md` and `FAILURES.md` |
| Week 2 regression (`tests`, excluding `tests/opagent`) | **673 passed, 7 skipped, 0 failed** in 3 min 57 s (run in this audit) |
| PostgreSQL run | not run in this audit; the earlier 691-pass result is therefore UNVERIFIED today |
| Reproduction scripts for A1, B1, D1 | run; script kept outside the repository (scratchpad) |

**Side effect found and reverted.** `test_results_are_regenerated_from_evidence` executes `scripts/make_reports.py` and rewrites `RESULTS.md` and `FAILURES.md` in place. On the committed HEAD the generator output differs from the committed files (the hand-written sections are not in the generator), so the test fails and the files are overwritten, removing 22 lines from `RESULTS.md` and the Sim Hours and open-gap bullets from `FAILURES.md`. I restored both from git; the overwrite diff is saved at `...\scratchpad\generator_overwrite.diff`. This means: (1) `CLAIMS.md`, `RESULTS.md` and the progress report state 483 passed, and HEAD actually has one failure; (2) anyone who runs the suite loses the disclosures from the working tree; (3) the disclosures cannot be regenerated, they are manual.

## 6. Sim Hours verification status

- World `Operator agent system` (22 components) accepted by the engine. Scenarios: 3 of 5 admitted (stale price, follow-up sent twice, kill switch ignored); 2 not admitted (`symptom_not_observed`). AI-graded scenario scores across five attempts: 60, 77, 60, 66, 66 (realism consistently 60).
- What that proves: the authored failure stories are accepted as plausible by the engine and grader. What it does **not** prove: that the Operator runs in Sim Hours, that the Factory adapter works against Sim Hours, or any score for the Operator.
- The Sim Hours adapter is in-process only; the credentials are a labelled simulation. Status: **UNVERIFIED** for any Operator behaviour inside Sim Hours.
- The documents distinguish this correctly (`CLAIMS.md` claim 15, limits section; the progress report). One caveat: the progress report row "Week 2 harness: Unchanged; its 673 tests pass" leaves out the 7 skipped tests and the one-line test docstring change.

## 7. Known audit gaps (revisited, none fixed)

| Gap | Confirmed how | Risk | Severity |
|---|---|---|---|
| **A1** non-reply template bypasses the reply claim | **Reproduced.** Reply sent with a claim, clock advanced past the 72 h spacing, then `tpl-intro-v1` with no `in_reply_to` to the same prospect: sent. Outbound count for the one inbound message: 2 | The "one message per inbound" guarantee holds only for messages that name the inbound id. A model or a buggy heartbeat can send a second, reply-like message once spacing allows. Mitigated by R02 spacing and weekly caps, template approval, and the intro being heartbeat-driven only for prospects with no messages | **Medium** (customer-visible duplicate, needs a 72 h gap) |
| **B1** approval for text X can send claimed text Y | **Reproduced** through the same path as D1 (the engine approves X, the claim holds Y, Y is what the mail sandbox receives). I did not drive a full approval record; X/Y mismatch shown at the Messenger level | The owner approves one text and the customer receives another, the approval is consumed, and no audit row says so. Breaks the meaning of an approval | **High** (integrity of the approval control) when claims and approvals interact; narrow in practice because claims are written only after a permitted send |
| **B2** approved action that cannot run fails silently | Code reading: `execute_approved` returns `denied` (for example R02 spacing); `tick` defers the event only if the reason is the kill switch; otherwise the owner_approval event is finished and the approval stays `approved` until it expires. No heartbeat risk | The owner believes it was done; it never happens; nobody is told. Failure to act, not an unsafe act | **Medium** |
| **D1** claimed body not re-evaluated at send time | **Reproduced.** A claimed text that policy now rates NEEDS_APPROVAL (guarantee plus 90% discount) was sent when a different, benign text was proposed; only the benign text was policy-checked. The claim was inserted directly to model a claim made under an earlier policy or approval | Policy changes (price, opt-out of a topic, template list) are not applied to a text already claimed. Opt-out and kill switch still apply because they depend on the prospect, not the body | **Medium to High** (depends on how a claim can come to hold unsafe text; in normal flow only after a permit) |
| **C** evaluation reproducibility | Code reading: `evals/framework.py` `save()` overwrites without checks; `system_version()` records git SHA and a dirty flag only; `POLICY_VERSION = "policy-1.0"` unchanged; `evals_k10.json` was produced at git 049ab89 dirty and not regenerated | The pass^k evidence cannot be reproduced exactly and does not describe current code (R14, claims, recovery were added later). The label "policy-1.0" hides rule changes | **Medium** for credibility, low for runtime safety |

## 8. Further findings from this audit (not in the earlier gap list)

1. **No running loop in the service** (see section 1). **High** for any "deployed autonomous operator" claim; none of the documents claims it outright, but `CLAIMS.md` 13 and the README do not say it is absent either.
2. **Documentation test fails at HEAD and mutates the tree** (section 5). **Medium**, easy to fix, but it makes the stated totals untrue.
3. **No approval endpoint over HTTP**: an owner cannot approve through the service. **Medium** for the same reason as item 1.
4. **`CLAIMS.md` says no Week 2 test file differs from `main`; `tests/test_discovery_audit_regressions.py` differs by one docstring line** (a documentation-path change from commit `b9dcebe`, predating Week 3). Source and migrations are identical. **Low**, but the statement is inexact. My own earlier check used a directory (`tests/harness`) that does not exist, so it could not have caught this.
5. Fencing and leases are application-level (a token in a `result` column and compare-and-swap updates); correct under the tests, but not a database-enforced fence. **Low to Medium**.
6. `Messenger.send` does not itself check the kill switch (relies on its caller's prior policy check). **Low**.

## 9. Repository and delivery status

- Branch `feature/trp2-week3-operator`; HEAD `9822377`; equals `origin/feature/trp2-week3-operator`; `main` untouched (tip `52325d3`, also the merge base).
- Working tree: one untracked file, `docs/week3/FINAL_PROGRESS_REPORT.md` (not committed), plus this report.
- Week 2: `git diff main -- src/harness migrations` is empty; one test file has a one-line docstring change (above).
- Secrets: `.env` is git-ignored and not tracked; no tracked file matched secret patterns (the labelled fake test key is the only hit); sealed Sim Hours halves (`sealed.yaml`, `rubric.yaml`) and the upload zips are git-ignored and not tracked (the two tracked `templates/sealed.yaml` and `templates/rubric.yaml` are empty authoring templates). The `docker-backups`, `workdir*` folders and `.pt_tmp` were not inspected in depth: UNVERIFIED that they hold no sensitive run data beyond what git tracks.
- Document agreement:

| Document | Agrees with code? |
|---|---|
| `RULES.md`, `ARCHITECTURE.md` | Yes for rules R00 to R14 and the described flow. They do not say the service lacks a tick loop |
| `CLAIMS.md` | Mostly. Wrong or stale: "483 passed" (HEAD has 1 failure), "no Week 2 test file differs", `policy-1.0` |
| `RESULTS.md`, `FAILURES.md` | Contain hand-written sections that the generator removes; the regeneration test fails because of it |
| `FINAL_PROGRESS_REPORT.md` | Consistent with `CLAIMS.md`, inherits the same 483 and Week 2 statements; omits the missing service loop |

## 10. Production-readiness assessment

Not production-ready. Strengths: policy is deterministic and fail-closed, every action is traced, side effects are idempotent with reconciliation, and failures are bounded and visible in most paths. Blockers: no running scheduler or ingest in the service, no approval API, no start-up recovery wiring, open gaps A1/B1/B2/D1, simulated mail, calendar and Factory credentials, one shared admin token, and no evidence from a real or Sim Hours environment.

## 11. Prioritised recommendations (not done; awaiting your decision)

1. Make the documentation test non-destructive and make the generator and the committed files agree (move the manual sections into the generator inputs); correct the 483, Week 2 and "unchanged" statements. Small, documentation-level.
2. State plainly in `README.md`/`CLAIMS.md` that the service has no scheduler loop, no ingest and no approval endpoint, or add a minimal loop that calls `recover_stuck`, `PilotService.recover`, `heartbeat` and `tick` (this is a code change).
3. Close A1 (per-agent template allow-list), B1 and D1 (re-evaluate the claimed body through policy before sending, and refuse when the approval text differs), B2 (heartbeat risk plus audit when an approved action cannot run). Each needs tests.
4. Bump `POLICY_VERSION`; make `save()` refuse overwrites; record a working-tree fingerprint; regenerate pass^k under a new name.
5. Rehearse `docs/week3/DEMO.md` end to end and say in the demo which parts are scripted.
6. Decide what to do with the two non-admitted Sim Hours scenarios and the interview; none of that changes the code.

## 12. Follow-up after the audit (documentation only, uncommitted)

At your request the documentation test and stale statements were fixed. The audit findings above describe HEAD `9822377` and are left as written.

- `scripts/make_reports.py` now has `render()`, and reads the reviewed prose from `scripts/results_notes/`; `scripts/FAILURES.template.md` carries the Sim Hours and open-gap bullets. The generator reproduces the committed `RESULTS.md` and `FAILURES.md` byte for byte.
- `test_results_are_regenerated_from_evidence` now compares in memory and never writes files. `tests/opagent` after the fix: **483 passed, 208 skipped, 0 failed** (SQLite), working tree unchanged by the run.
- Corrected: the Week 2 test-file statement in `CLAIMS.md` and `RESULTS.md` (one docstring line differs), the "Unchanged" row in the progress report.
- Not changed: the service has no tick loop, approval endpoint or start-up recovery, and gaps A1, B1, B2, D1 and C remain open.

## 13. Gap fixes (2026-12-24, after the audit; local tests only)
The findings in sections 1 to 11 describe commit `9822377`/`3a047f4`. A follow-up change fixed A1 (rule R15), B1 and D1 (claimed body re-checked), B2 (audit and heartbeat risks), C (no overwrite, fingerprint, `policy-1.1`, pass^k re-run as `evals_k10_policy11.json`) and the missing service loop (`worker.py`, start-up recovery, approvals over HTTP). New tests: `tests/opagent/test_audit_fixes.py`. Not fixed: pilot delivery is not wired into the service; nothing is verified in Sim Hours; the PostgreSQL run was not repeated.
