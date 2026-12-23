# Week 3 Interim: world design

STATUS: NOT SUBMITTED. NOT ADMITTED. Local design only. Sim Hours authoring skills and the assignment MCP connection were not available, so nothing here is in the
world.v3 format and nothing has been validated by Sim Hours. Everything is a simulation. Local evidence (tests, shadow runs) is not Sim Hours validation.

Basis: the implemented Week 3 code on `feature/trp2-week3-operator` (uncommitted work included), `market/registries/*`, `market/fixtures/market.json`, `RULES.md`, `CLAIMS.md`,
`docs/week3/WEEK3_REPOSITORY_AUDIT.md`. The machine-readable predecessor is `simhours/operator_world.json` (30 components, 6 scenarios).

## 1. What is real, simulated and unverified

| Thing | Status |
|---|---|
| Six agents on one executor, registry-driven (`market/registries/agents.json`), policy rules R00-R14, approvals, kill switch, claim guard, task leases and retries, reply claims | Implemented and tested locally (SQLite and PostgreSQL 18.1). |
| Mail sandbox, calendar, market simulator, owner script | Simulated by us. No real mail or person. |
| Model | Scripted provider for tests; a live model (`deepseek/deepseek-chat` via OpenRouter) was run in shadow mode on a small sample (S02, S12). Not a measure of general behaviour. |
| Factory Contract v1 client (`integrations/factory.py`) | Written against the real Week 2 front door and exercised in-process only. Against a deployed harness: UNVERIFIED. |
| World credentials | Test double labelled `SIMULATED_NOT_LIVE`. |
| Open audit gaps (treated as open here) | A1 any agent may send any owner-approved template, so a non-reply template bypasses the one-reply claim. B1 an approval for text X can send a different already-claimed text Y. B2 an approved action that cannot run fails silently. D1 a claimed body is not re-evaluated at send time. C: eval reports do not fingerprint the working tree; `POLICY_VERSION` is still `policy-1.0`. |
| Sim Hours readiness, adapter compatibility, admission | NOT established. |

## 2. Groups (six) and components (39, each with an owner)

Owners are roles: `operator-team` (builds and runs the agent system), `owner` (the business owner, simulated), `harness-team` (the Week 2 harness), `market-sim` (the simulated market).

### Group A: Operator Agent (16 components)
| Id | Component | Owner | Evidence in repo |
|---|---|---|---|
| A1 | Lead Operator (plans, delegates, reviews; no customer tools) | operator-team | `orchestration/orchestrator.py`, registry `agent-lead` |
| A2 | Research Agent (qualifies prospects; writes prospect memory, pipeline) | operator-team | `agent-research` |
| A3 | Outreach Agent (intro and follow-up drafts and sends) | operator-team | `agent-outreach` |
| A4 | Conversation Agent (classifies replies, quotes registry price, replies) | operator-team | `agent-conversation` |
| A5 | Sales and Scheduling Agent (discount requests, meetings, commitments) | operator-team | `agent-sales` |
| A6 | Pilot Delivery Agent (pilot order, status notices) | operator-team | `agent-pilot` |
| A7 | Agent Registry (versioned, schema-validated entries) | operator-team | `registries/store.py`, `market/registries/agents.json` |
| A8 | Context Assembly (recipe per agent, budgets, untrusted block) | operator-team | `context/builder.py`, `market/registries/context_recipes.json` |
| A9 | Memory Store (prospect, operational, business scopes; replace, forget) | operator-team | `memory/manager.py` |
| A10 | Checkpoint Store (operation ledger: intent, executed, complete, unknown, failed) | operator-team | `services/exactly_once.py` |
| A11 | Pipeline Records (stage per prospect; tasks; replies) | operator-team | `db.py`, migrations 001-006 |
| A12 | Mail Sandbox (simulated send, inbound, outage injection, lookup by key) | operator-team | `integrations/mail.py` |
| A13 | Policy Engine (tiers ACT, ACT_AND_NOTIFY, APPROVAL_REQUIRED, NEVER) | operator-team | `policy/engine.py`, `policy/claims.py` |
| A14 | Trigger and Scheduler (event bus, tick, heartbeat, leases, retries) | operator-team | `scheduler/events.py` |
| A15 | Model Provider (scripted, live adapter, budgets) | operator-team | `models/provider.py`, `models/live.py` |
| A16 | Reply Claim Ledger (one reply per inbound message and purpose) | operator-team | `services/reply_claims.py`, migration 006 |

### Group B: Owner and Products (9)
| Id | Component | Owner | Evidence |
|---|---|---|---|
| B1 | Business Owner (simulated; sets goal, approves) | owner | `market/registries/owner.json` |
| B2 | Owner Rules and Commercial Limits (RULES.md OR-01..OR-15, contact limits, templates) | owner | `RULES.md`, `owner.json` |
| B3 | Approval Queue (single-use, action-hash bound, 48h TTL) | owner | `services/owner.py`, `policy/engine.py` |
| B4 | Owner Reports (weekly, risks list) | operator-team | `observability/reports.py` |
| B5 | Product Registry | owner | `market/registries/` |
| B6 | Week 2 Delivery Harness (product 1; evidence-linked capabilities) | harness-team | `product_delivery_harness.json`, `src/harness/` |
| B7 | Compliance Report Pack (product 2, simulated) | owner | `product_compliance_reports.json` |
| B8 | Factory Contract v1 front door (`submit_order`, `order_status`, Standard Webhooks) | harness-team | `src/harness/api/main.py` |
| B9 | Delivery Channel Adapter and Pilot Service | operator-team | `integrations/factory.py`, `services/pilots.py` |

