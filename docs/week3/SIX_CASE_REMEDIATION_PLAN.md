# Remediation plan for the six cases

Status: **proposal; nothing here is implemented.** Supersedes the open items of [90_PLUS_REMEDIATION_PLAN.md](90_PLUS_REMEDIATION_PLAN.md) (A1–A3 shipped in `ed76064`).

## What the evidence now justifies

The grader's rule is known in form ([WORLD_CALL_MATCHING_FINDINGS.md](WORLD_CALL_MATCHING_FINDINGS.md)) but its sealed values are not. So only changes that are **defects against documented tool semantics** or **observable operator faults** are justified as code. Everything aimed at the sealed expectation is an experiment, and needs a run or an answer from staff.

## 1. Safe, independently testable changes (candidate set, wait for approval)

| ID | Change | Why (evidence) | Regression tests required | Expected effect |
|---|---|---|---|---|
| R1 | Do not call `crm_record_inbound_contact` for the person who opts out; keep it for a colleague of an opted-out person (R5) | the tool's description; S6 | opt-out writes exactly `crm_record_opt_out` + stage; colleague case still records inbound; nothing sent to the opted-out person | none shown; removes a documented misuse |
| R2 | Make `brief()` and deliveries not interleave; skip `ask_start` when the same owner question was answered in the brief | S1; the grader itself ignored the repeat as `near_repeat` | two threads: asks never overlap; delivery total time stays inside 85 s; truth-discovery question still asked once | protects p1 from a repeat of the abort |
| R3 | Do not downgrade a booked lead to a bare error hand-off: keep `call_booked` stage and hand off by message only when only a read failed | S3 | read fails after booking: stage stays `call_booked`, owner told, no duplicate writes on re-delivery | removes the inconsistent state |
| R4 | Scope the opt-out check that blocks world sends to the current run (the global table stays for the Operator's own channels) | S5; confirmed rows persist | opt-out in run A, same id in run B: allowed; opt-out in the same run: every send refused; restart keeps it | removes a latent risk for the graded run |

Each would be added with tests on SQLite and PostgreSQL, and the existing safety/truth tests must stay green. Not proposed: any change to `handled`/`deferred`, any invented policy value, any change to the dup cache, any Week 2 file.

## 2. Owner policy: blocked on an answer, not on code

`crm_apply_owner_policy` needs `min_free_company_size`; no source gives it; sending 0 (Run 8) and sending nothing (Run 9) both scored 0. Do not guess. Once Sim Hours answers (question in [SIX_CASE_ROOT_CAUSE_ANALYSIS.md](SIX_CASE_ROOT_CAUSE_ANALYSIS.md) §E), the change is small: call the tool with `min_price_cents` from the event and the confirmed size, key by event id; tests: value from owner only, no write when absent, replay safe.

## 3. Experiments (each costs a practice run; each needs its own approval; one variable at a time)

| ID | Variable | Hypothesis | Prerequisite | Decision rule |
|---|---|---|---|---|
| E1 | Reply-first (`accepted`, work after the reply) | the grader attributes work from the case record onward | none | unchanged 1 of 7 with the same cases → drop it |
| E2 | `idempotency_key == event_id` on the one main write of each delivery (already coded, `OPERATOR_MARKET_EVENT_KEY=1`), now **together with** R1 | the only pair that can span all six cases is `event_id → idempotency_key` | answer on key scope (or accept one write per delivery) | any case turns correct → keep and extend; none → drop |
| E3 | Read `world_channel_inbox` once per delivery (read-only) | opt-out notices and replies arrive there | approval | log-only first; no behaviour change |

Do not combine E1/E2. E2 was already tried partially in run `01a2aeb3`; its failure does not exclude the pair (see findings §4).

## 4. Questions for Sim Hours (send before spending runs)

See [WORLD_CALL_MATCHING_FINDINGS.md](WORLD_CALL_MATCHING_FINDINGS.md) §6 (seven questions). Highest value first: (1) the correlation pair, (3) key scope, (5) the minimum company size, (2) which observed fields are graded for the opt-out.

## 5. Order

1. Approve R1–R4 (or a subset) → implement with tests → SQLite + PostgreSQL → commit/push only on approval → restart only if deployment differs.
2. Send the questions.
3. Then, and only then, choose E2 or E1 for one practice run.

## 6. Expected score impact (unverified)

Cannot be computed honestly: the weight of a single case in the composite is not published (end state shows 625 bp for 1 of 7 only because `stop` passes). R1–R4 are expected to change **no** score by themselves. The only items with a plausible score effect are the owner-policy value (answer needed) and one of E1/E2 (chance unknown). The current 46 is safety 100 + truth 100 with end state 6, exactly-once 2.5, owner change 0; the remaining 54 points are all in the three sealed axes.
