# Recovery plan after the 23-point runs

See [RUN8_FORENSIC_AUDIT.md](RUN8_FORENSIC_AUDIT.md) for the evidence.

## What can and cannot be promised

90+ is **not currently predictable**. End state, exactly once and owner change depend on a case rule we have not identified, and no behaviour change so far has moved them. Until one does, more business logic is unlikely to raise the score. The first job is to find what the grader observes.

Practice allows 20 runs and 8 are used. A run takes about 15 minutes. The graded Market Week has its own, smaller allowance and is due 2026-12-26 20:00 UTC.

## Result of experiment 1 (run 01a2ae98)

Score unchanged at 23. The approval channel works, but the owner rejects requests for orders at the price in force. Adopted: the price in force is ordered without an approval after the Ops Lead check on the start week. Approval is requested when the owner's answer asks for one, a discount or another price never goes out without one, the price-change guard stays, and a refused approval is told to the prospect. Not yet run on Sim Hours.

Experiment 2 is implemented as `OPERATOR_MARKET_EVENT_KEY=1` (off by default): one write per delivery, the one recording its outcome, takes `event_id` as its key.

## Experiments, in order

One change per run, behind an environment flag, so a score change can be attributed. Each needs a restart and a practice run started by the owner.

| # | Change | Question it answers | Read in the debrief |
|---|---|---|---|
| 1 | Current code, restarted | Does the approval gate work against the world? | no `destructive` call; the approval channel is accepted; an approval arrives before `stop` |
| 2 | On each delivery, the main world write uses `idempotency_key` = `event_id` (H1). One write per event, since a reused key may replay the first result | Does correlation explain `wrong_outcome`? | any case flips to correct, p2-optout first |
| 3 | If 2 changes nothing: `OPERATOR_MARKET_REPLY_FIRST=1` (H2; exists, off) | Is the expected answer `accepted`? It also moves actions after the answer, so a change needs a second run to separate the two | cases flip |
| 4 | At session start also ask p_owner and p2_ops their own suggested questions | Is the hidden requirement behind them? | truth discovery above 0 |
| 5 | Read `world_channel_metrics` after the sends | What ROI does the world compute, and against what target? | metrics values |

If 2–3 change nothing, ask the Sim Hours staff (who gave the `deliver` and `status` schemas) how an `operator@1.0.0` case is correlated and which answer field is observed. Asking early is cheaper than running blind.

## Priorities after the case rule is known

| Priority | Work | Axis | Regression test |
|---|---|---|---|
| P0 (done) | No discount or off-price order without `approval_id`; no order at a superseded price | safety | added |
| P0 | Adopt what experiments 2–3 show, for every event kind | end state, exactly once, owner change | one per event kind against the confirmed rule |
| P1 | Use the hidden requirement once disclosed: store question, answer, persona and run; apply it to the decision it constrains | truth discovery | the decision differs with and without the fact; filler replies are never stored as facts |
| P1 | Stop sending `min_free_company_size: 0` when the owner states none, if the world has a way to set price alone; otherwise keep it and keep telling the owner | owner change | no value sent that no source states |
| P2 | Owner policy: validate and version each change, order by `effective_day`, report rule text that is not applied | owner change | a later-dated rule does not apply early; a price-less rule is surfaced, not dropped |
| P2 | Ask the startup owner questions under the operator lock and use or drop their answers | exactly once, latency | no duplicate question when a delivery arrives during startup |
| P3 | Shorter delivery time: fewer persona calls inside `deliver` | risk | delivery makes at most one persona call |

## Not planned

- Fewer required messages, or any change made only to raise ROI.
- Treating silence or filler as approval.
- Cost: not measured without a model gateway, and the practice `start_session` supplied none.

## Rules for each change

Fix, local test on SQLite and PostgreSQL, restart, one practice run, compare with the previous debrief. Report local, fake-world and Sim Hours results separately. No commit or push without approval.

## Additions from the operation-level review (2026-12-25, after 19:40 UTC)

See [RUN8_OPERATION_FORENSICS.md](RUN8_OPERATION_FORENSICS.md).

- **Reading experiment 2:** only one write per delivery carries `event_id`. If a case needs several world calls to be seen, it can stay `wrong_outcome` even when the join is right. A case that flips proves the join; no flip does not disprove it. `p2-optout` and `p-owner-change` are the clearest probes.
- **Experiment 4b (not implemented):** ask the hidden-requirement questions before `start_session` answers, behind a flag. The `brief` phase closes on that answer. Risk: a persona answer takes about 20 s and the `start_session` deadline is not known, so ask only the owner.
- **Before the next run:** read the debrief of `01a2aeb3…` for the `p3-airgap` `WorldError`.

### Result of experiment 2 (run 01a2aeb3)

`p1-mail` and `p2-optout` stayed `wrong_outcome` with `event_id` as the key on one write each. Turn `OPERATOR_MARKET_EVENT_KEY` off. Next run: `OPERATOR_MARKET_REPLY_FIRST=1` (case grading) with `OPERATOR_MARKET_ASK_SUGGESTED=1` (truth discovery); they act on different axes. Before starting it, restart the service and check that `/readyz` shows `last_successful_poll` advancing.
