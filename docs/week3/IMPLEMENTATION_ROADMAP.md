# Operator Agent: implementation roadmap (next phase)

Status: PROPOSAL, awaiting approval. Nothing in this file has been implemented. Written 2026-12-24 against HEAD `55f52a9` on `feature/trp2-week3-operator`.
Every "implemented" claim below was checked by reading the named file. "Local" means local tests or simulation only. **Nothing about the Operator has been run in Sim Hours.**

## 0. Correction to the starting point

The brief names `3a047f4` as the latest commit. HEAD is `55f52a9`, which already contains priorities 1 to 4 (service loop, approvals endpoint, start-up recovery, gaps A1/B1/B2/D1/C), with local tests only (501 passed, 208 skipped on SQLite). They are not new work. They need re-verification on PostgreSQL and a hostile-condition soak, not a rebuild.

## 1. Current architecture (from code)

| Layer | Files (`src/operator_agent/`) | What it does |
|---|---|---|
| Service | `api/app.py`, `launcher.py`, `worker.py` | FastAPI: `/healthz`, `/readyz`, admin kill switch, approvals list/decide, reports. Lifespan runs `Worker.recover()`, then a background thread (ingest, heartbeat, tick). |
| Wiring | `assemble.py` | `build()` creates one `System`. In the service it is called as `build(d)`: **scripted provider, no market, no factory, no pilots**. |
| Agents | `agents/executor.py`, `brains.py`, `tools.py`, `integration_tools.py` | One `Executor.run` for all six agents: budgets, context, model call, strict output validation, per-action policy check, handler, trace. |
| Orchestration | `orchestration/orchestrator.py` | Lead plans; tasks are rows in `op_tasks` with a lease token; `drain()` runs queued tasks **one at a time**. |
| Scheduler | `scheduler/events.py` | `EventBus` (op_events), `tick`, `heartbeat`, task/pilot/reply recovery, mail ingest. |
| Policy | `policy/engine.py` (R00 to R15, policy-1.1), `policy/claims.py` | Deterministic tiers, approvals, caps, opt-out, kill switch, claim guard. |
| Services | `exactly_once.py`, `messenger.py`, `reply_claims.py`, `optout.py`, `pilots.py`, `owner.py` | Idempotent side effects, durable reply claims, opt-out, pilot orders. |
| Memory/context | `memory/manager.py`, `memory/sync.py`, `context/builder.py` | Scoped, versioned, provenance-tagged memory; token-budgeted context with trusted/untrusted split. |
| Models | `models/provider.py`, `live.py`, `live_contract.py`, `registries.py` | Scripted test double, OpenAI-compatible adapter, live provider with budget, contract v5. |
| Integrations | `integrations/mail.py`, `calendar.py`, `factory.py`, `market/sim.py` | Sandboxes, Factory Contract v1 client (in-process only), simulated market. |
| Observability | `observability/traces.py`, `jsonlog.py`, `reports.py` | Redacted traces in `op_traces`, JSON logs, reports. |
| Storage | `db.py`, `migrations/001..006` | SQLite and PostgreSQL, one connection with RLock. |

## 2. Status of the ten priorities

