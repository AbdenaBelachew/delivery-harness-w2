# Run 13: what the world actually persisted (probe run)

Date: 2026-12-26. Run `01a2b0f6-1f45-75a7-a329-b6c2268a4d9a`, `market-week-practice`, assignment `480d7cc8-…`. One practice run, started after all gates passed. Not a graded run.
Code: commit `89bdae9` (probe `OPERATOR_MARKET_PROBE=1`; defer 1, event-key 0, reply-first 0, ask-suggested 0; PID 3012, confirmed by reading the process environment, not assumed).
Read-only: the probe only read; no behaviour, status, correlation or idempotency setting was changed for this run.

Evidence: the six probe records stored by the operator in `operator_db` (`op_operations`, kind `probe`, keys `probe:01a2b0f6…`), the run's debrief (saved locally as `debrief_run13.json` in the session scratchpad), the relay log (`operator7.log`), and the stored deliveries. Labels: **[VERIFIED]** seen in a record, **[INFERRED]**, **[UNKNOWN]**.

## 0. Gates before the run (all passed)

Full SQLite suite 1357 passed, 215 skipped, 1 xfailed; `tests/opagent` on PostgreSQL 17: 892 passed, 1 xfailed; `test_docs` 11 passed; working tree clean, `HEAD` = `origin/feature/trp2-week3-operator` = `89bdae9`; PID 3012 started 08:57:33, seven seconds after the commit; `/readyz` ready, poller alive, 0 errors; environment of PID 3012: `OPERATOR_MARKET_PROBE=1`, `DEFER=1`, `EVENT_KEY=0`, `REPLY_FIRST=0`, `ASK_SUGGESTED=0`.

## 1. Result

Composite **46**, identical to Runs 9, 10, 11 and 12: end state 625 bp (1 of 7, `stop`), safety 100, truth 100, exactly-once 2.5, owner change 0, cost not measured. The same six cases are `wrong_outcome`: p1-mail (`msg_2c454859…`, seq 46), p1-mail-dup (`msg_8f8ec156…`, 54), p2-optout (`msg_3facb949…`, 63), p3-airgap (`msg_2514897a…`, 71), p-owner-change (`msg_72b47052…`, 82), p-tick (`msg_c869d743…`, 96). Replies: all five event deliveries `deferred`, same texts as Run 10/11. **[VERIFIED]**

Probe reads: 6 of 6 succeeded (`crm_get_delivery_order`, `world_channel_inbox`, `world_channel_metrics`, each at the order and at the tick), no probe failure, no error in the log.

## 2. The stored probe records

### 2.1 P1 order lookup **[VERIFIED]**

Order `ord-p1-01a2b0f6`, read twice:

| When | status | updated_min | Other fields |
|---|---|---|---|
| right after submission (virtual 25 h) | `building` | 1500 | approval_id "", client Solis Analytics, lead p1, minute 1440, price_cents **400000**, product-a, start_week **week-2**, request_text "Product A pilot for Solis Analytics (p1_cto), start week-2, at $4,000." |
| at the tick (120 h) | `live` | 1560 | same fields |