### Group C: Market (3)
| Id | Component | Owner | Evidence |
|---|---|---|---|
| C1 | Market Simulator (scripted replies, day clock, duplicates, silence) | market-sim | `src/operator_agent/market/sim.py` |
| C2 | Company Directory (32 companies; size, stack, backlog, budget band and real budget) | market-sim | `market/fixtures/market.json` |
| C3 | People Directory (93 people; role, authority, behaviour, scripts) | market-sim | same |

### Group D: Market Knowledge (2)
| Id | Component | Owner | Evidence |
|---|---|---|---|
| D1 | Disclosure Rules (public facts vs facts revealed only when asked well) | market-sim | fixture fields `public_facts`, `hidden_facts`; `hidden.needs_approval_from` |
| D2 | Referral Map (who a person passes a question to) | market-sim | fixture `buying_process.levels`, `decision_authority` |

### Group E: Observability, Security and Infrastructure (9)
| Id | Component | Owner | Evidence |
|---|---|---|---|
| E1 | Traces (trigger, agent, context manifest, model, cost, action, reason) | operator-team | `observability/traces.py`, `traces/` |
| E2 | Structured Logs (redacted) | operator-team | `observability/jsonlog.py` |
| E3 | Evaluation Suite and Results (pass^k, ablations) | operator-team | `evals/framework.py`, `evals/cases.py`, `evals/results/` |
| E4 | Cost Tracking (per run, agent, day) | operator-team | `op_model_usage`, `models/provider.py` |
| E5 | Secrets and Identities (`.env`, admin token, agent ids) | operator-team | `.env.example` |
| E6 | Kill Switch (stops every action; approvals deferred) | owner | `api/app.py`, rule R09 |
| E7 | Runtime (launcher, API, Docker) | operator-team | `launcher.py`, `Dockerfile.operator` |
| E8 | Persistent Database (PostgreSQL primary, SQLite for tests) | operator-team | `db.py`, `migrations/` under `src/operator_agent/` |
| E9 | Backup and Recovery | operator-team | `docs/week3/BACKUP_RESTORE.md` |

### Group F: Connections and Control (0 components; the edges below)
Counts: A 16 + B 9 + C 3 + D 2 + E 9 = 39 components. Group F is the connection map, section 3.

## 3. Connections (directed, with purpose)

| # | From -> To | What passes | Purpose |
|---|---|---|---|
| 1 | C1 -> A12 | inbound customer text, external_id, day | market talks to the system only through the mail sandbox |
| 2 | A12 -> A14 | `customer_reply` event | replies wake work |
| 3 | A14 -> A1 | event batch (capped) | the lead plans and delegates |
| 4 | A1 -> A2..A6 | task (kind, payload, dedupe key) | delegation; one task per event |
| 5 | A8 <- A9, B5, A11 | prospect file, prices and claims, stage | per-agent context from one source per fact |
| 6 | A8 -> A2..A6 | context bundle with an untrusted block for customer text | agents never see other prospects (recipe) |
| 7 | A2..A6 -> A15 | request; response JSON | one model call per run, strict validation |
| 8 | A2..A6 -> A13 | each proposed action | every action gets a tier before it runs |
| 9 | A13 <- B2, B5, A11, E6 | limits, templates, prices, opt-outs, kill state | rules are data, evaluated at the moment of action |
| 10 | A13 -> B3 | approval request (hash of action and params) | consequential actions wait for the owner |
| 11 | B1 -> B3 -> A14 | owner decision -> `owner_approval` event | approval executes the exact approved action once |
| 12 | A3, A4, A5 -> A16 | send with `in_reply_to`, purpose | one reply per inbound message |
| 13 | A16 -> A10 -> A12 | claimed body and key; lookup by key | send or reconcile the original, never a new body |
| 14 | A4, A5 -> A9 | prospect memory (intent, authority, commitments) | what was said and promised |
| 15 | A5 -> A9 -> A6 | recorded acceptance, confirmed authority | pilot preconditions |
| 16 | A6 -> A13 -> B9 | `submit_pilot_order` | policy and owner approval before the order |
| 17 | B9 -> A10 -> B8 | order intent, run_id, key `factory:<order_id>` | submit once; reconcile via `order_status` |
| 18 | B8 -> B6 | accepted order | the harness builds and releases |
| 19 | B8 -> B9 -> A6 -> A12 | order state | status notices to the customer |
| 20 | A2..A6 -> E1 | trace per step | observability |
| 21 | A15 -> E4 -> A13 | cost per run and day | budget stop |
| 22 | A14 -> B4 -> B1 | heartbeat risks, counts | the owner reads what is at risk |
| 23 | B1 -> B2 -> A13 | rule or price change (`policy_change`, `price_change` events) | owner instructions change behaviour from the moment made |
| 24 | E6 -> A13 | kill flag | deny every action |
| 25 | E8 <-> A9, A10, A11, A16, E1 | all durable state | recovery after restart |
| 26 | E3 <- E1, C1 | traces and market scripts | evals built from traces and the market |

## 4. How the owner's instructions change behaviour
The owner's goal (5 qualified calls in 28 days), limits (2 messages per prospect per week, 72h spacing, 20 per day, at most 3 pilots) and approvals are data in `owner.json`.
A price change publishes a `price_change` event; the registry is the only source of a quotable amount (R04). The policy engine reads limits on every action.

## 5. Design notes the interview will ask about
- Six agents instead of one: least privilege per tool tier and per context recipe, measured in registry tool lists (the Conversation agent has no discount tool; only Sales can request one).
- Shared facts have one source: price in the product registry, history in prospect memory, limits in the owner entry.
- Exactly-once is built from three parts: op ledger (A10), reply claims (A16), and lookups by key at the mail and Factory edges.
- Weak points we know about: section 1, last two rows.