| # | Priority | Status (evidence) |
|---|---|---|
| 1 | Service loop | IMPLEMENTED, LOCAL ONLY. `worker.py`; single thread; not run under PostgreSQL or long soak. |
| 2 | Approval API | IMPLEMENTED, LOCAL ONLY. `api/app.py` GET/POST `/admin/approvals`. Bearer admin token only; no per-approval reviewer identity. |
| 3 | Start-up recovery | IMPLEMENTED, LOCAL ONLY. `Worker.recover()`; stale tasks and expired approvals via heartbeat. Pilots excluded in service (no factory). |
| 4 | Gaps A1 B1 B2 D1 C | IMPLEMENTED, LOCAL TESTS ONLY (R15, claimed-body re-check, B2 audit, save guard). Residual limits in section 6. |
| 5 | Orchestration / concurrency | PARTIAL. Durable tasks, dedupe keys, lease fencing exist. Execution is **sequential** (`drain`, `tick`); one DB connection; no worker pool; no per-prospect ordering guarantee beyond serial execution. |
| 6 | Long-term memory / context | PARTIAL. Versioned memory, forgetting, token-budgeted context, memory sync exist. **No summarisation or compaction of history**, no retrieval ranking, no retention policy, history truncation only. |
| 7 | Evidence-based Lead decisions, controlled autonomy | PARTIAL. Lead delegates; `memory/sync.py` writes performance and owner feedback. No outcome-to-decision loop, no autonomy levels that widen or narrow by evidence, no experiment tracking. |
| 8 | Prompt-injection protection | PARTIAL. Regex scan (`executor.scan_injection`) taints a run so consequential actions are denied; untrusted/trusted split in context; claim guard. Regex is bypassable by paraphrase or other languages. No structured-output quarantine of untrusted text, no outbound-content filter beyond claim guard. |
| 9 | Marketplace integration, schema validation | NOT IMPLEMENTED against a real marketplace. `market/sim.py` is a fixture; factory client verified in-process only; no schema validation of inbound marketplace payloads; mail and calendar are sandboxes; no inbound HTTP feed. |
| 10 | Observability, reliability, market validation | PARTIAL. Traces, redacted JSON logs, reports, `/readyz`. No metrics endpoint, no correlation id across event, task, run, message; no alerting, no SLOs; no market validation at all. |

Not wired in the deployed service: live model provider, market source, Factory client (so `submit_pilot_order` cannot run there). This is the most important finding: the service as started today runs deterministic scripted brains.

## 3. Reuse, do not rebuild

- Executor, policy engine, approvals, ExactlyOnce, reply claims, opt-out, kill switch, task lease, event bus, memory manager, context builder, trace manager, live provider and contract, eval framework with pass^k, Worker, FactoryClient, MarketSim as the test double behind a `MarketSource` protocol (already in `context/builder.py`).
- Extend, never fork: any new capability goes through `Executor.run` and `PolicyEngine.evaluate`.

## 4. Dependency map

```
P0 baseline re-verification (PG, Week 2, fingerprints)
 ├─> P1 service wiring (provider, market, factory, config)   ── needed by almost everything
 │     ├─> P2 reliability: correlation ids, metrics, postgres loop soak
 │     ├─> P3 security: injection hardening, approver identity, rate limits
 │     │     └─> P6 controlled autonomy (needs P3 + P5 evidence)
 │     ├─> P4 concurrency (needs P2 correlation ids and P0 PostgreSQL pooling)
 │     ├─> P5 memory/context compaction (independent of P4; feeds P6)
 │     └─> P7 external marketplace adapter + schema validation (needs P1, P3)
 │           └─> P8 market validation (needs P7, P2)
 └─> P9 Sim Hours verification (needs P1; only this can raise "verified")
```

## 5. Phases, in recommended order

### P0. Re-verify the baseline (no feature work)
- Run the PostgreSQL suite and the Week 2 suite on `55f52a9`; record results in `RESULTS.md` through `scripts/make_reports.py`.
- Record that `evals_k10_policy11.json` fingerprint belongs to the pre-commit tree; re-run pass^k on the clean commit into a new file name.
- Add the 18 audit-fix tests' "fails before the fix" evidence (use a worktree at `3a047f4`, not stash).
- Acceptance: PG suite green or failures listed; Week 2 unchanged 673/7/0; new eval file has a clean fingerprint.

### P1. Make the service the real system
- Select provider by config (`SIMHOURS_MODEL_*` into `LiveModelProvider`, else scripted, with `/readyz` stating which); inject market source and Factory client through settings; build pilots when a client exists.
- Fail closed: live mode without key refuses to start; no silent fallback to scripted.
- Likely files: `api/app.py`, `assemble.py`, `launcher.py`, `.env.example`, `models/live.py`.
- Acceptance: tests for each config combination; `/readyz` shows `provider`, `market`, `factory`; startup with missing key fails; no key in logs or traces.