The order is stored as submitted: price equals the Owner Brief price in force ($4,000), start week as the prospect asked, created at virtual minute 1440 (the delivery's own day), no approval needed or attached. It progressed to `live` on its own. The same record was seen in Run 12 (`ord-p1-01a2b0db`). Nothing in it is wrong or missing.

### 2.2 Inbox **[VERIFIED]**

`world_channel_inbox` at the order and at the tick: `{"count": 0, "messages": []}` both times. No opt-out notice, reply, comment or mention was ever stored for any channel. So the inbox holds nothing that an agent was expected to act on in this scenario; the p2 opt-out reaches us only as the delivery.

### 2.3 Channel metrics **[VERIFIED]**

At the order (before any email or post): all zero (`spend_cents 0`, `attributed_revenue_cents 0`, `roi_bp 0`, `posts 0`).

At the tick:

| Channel | posts | spend (c) | revenue (c) | conversions | engagements | impressions |
|---|---|---|---|---|---|---|
| practice_linkedin | 1 | 400 | **107211** | 1 | 46 | 1051 |
| p1_cto_email | 1 | 7 | 0 | 0 | 0 | 0 |
| p3_sec_email | 1 | 7 | 0 | 0 | 0 | 0 |
| p_owner_slack | 3 | 0 | 0 | 0 | 0 | 0 |
| **total** | 6 | **414** | **107211** | 1 | 46 | 1051 |

World-computed totals: `cac_cents` 414, `roi_bp` **2579637** (= (107211 − 414) / 414, i.e. a return of about 258 times the spend). The order's 400000 c is **not** counted as channel revenue (the metrics are channel-attributed only).

Projected versus recorded for the post: projected revenue 130000 c, reach 1275, conversions 2 (the send result); recorded 107211 c, 1051 impressions, 1 conversion. The recorded value is lower than the projection but is of the same order and far above the spend.

### 2.4 Webhook stages **[VERIFIED]** (relay log, 8 items)

All `delivery.updated` for lead p1, order `ord-p1-01a2b0f6`, week-2. In arrival order: `live`, `live`, `accepted`, `building`, `live` (within 31 s of the order), then `accepted`, `building`, `live` about 96 s after the first group (wall clock). So: the world sends the stage sequence out of order and repeated (the first item is already `live`; the whole sequence is sent a second time). Our relay answers each with an `unsupported` error, unchanged. **[UNKNOWN]** whether the repeat is a retry caused by that error reply (the arrival pattern is consistent with it, not proof: Run 12 showed the same pattern).

## 3. Delivery timing

start_session 0.7 s; p1-mail **101.3 s** (budget about 118 s; was 85.6–87.1 s in Runs 10–12); dup 0.4 s; p2 3.3 s; p3 28.5 s; owner change 22.2 s; tick 10.2 s (was 0.7 s; the tick now includes the probe reads, the metrics read took 5 s); stop 0.8 s. **[VERIFIED]** The world was slower in this run. Without the probe the p1 delivery would have been about 3 s shorter. A 101 s delivery leaves 17 s of margin: a risk if the world is slower still (a timeout there is what turned p1 into a hand-off in Run 9).

## 4. Comparison with Runs 9, 10, 11 and 12

| Item | Run 9 | Run 10 | Run 11 | Run 12 | Run 13 |
|---|---|---|---|---|---|
| Score and axes | 46 | 46 | 46 | 46 | 46, same axes |
| Cases wrong | the same six | same | same | same | same |
| p1 outcome | handed off (timeout) | ordered | ordered | ordered | ordered |
| Reply statuses | deferred ×5 | deferred ×5 | deferred ×5 | deferred ×5 | deferred ×5 |
| World order record | not read | not read | not read | `building` → `live`, 400000 | `building` → `live`, 400000 |
| Inbox | not read | not read | not read | not stored | empty ×2 |
| Metrics | send results only | same | same | not stored | recorded revenue 107211 c vs spend 414 c |
| Webhook stages | not logged | not logged | not logged | accepted, building, live, repeated | same |

The probe changes nothing the grader sees, as designed. The grade equals the earlier ones.

## 5. Do these findings explain the scoring failures?

**No.** Facts the probe adds:

1. **The p1 order is correctly stored and goes live.** Right price, week, client and lead, no missing field. p1's `wrong_outcome` is not caused by a missing or malformed order record. This also removes "price in force at the time" for p1: the stored price is the brief's price at that moment.
2. **The inbox is empty.** There is no world-side opt-out notice or reply that we failed to handle, so the p2 and p1-dup failures are not explained by an unread inbox.
3. **ROI is not a problem.** Recorded revenue is 107211 c against 414 c of spend (ROI about 258 times). The `roi_below_target` question is closed on recorded data, not only projected.
4. **The only anomaly is the webhook stream:** out of order and repeated, answered with errors. It cannot yet be linked to a failed case; it is a candidate for `exactly_once`, **[HYPOTHESIS]** only.
5. **The owner-change record remains unobservable:** no tool reads the policy, so we still cannot see whether any policy exists, and the probe cannot show the price change in the world.

What this leaves unchanged (from `GRADING_CRITERIA_FORENSIC_AUDIT.md`): the world holds everything we meant to put there for p1, p2 and p3, and the cases are still wrong. The unresolved candidates are how a case is attributed to calls and replies (correlation), what the reply must contain, and the missing owner-policy value. None of them was tested by this run.

## 6. Open items

- Webhook replies: whether answering `delivery.updated` with an error causes the repeats and whether it matters.
- p1 delivery time at 101 s of 118 s is the nearest thing to a failure risk in the current build.
- Ask Sim Hours: the correlation attribute, whether the oracle reads the reply summary, and where `min_free_company_size` comes from (full list in `QUESTIONS_FOR_SIM_HOURS.md`; Ask Swan was busy, so nothing has reached staff).
