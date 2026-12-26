# Shared architecture defects (audit of `ed76064`)

Read-only audit; every item cites code or data. "Affects score" is stated only where evidence shows it; otherwise "not shown".

| # | Area | Finding | Evidence | Affects score? | Suggested handling |
|---|---|---|---|---|---|
| S1 | Background concurrency | `brief()` runs in the discovery thread started by `start_session` (`market_session._discover`) and asks the owner **without** the operator lock; deliveries run under `self._lock`. Asks interleave at the world | `market_session.py:90-95`, `market_operator.py:107,381`; ledger: no `brief:unwritten` step, no `p1-mail:ask_start` step in Run 9 | Caused the p1-mail abort (confirmed that an abort occurred; the interleave is the strong explanation) | Take the lock in `brief()` or ask the unwritten question from the delivery path; drop the duplicate `ask_start` |
| S2 | Timeouts | 30 s default for all world calls; asks take about 20 s each | four timed samples | p1 only | Done in `ed76064` (90 s for `ask_person`); not exercised in a run |
| S3 | Failure path | Any exception in `_mail` hands the lead over, even after booking, leaving "booked and handed off". The failed outcome is cached for the event id | ledger `market_event:…:p1-mail` `failed` | p1, p1-dup | Retry done; consider not overwriting a booked stage on a transient read failure |
| S4 | Reply order | All world work happens **before** the `deliver` answer (up to 85 s). `OPERATOR_MARKET_REPLY_FIRST` exists but never ran against Sim Hours | relay log 85 s; flag off | Unknown | One-variable experiment, see plan |
| S5 | Run isolation | `op_optouts` and `_opted_out()` are global; per-run state elsewhere is keyed by run id. Cross-run contamination possible for `p2_ops` | table rows 15:12 / 16:32 of 2026-12-25; code 379, 410, 425 | Not shown | Scope world-send suppression to the current run (keep a safety test that an in-run opt-out still blocks every send) |
| S6 | Tool semantics | `crm_record_inbound_contact` is used for the opting-out person; documented for a **colleague** of an opted-out person | tool description | Not shown (Run 8 without it also failed) | Candidate F1 |
| S7 | Unread inputs | `world_channel_inbox` (replies, mentions, opt-out notices) never read; no per-delivery read of CRM policy (none exists) | tool list; debrief has no such call | Not shown | Read-only addition, needs approval |
| S8 | Policy sync | `owner.changed` recorded locally (`owner_price` 450000) and in Slack, **not** in the CRM; the Owner Brief page stays stale in the world | debrief seq 61–63 | Owner change 0 (both runs) | Blocked by the size question |
| S9 | Observability | Per-call duration and `deadline_ms` now logged (`ed76064`). Still not logged: the correlation arguments of each call by case; the `deliver` window. The ledger does not store world-call arguments | `RUN8_OPERATION_FORENSICS.md` note | n/a | Optional: store the argument map per step |
| S10 | Idempotency design | Operator keys are `op-` + hash of (run, tool, args). They never equal the delivery's `event_id`, which is the only value every delivery shares | all 14 keys | Unknown (the correlation pair is sealed) | Experiment only, with an answer to "is the key global?" |
| S11 | Persistence | Heartbeat risks list two old failed tasks from 15:08 and 15:14 on 2026-12-25 every 5 minutes | `op_events` | no | Housekeeping, not part of this scope |

Checked and found sound (no change proposed): event de-duplication by `delivery:{run}:{event_id}`; step-level resume (`market_step`); distinct write keys (14/14); kill switch (no write after `stop`); the world door never persists the token; per-run price storage; approval poller back-off.

No single defect explains all six failures. S1–S3 explain the p1 behaviour; S8 explains the owner-change omission; the dominant cause (S10/matching) is unresolved.