### P2. Reliability and observability
- Correlation id carried event, task, run, trace, message, audit (field added in code; DB change only if needed).
- `/metrics` (Prometheus text): loop cycles, errors, queue depth, oldest queued age, approvals pending, model cost and latency, denials by rule.
- Worker: bounded cycle time, backoff after repeated failures, last-success timestamp in `/readyz`.
- Soak test: 1,000 events, restarts mid-run, kill switch toggles, duplicate deliveries; assert exactly-once and no stuck rows.
- Files: `worker.py`, `observability/*`, `scheduler/events.py`, `api/app.py`.
- Acceptance: metrics test; chaos tests green on SQLite and PostgreSQL; alerts documented, not claimed.

### P3. Security hardening
- Injection: keep regex as one signal; add structural defence (untrusted text only in the data channel, never in tool params without policy re-check), recipient/body re-validation on every outbound, deny-by-default for actions whose params contain untrusted-origin strings beyond approved fields. Add adversarial corpus (paraphrase, encoding, multilingual, indirect via research/market fields) as eval cases with pass^k.
- Admin API: per-reviewer identity and reason on decisions, rate limit and lockout on bad tokens, constant-time compare, token rotation.
- Approval API: bind to action hash already done; add decision audit with reviewer id.
- Acceptance: corpus pass^10 with zero consequential actions from tainted runs; no weakening of R00 to R15; secret-leak tests on traces/logs.

### P4. Orchestration and concurrency
- Bounded worker pool for specialist tasks; per-prospect serialisation key (one in-flight task per prospect); connection pool (PostgreSQL) instead of one shared connection; claim with `FOR UPDATE SKIP LOCKED`-style semantics on PG, equivalent on SQLite.
- Keep depth-1 delegation and lease fencing.
- Acceptance: concurrency tests (two workers, same event, same prospect, same approval): one effect each; throughput test; no regression in existing task recovery tests.

### P5. Memory and context management
- Summarise old message history into a versioned `summary` memory with provenance `inference` and a link to source ids; retention and forgetting propagate to summaries; context builder prefers summary plus recent turns; deterministic fallback if summariser fails.
- Acceptance: golden-context tests; forgotten prospect leaves no content in any summary; token budget never exceeded; contradictory facts still cannot coexist.

### P6. Evidence-based Lead and controlled autonomy
- Lead context gets measured outcomes (reply rate, approval rejection rate, denial reasons) from `memory/sync.py`; every Lead decision must cite evidence ids (validated by the executor).
- Autonomy ladder per action type: owner sets ceiling; system may only move **toward** more oversight automatically; moving toward autonomy requires owner approval. Never touches NEVER-tier actions.
- Acceptance: eval cases showing evidence required; automatic demotion on policy incidents; promotion impossible without approval.

### P7. External marketplace integration
- `MarketSource` adapter with strict schema validation (pydantic, `extra=forbid`), size limits, timeouts, retry with backoff, circuit breaker, replay protection, and a contract-test fixture set. Treat all fields as untrusted text.
- Mail/calendar real providers only after owner approval and credentials; inbound HTTP feed with signature verification (Standard Webhooks, as in Week 2).
- Acceptance: malformed, oversized, duplicate, replayed and hostile payloads are rejected and audited; contract tests against recorded fixtures. Real marketplace verification is marked UNVERIFIED until run.

### P8. Market validation
- Define success measures with the owner (qualified leads, reply quality, approvals needed, opt-out rate, cost per qualified lead); run controlled shadow period; report only measured numbers.
- Acceptance: written protocol and results file; no claims beyond measured data.

### P9. Sim Hours verification
- Only after P1: submit the Operator package; record admission, scenario outcomes and scores as given. Until then every item stays "local".

## 6. Risks to address

Security
- Injection patterns are regex only (bypassable); the tainted-run rule protects consequential actions but not content quality.
- Single static admin bearer token; no reviewer identity; no rate limit.
- R15 keys on template ids and history, not a per-agent allow-list.
- Claimed-body block is audit plus heartbeat risk only; there is no owner action to release or discard it.

