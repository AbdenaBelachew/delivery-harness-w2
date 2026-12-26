# ARCHITECTURE (Week 3 Operator Agent)

The Operator sits on top of the unchanged Week 2 Delivery Harness (`src/harness/`). It sells the harness (and any other registered product) to simulated prospects and hands accepted pilots to the Factory through Factory Contract v1. Code: `src/operator_agent/`. Week 2 background: `docs/week2/ARCHITECTURE.md`.

## Agent roles
Six agents, one code path (`agents/executor.py`); they differ only by registry entry (tools, tiers, memory scopes, context recipe, triggers).
- **Lead** plans and delegates. It has only ACT tools and cannot touch a prospect.
- **Research** qualifies prospects and writes prospect memory. **Outreach** drafts and sends approved templates. **Conversation** answers customer replies (quotes, capability questions, opt-outs) and records what the customer said; it cannot book, discount or commit. **Sales and Scheduling** evaluates readiness, requests owner approval for discounts, books meetings and records the commitment that starts a pilot. **Pilot** submits accepted pilots and tracks order status.
In this build each agent's "brain" is a scripted test double (`agents/brains.py`); a live OpenAI-compatible adapter exists (`models/provider.py`) and is only tested against a mock transport.

## Orchestration and communication
Agents never call each other: the Conversation agent records a customer intent and the recording publishes a `sales_review` event, which the Lead routes to the Sales agent by its registered trigger. Events (`scheduler/events.py`: inbound mail, owner decisions, price changes, heartbeat) go through a deduplicating bus. The Scheduler batches them to the Lead (8 per plan); the Lead emits `delegate_task` actions; the Orchestrator runs each task on the named specialist. State shared between agents is only the database: pipeline stage, memory, tasks, approvals. One-agent vs multi-agent: separate agents buy least-privilege tools, small per-role contexts and independent budgets. The cost is coordination bugs (duplicate sends, dropped events), which is what scenarios S2 and E14 test.

## Registries
Pydantic strict schemas (`models/registries.py`) for owner, product and agent, versioned in `op_registry`. Entries are validated on publish and again on load; an invalid entry is never stored or used. Products carry prices, capabilities with evidence, limits; policy and context read prices only from here.

## Inbound screening (before any agent)
`services/optout.py` screens every inbound customer message before the Lead or any model sees it (`Scheduler.ingest_mail`, and `tick` for events published directly). Unmistakable opt-out wording is recorded in `op_optouts` (which policy rule R01 reads on every contact), the pipeline is set to `opted_out`, queued follow-up/outreach/sales work for that prospect is cancelled, and a `optout_detected` trace records the source and decision. No agent runs for it, so the outcome does not depend on a model. Ambiguous wording is never recorded as an opt-out: negated, questioned, soft ("not now") and **qualified** wording (a time limit, a condition, a redirect to another address or channel, a narrower scope, "please keep going") continues to the Conversation agent with an `optout_signal` hint, because a recorded opt-out is permanent. English wording only.

## Tools and policy tiers
An agent step: guards (kill switch, budgets) -> context -> model -> validated output (extra fields forbidden, max 10 actions) -> **policy evaluation per action** -> execute -> trace. The Policy Engine is deterministic code, not a prompt; tiers are ACT, ACT_AND_NOTIFY, APPROVAL_REQUIRED, NEVER; it fails closed. Rules: RULES.md. Approvals are single-use, bound to the action hash, 48h expiry.

## Context and memory
Per-role recipes (`market/registries/context_recipes.json`) list sources, per-item budgets, pinned items and exclusions (CONTEXT.md). Pinned items (product, price, commitments) are never dropped; if they alone exceed the budget the build fails. Untrusted customer/market text sits in its own block. Compaction strips amounts from summaries. Memory (`memory/manager.py`): scoped (prospect, operational, business), every record has source and provenance (known_fact, verified_evidence, inference, unknown), supersede-by-slot, replace, forget, history. Prospect memory is written by agents; business memory (goals, rules, prices, approved claims, owner feedback, sales performance) and operational memory (execution, failures, retries, tool usage, service availability) are derived from the registries and tables by `memory/sync.py` on every heartbeat and stored as scoped records. Token counts are estimates (chars/4).

## Persistence and recovery
PostgreSQL 17 (primary) or SQLite (tests, local) behind one interface (`db.py`; the Postgres DDL is translated from the SQLite migrations, each applied in one transaction under an advisory lock). Cross-process integrity is enforced by the database: unique indexes (one valid memory record per slot, one booking per slot), single-statement approval consumption, atomic event claims; the PostgreSQL connection reconnects after a drop. Every external side effect goes through `services/exactly_once.py`: write intent -> call -> persist result -> complete. After a crash it reconciles by looking the operation up in the external system; an ambiguous outcome becomes `unknown` and is never blindly retried. For pilots there is exactly one `run_id` per order, because Factory Contract v1 resets an order that reappears with a new `run_id`. We claim no exactly-once beyond what the Factory itself supports (idempotent on `order_id`). Recovery also requeues stuck events and retries stalled pilots (`recover`, heartbeat).

## Observability and operations
One redacted trace per agent step (context manifest, tokens, cost basis, policy decision, approval ref, result, error). Reports: cost by agent/day, approvals, pilots, prospects, errors. Service (`api/app.py`): `/healthz`, `/readyz`, bearer-authenticated `/admin/kill-switch` and `/admin/reports`, JSON logs, startup checks, graceful shutdown. Docker: `Dockerfile.operator`, `docker-compose.yml`.

## Registering new things
- **Product:** add `market/registries/product_<name>.json`; `seed_registries` or `Registry.publish("product", ...)` validates it. No code change (proved by the second product).
- **Rule:** edit the owner entry (limits, templates, permissions) and publish a new version. A genuinely new rule type needs an engine function plus a test and a RULES.md row.
- **Agent:** add an entry to `agents.json` (tools, tiers, scopes, recipe, unique triggers), add a recipe in `context_recipes.json`, and a brain or live model config. A test forbids two specialists sharing a trigger.

## Market Week path (the graded system)

In Sim Hours the Operator does not run the six agents above. Sim Hours calls a relay endpoint (`start_session`, `deliver`, `status`, `stop`; `services/market_session.py`), and one deterministic component (`services/market_operator.py`) acts in the world through its CRM, calendar, channel, approval and persona tools (`integrations/market_door.py`). No model is called.

- **Why:** each delivery had to be acted on before its reply, within a deadline, and every run had to be explainable from the record.
- **Trade-off:** predictable and cheap to test, but it reads only the wording its patterns cover, and none of the registry, policy, context or trace design above applies to it (CLAIMS.md M1-M4).
- **Restart and repeats:** each step is recorded once in `op_operations`, keyed by run and event, and every world write carries a deterministic idempotency key. An interrupted or outage-hit request is redone without repeating recorded steps (`tests/opagent/test_market_operator.py`, `test_market_session.py`).
- **Next:** put its writes behind the Policy Engine (the admin kill switch now stops them after the graded runs, tested locally only, CLAIMS.md M4) and move its rules into the registries.
