# Memory and persistence

Code: `src/operator_agent/memory/`, `db.py`, `services/exactly_once.py`, `worker.py`. Schema: `src/operator_agent/migrations/`. Recorded traces: [memory_lifecycle.json](evidence/generated/memory_lifecycle.json), [restart_recovery.json](evidence/generated/restart_recovery.json).

## Stores

| Table | Holds | Migration |
|---|---|---|
| `op_memory` | scoped records with source, provenance, version, validity | `002` |
| `op_optouts` | suppression list; separate from memory, so it survives forgetting | `001` |
| `op_events`, `op_tasks` | queued work and delegated tasks | `003`, `002` |
| `op_operations` | one row per external effect, unique `idem_key` | `003` |
| `op_approvals` | owner decisions | `001` |
| `op_pilots`, `op_meetings`, `op_messages`, `op_replies`, `op_reply_claims` | what was done | `003`, `004`, `006` |

PostgreSQL 17 or SQLite behind one interface.

## Scope

| Wanted level | How it is held |
|---|---|
| Customer / prospect | memory scope `prospect`, keyed by `prospect_id` |
| Product | not a memory scope: product facts live in the registry; business memory is derived from it |
| Agent | read/write permission per scope in the agent's entry (`MemoryManager._check`) |
| Run | operational records, and in Market Week every `op_operations` key carries the `run_id` |

## Create, replace, forget
- **Write** into a slot: the same content adds nothing; different content supersedes the old record in one transaction. One valid record per slot is enforced by a unique index.
- **Replace** by id, keeping history.
- **Forget:** content of every version becomes `[forgotten]`; ids, versions and timestamps remain for audit. The opt-out stays.

## Idempotency and recovery
`ExactlyOnce`: record intent, call, store the result, complete. On restart an unfinished operation is **looked up** in the external service. Found: adopted. Absent: executed. Unreachable: marked `unknown` and not retried. The guarantee is only as strong as that service's lookup.

`Worker.recover` at start-up requeues events left `processing`, repairs reply claims and resolves pilots left at `intent`.

## Before and after a restart (recorded)

**Process dies after the Factory accepted an order:**

| | Operation | Pilot | Submit calls | Factory orders |
|---|---|---|---|---|
| Before | `intent` | `intent` | 1 | 1 |
| After | `complete` | `submitted` | 1 | 1 |

**Market Week operator restarts while an approval waits, then the same event is delivered again:** before, one event in flight and no order; after, the order is placed once and nothing is in flight.

## Tests
`test_memory_context.py` (`test_memory_survives_restart`, `test_memory_replace_keeps_history_and_one_valid`, `test_forget_erases_content_but_opt_out_survives`, `test_memory_scope_permissions`), `test_integration.py` (crash before and after the external call), `test_task_recovery.py`, `test_task_lease_recovery.py`, `test_market_session.py::test_the_session_and_its_idempotency_survive_a_restart`, `test_relay_webhooks.py::test_a_webhook_taken_before_a_restart_is_not_taken_again`.

## Limits
- The restarts are simulated by closing the database and building a new system in one test process, not by killing an operating-system process.
- **Market Week gap:** an event interrupted by a crash *in the middle of handling* is finished only if Sim Hours delivers it again. An outage-refused or approval-waiting event is resumed by the operator itself.
- `memory/week_1..4/` are snapshots from the four-week simulation, not the live store.