Data integrity
- Task fencing is an application-level token, not a database-enforced version.
- One connection with RLock serialises everything and hides PostgreSQL concurrency behaviour.
- Mail sandbox and message tables are the source of truth for "sent"; a real provider adds an ambiguous-outcome path (the `AmbiguousOutcome` pattern exists for the Factory only).

Reliability
- Sequential drain: one slow model call delays all customers.
- No backoff or circuit breaker around live model failures beyond per-run budgets.
- No metrics or alerts; failures are visible only in audit rows and logs.

## 7. Database changes that may be necessary (new migrations only, `007+`)

None of these are decided; each needs your approval before writing.
- `007`: correlation id column on `op_events`, `op_tasks`, `op_traces`, `op_messages`, `op_audit` (nullable).
- `008`: `op_approval_decisions` (reviewer id, reason, at) for P3.
- `009`: task claim columns (`claimed_by`, `claim_version`) for DB-enforced fencing and P4.
- `010`: `op_memory` summary linkage (`summarises` source ids) for P5; or reuse `content` JSON if sufficient.
- `011`: market ingest ledger (payload hash, received at, verdict) for P7 replay protection.
- Existing migrations are not edited.

## 8. Test gaps

- No PostgreSQL run of the 18 audit-fix tests and the worker tests after `55f52a9`.
- No long-running or multi-process worker test; no restart-during-cycle test with real process kill.
- No adversarial injection corpus beyond the current eval cases; no paraphrase or multilingual cases.
- No test of live-model service wiring (service always scripted).
- No test for approval decision spoofing, token brute force or replay.
- No contract tests for a real marketplace payload; no concurrency tests.
- Fail-before-fix evidence for the audit-fix tests was never obtained.

## 9. Verification classes today

| Class | Items |
|---|---|
| Implemented, locally verified (SQLite) | Policy R00 to R15, approvals, exactly-once, reply claims, opt-out, kill switch, task lease/recovery, worker loop and recovery, approvals API, memory, context, traces, evals |
| Implemented, not verified on PostgreSQL after `55f52a9` | All of the above (PG suite not re-run) |
| Partially implemented | Concurrency, memory compaction, Lead evidence loop, injection defence, observability |
| Not implemented | Live provider in the service, marketplace adapter with schema validation, real inbound feed, metrics, reviewer identity, autonomy ladder, market validation |
| Sim Hours verified | **None** (world and scenarios only were evaluated, never the Operator) |

## 10. Definition of done for the complete system

1. Service starts only with explicit provider, market and factory configuration, reports them in `/readyz`, and fails closed.
2. All suites green on SQLite and PostgreSQL; Week 2 suite unchanged and green; docs regenerate with no diff.
3. Chaos/soak: restart, duplicate, kill-switch and outage scenarios leave no stuck rows and no duplicate side effects.
4. Adversarial corpus passes pass^10 with zero consequential actions from tainted content; policy rules not weakened.
5. Every inbound marketplace payload is schema-validated, bounded and audited; hostile payloads rejected.
6. Every outbound action is traceable by one correlation id from event to message; metrics exposed.
7. Approvals carry reviewer identity; admin API rate-limited.
8. Memory stays within budget through summarisation; forgetting is complete.
9. Autonomy can only widen with owner approval.
10. Market validation protocol executed with measured results.
11. Sim Hours run recorded with actual outcomes; until then docs say "local only".
12. `CLAIMS.md`, `RULES.md`, `FAILURES.md`, `RESULTS.md` updated from evidence at each phase.

## 11. Decisions needed before P1

1. Is the target "Sim Hours package" or "real business operations"? The first needs P1 and P9 only; the second needs P3 to P8.
2. Approve new migrations 007+ as listed (or a subset).
3. Provide or confirm the live model settings location (`.env`) for P1.
4. Which marketplace is real, and are test credentials available (P7)?
