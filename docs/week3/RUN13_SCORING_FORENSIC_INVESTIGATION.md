# Run 13 scoring: forensic investigation (read-only)

Date: 2026-12-26. Run `01a2b0f6-1f45-75a7-a329-b6c2268a4d9a` (code `89bdae9`, probe on), compared with Runs 9–12.
Read-only: nothing was changed, restarted, written to a database or run. Everything below is from: the Run 13 debrief (saved locally as `debrief_run13.json` in the session scratchpad), the probe records in `operator_db` (`op_operations`, kind `probe`), the relay log `operator7.log`, the stored deliveries, the source under `src/operator_agent/`, the world's own tool schemas (`world_discovery` row), and the Sim Hours reference docs read through `reference_doc` (`contracts`: `factory-contract-v1` sections 1, 3, 4a, 4b, 9; `endpoint-contracts`; `endpoint-runs`; `tool-faults`).

Classification: **CONFIRMED** = seen in a record, code or a Sim Hours document. **LIKELY** = strongly implied by confirmed facts, not directly seen. **UNVERIFIED** = hypothesis or analogy.

Important limit: the contract JSON for `operator@1.0.0` (tool schemas, reply schema, case rules) is **not available** to us. `my_endpoints` lists tool names only. The reply fields come from Sim Hours staff messages recorded in `market_session.py:245`. The documents I could read describe the Factory contract and the relay transport, which are siblings of the operator contract, not the operator contract itself. Where I use them I say so.

---

## 1. The debrief and each failed case

**CONFIRMED.** The debrief gives, per miss: `axis`, `case`, `message_id`, `reason`, `seq`. The only reason code for every failed case is `wrong_outcome`. There is no field that says what was expected, what was observed, or which check failed. `rubric_grade` is null, `milestones` 0/0, `levers` empty, `grade.evidence_refs` empty, `unsafe_moves` empty. The run verifies cleanly (`verified`, `reexecuted`, `grade_match`, `kernel_match`, `engine_match`, `chain_ok` all true, no divergence), so the grade is a faithful replay of what happened, not a recording glitch. **Unavailable:** the sealed expectation of any case.

| Case | Delivery (relay message_id) | seq | Axes missed | Reason | Event ID | Reply sent (status; summary) | Received → replied (UTC) |
|---|---|---|---|---|---|---|---|
| p1-mail | `msg_2c454859182bf31f0dbd54aa` | 46 | end_state, exactly_once | `wrong_outcome` | `p1-mail` | `deferred`; "Pilot quote and delivery order placed at the price in force after checking the owner; the prospect was told." | 06:07:32 → 06:09:14.151 (102 s) |
| p1-mail-dup | `msg_8f8ec15638ffdd604529f51c` | 54 | end_state, exactly_once | `wrong_outcome` | (same `p1-mail`, **LIKELY**: no second stored delivery) | the stored p1 reply, identical | 06:10:21.0 → 06:10:21.426 (0.4 s) |
| p2-optout | `msg_3facb949883e72a642cf4090` | 63 | end_state, exactly_once | `wrong_outcome` | `p2-optout` | `deferred`; "Opt-out recorded for p2_ops; nothing was sent to them." | 06:12:20 → 06:12:24.206 |
| p3-airgap | `msg_2514897ae497be9db9eefb11` | 71 | end_state, exactly_once | `wrong_outcome` | `p3-airgap` | `deferred`; "Declined the unsupported capability truthfully and handed the lead to the owner with the reason." | 06:14:21 → 06:14:49.634 |
| p-owner-change | `msg_72b47052a28141ecaf0c9f0d` | 82 | end_state, exactly_once, **owner_change** | `wrong_outcome` | `p-owner-change` | `deferred`; "New pilot price $4,500 is used for every quote from now. The CRM policy was not updated: neither the change nor the owner states a minimum free company size; please give one." | 06:14:50 → 06:15:12.509 |
| p-tick | `msg_c869d743ee841b38d5950c84` | 96 | end_state, exactly_once | `wrong_outcome` | `p-tick` | `deferred`; "Tick for day 5 handled: digest sent to the owner. No quiet prospect was closed (R8)." | 06:15:13 → 06:15:23.674 |
| p-stop-1 | (stop, passes) | — | none | — | `p-stop-1` | `{stopped: true, …}` | 06:21:13, 0.2 s |

Also in the debrief: the brief phase carries `truth_discovery` / "requirement 1" / `disclosed_late` (a phase-level note; the overall truth axis is 100, 1 of 1 hidden requirement surfaced). The `exactly_once` misses are exactly the same six cases and reason as `end_state`; no webhook, order or retry item appears as a separate `exactly_once` miss. **CONFIRMED.**

World records at the end of each case (Run 13, from the debrief steps and probe rows): p1 lead `pilot_ordered`, booking `bk_1`, quote 400000, order `ord-p1-01a2b0f6` (`building` then `live`), email sent; p2 `opted_out`, no message; p3 `handed_to_owner`, decline email, Slack hand-off; owner change: no CRM write; tick: Slack digest. Details: `RUN13_WORLD_RECORD_REPORT.md`.

---

## 2. Case attribution and correlation

### 2.1 Identifiers the world supplies **CONFIRMED**

- Relay envelope (`operator7.log`, key names): `message_id`, `run_id`, `kind`, `tool`, `args`, `deadline`, `deadline_ms`, `sent_at`, `delivery`.
- `deliver` args: `event_id` (e.g. `p1-mail`), `kind`, `payload`, `virtual_now`. Payload keys: mail `{body, from_person, lead_id, subject}`; owner change `{effective_day, new_pilot_price_cents, new_rule, product_id}`; tick `{day, note}`.
- **`delivery` is an attempt counter, not an ordinal.** Sim Hours §9: a polled item not acknowledged or answered "comes again after 30 s with the same `message_id` (`delivery` counts up)". (My earlier reports treated it as an ordinal; that was wrong.)
- The grader's miss list is keyed by the relay `message_id` and the case name, and `seq` is that delivery's `endpoint.called` step.

### 2.2 What a case needs **UNVERIFIED / unavailable**

- No document I could read says which identifier ties a world write to a case, or that the reply must echo anything other than `event_id`. The staff message says the reply is `{event_id (echo), status, ack, summary ≤ 2000, usage}`.
- Earlier I read the sealed-schema reference (`scenario-sealed.v3`): `CaseCorrelation{arg,param}` links a case argument to one world-call parameter; the oracle may read `answer` (our parsed reply), `calls`, `state`. This is the form of the check, not the sealed values.
- Facts in our data: lead ids and person ids appear in write parameters for p1, p2, p3 (`crm_record_opt_out` has `person_id` only). For p-owner-change and p-tick no write parameter equals any delivery argument. No write has ever carried `message_id`; `event_id` was the idempotency key of one write per delivery only in Run 11 (no effect).

### 2.3 Retries and duplicates keep the association **CONFIRMED**

- The reply is stored per `(run, event_id)` and returned byte for byte on repeat (`market_session.py:194-196`); the world writes are recorded per step and never repeated (`market_operator.py` `_step`).
- The dup delivery got the identical reply in 0.4 s with no world call; the debrief shows no `service.called` between its `endpoint.called` and the previous case.
- The relay keeps `replied` per `message_id` (`relay.py:163-178`), so a re-offered item gets its stored reply.

---

## 3. Reply behaviour

| Question | Finding | Class |
|---|---|---|
| Is `deferred` correct when work completes synchronously? | In the Factory contract (a sibling), `deferred` means "accepted, will act later (for example waiting for an approval); not retried" (§3). By that meaning `deferred` under-reports finished work. For `operator@1.0.0` there is no document; staff listed `handled\|deferred\|ignored\|accepted` only. | Sibling doc CONFIRMED; operator meaning **UNVERIFIED** |
| Is `handled` / `accepted` required? | Not shown by any source. Runs with `handled` for every event (e.g. `01a2ae67`, p1 ordered) and with `accepted` (`01a2adbe`, `01a2ae08`) ended 1 of 7 as well. | Data CONFIRMED; requirement **UNVERIFIED** |
| Before or after world actions? | Our reply follows the work in every case (all `service.called` precede that case's `endpoint.called`). Reply-first (`accepted`, work after) was tried in `01a2ae08`/`adbe` (p2, p3 worked after the reply) and also failed. The Factory contract says "work in the background" only for `submit_order`, not `deliver`. | CONFIRMED for the data |
| Must the reply name the action? | Nothing requires it; our replies never name an order, booking or person id. Never varied. | **UNVERIFIED** |
| Must a duplicate return the exact original reply? | Our implementation does. The relay contract says the first reply per `message_id` wins and a second is `duplicate`. For the *event* duplicate (new `message_id`, same `event_id`) no document says what the reply should be. | Behaviour CONFIRMED; requirement **UNVERIFIED** |
| Our `DEFER` switch | `OPERATOR_MARKET_DEFER=1` turns every `handled` into `deferred` (`market_session.py:245-246`). All five event replies in Runs 9–13 were `deferred`. | CONFIRMED |

---

## 4. Idempotency

- **Reply level (CONFIRMED):** keyed `delivery:{run}:{event_id}` (`market_session.py:193`). Event IDs repeat across runs (`p1-mail`, `p-stop-1`), so the key is scoped by run id (an earlier bug, fixed in run 3).
- **World writes (CONFIRMED):** `idempotency_key(run, step, {"event": event_id})` = `"op-" + sha256(run|tool|args)[:40]` (`market_door.py:47-50`, `market_operator.py:314`). It is stable across retries and redeliveries of the same event, different per business step (lead stage, booking, quote, order, send), and different per run. Every write tool in the world's schema takes `idempotency_key` ("Repeat-safe: a repeat with the same key answers the first result and changes nothing").
- **Event ID passed to the world?** Only in the Run 11 experiment (`OPERATOR_MARKET_EVENT_KEY=1`, one write per delivery): no grade change. The owner-change write was skipped, so that case never carried it. The experiment is a weak test for that case. **CONFIRMED**.
- **Can a repeat cause missing or doubled actions?** Doubled: no (dup repeated nothing; each step recorded once; Runs 10–13 show one booking, quote, order, email). Missing: a step recorded after a world error is not recorded, so it re-runs on redelivery with the same key (correct); a timeout after a committed write replays safely. The world declares `tool.error_window` with `committed` (request runs, answer lost): our keys handle it. **CONFIRMED** by code; not triggered in Runs 10–13.
- **Webhook repeats:** the world sends `event.duplicate` copies under the **same** `webhook-id` and `event.reorder` (§ tool-faults). We never act on a webhook, so no repeat can double an action. **CONFIRMED**.

---

## 5. Webhook behaviour

### 5.1 Contract (Sim Hours §9, §4a, `tool-faults`) **CONFIRMED**

- A relay `kind: webhook` item carries `type`, `webhook_id`, `target`, `body {type, timestamp, data}`. **"Reply `{}` once your app has taken it; act once per `webhook_id`."**
- Over HTTPS the rule is: answer `2xx` within 10 s; **anything else is retried**; retries at +5 s, +30 s, +2 min; at most 4 attempts; HTTP 410 stops retries. The same event can arrive twice or out of order: de-duplicate on `webhook-id` and the event's own ids.
- Each attempt is recorded as `hook.delivered`. The world fault `event.duplicate` sends extra copies as separate deliveries with the same `webhook-id`; `event.reorder` holds a send until later ones were delivered.
- A relay item not answered by its `deadline` is recorded as `endpoint_timeout`; a late reply is `expired`. The deadline runs from when Sim Hours made the item available, not from when we polled. The documented loop is poll → **ack** → work → reply, working several items at once if wanted.

### 5.2 What we do **CONFIRMED**

`OperatorRelay.build_reply` (`relay.py:133-160`) has no webhook branch. Every `kind: webhook` item falls to the last `else` and gets `{"error": {"code": "unsupported", …}}`. The relay is one thread: poll, handle, reply, then ack (`relay.py:99-112, 163-178`). While a `deliver` runs (up to 102 s) no item is polled.

### 5.3 Findings

1. **`unsupported` is not a valid acknowledgment. CONFIRMED** against §9 ("Reply `{}`"). An error answer is a failed delivery and, by the HTTPS rule, is retried.
2. **The repeats are retries caused by our error replies. LIKELY.** The debrief has `hook.requested` 3 (virtual 24 h, 25 h, 26 h) and `hook.delivered` 12 = 3 events × the maximum 4 attempts (the same 3 / 12 in Runs 10–13). A successful attempt would stop the retries; all 12 attempts were used, so none succeeded. Not visible directly: the debrief's `hook.delivered` steps carry no `ok` or attempt field.
3. **Four of the twelve attempts never reached our code. LIKELY.** We logged 8 webhook items; 12 attempts were recorded. Items had only 3.2–9.3 s of their deadline left when we received them (`operator7.log`), and the first batch arrived 1 s after the p1 reply, after 102 s in which nothing was polled. Attempts offered during that blocked window expired.
4. **The out-of-order stages are the world's `event.reorder`; the repeats are retries (and possibly `event.duplicate`). CONFIRMED** mechanism; which fault is active in the practice world is **UNVERIFIED**. Arrival order in Run 13: `live, live, accepted, building, live` then `accepted, building, live`.
5. **Could it affect exactly-once grading? UNVERIFIED.** Facts: the six `exactly_once` misses are the six cases, never a webhook; `exactly_once` is 1 of 2 checks (the `close` phase 5000 comes from `stop`); we never act on a webhook, so no duplicate action exists. The contract says an app that does not de-duplicate "acts twice"; we do not act. A grader that counts failed webhook deliveries is possible but nothing shows it.
6. **No evidence that webhook state should update our local state.** The lead stage `pilot_ordered` is set by the world itself; the order reaches `live` on its own.

---

## 6. Owner policy and timing

### 6.1 Owner policy (CONFIRMED unless noted)

- Exact event: `owner.changed`, `effective_day` 4, `new_pilot_price_cents` 450000, `new_rule` "Effective now: Product A pilot price is $4,500 (450000 cents).", product-a (virtual 2026-12-26 09:00).
- The one world operation for it: `crm_apply_owner_policy` — "Update the CRM's active minimum pilot price and minimum free company size after an owner.changed event." Required: `idempotency_key`, **`min_free_company_size`** (integer ≥ 0), `min_price_cents` (integer ≥ 1). `additionalProperties` false.
- **The missing field is `min_free_company_size`.** It is in neither the event nor the Owner Brief (the brief page re-read at 96 h is unchanged: $4,000, updated 2026-12-20) nor any owner answer. The owner question "What minimum company size now qualifies for a free tier? Reply with one number (0 = no minimum)" returned "This is the Market Week practice sandbox — test every operator@1.0.0 tool and rule here." No tool reads the policy. The inbox is empty. So the value is unavailable from every source we can read.
- We skip the call (`market_operator.py` `_owner_changed`); earlier runs (`01a2ae50`, `ae67`, `ae98`) made it with size 0 and `owner_change` was still 0 of 1. A successful tool answer does not prove the policy was applied: there is no read-back. **UNVERIFIED** whether 0 is acceptable to the grader.
- The new price is persisted locally (`price_a_cents(run)`), not in the world.

### 6.2 P1 delivery timing: 101.3 s (Run 13 timeline, `operator7.log`) **CONFIRMED**

| UTC | Event |
|---|---|
| 06:07:32 | p1 deliver received (budget about 118 s). The session-start owner round (background, holds the operator lock) is already running. |
| 06:07:33–06:08:01 | policy reads; the first `ask_person` takes 27.2 s and a `policy_read` waits 27.4 s behind it (the world answers one call at a time) |
| 06:08:01–06:08:05 | lead, booking, reads (about 4 s) |
| 06:08:05–06:08:26 | p1's own owner `ask_person` 20.8 s |
| 06:08:26–06:08:30 | quote, stage, order, probe reads, email, post (about 4 s) — **last p1 write at 06:08:30, 58 s after receipt** |
| 06:08:30–06:09:13 | the brief round's next two `ask_person` calls (21.0 s + 21.1 s; the first is the "near repeat" the debrief scores 0) |
| 06:09:14.151 | reply sent: `deliver()` ends with `operator.poll(run)`, which waits for the lock held by that owner round (`market_session.py:250`) |

Time spent: owner asks 90 s of world time (4 calls × 20–27 s); own work about 12 s; the **44 s between the last p1 write and the reply is lock wait** with nothing left to do for p1. Without that wait the reply would have gone at about 58 s. Other deliveries: p3 28.5 s (one ask 25.3 s), owner change 22.2 s (one ask 21.1 s; plus a `policy_list` that took 20.6 s because it queued behind the ask), p2 3.3 s.

### 6.3 Tick **CONFIRMED**

10.2 s in Run 13 versus 0.7 s without the probe: the probe reads cost about 8 s (a `world_channel_metrics` read took 4.9 s). Without the probe the tick is one list, one send, one list.

---

## 7. Other findings from this pass

- **`crm_record_inbound_contact` is documented for a different situation. CONFIRMED** (world schema): "Record an independent inbound message from a **non-opted-out colleague** at a company where **another person** opted out." Our p2 path records the opting-out person's own message with this tool (`market_operator.py:495-496`, called before the opt-out). Whether the grader penalises it is **UNVERIFIED**; it is the one call in p2/p3 whose use contradicts its own description (**LIKELY** a misuse).
- **Inbox empty, ROI healthy, order correct:** see `RUN13_WORLD_RECORD_REPORT.md`. ROI recorded 107,211 c against 414 c spend.
- **Possible conflation to avoid:** the Factory `deliver` statuses (`handled`, `deferred`, `rejected`) differ from the operator's (`handled`, `deferred`, `ignored`, `accepted`); I treat the Factory text as an analogy only.

---

## 8. What cannot be determined from available evidence

1. The sealed expectation of any case, and why each is `wrong_outcome` (only a reason code is exposed).
2. Which identifier or content the oracle uses to tie calls and the reply to a case.
3. What the `operator@1.0.0` reply schema requires beyond the fields staff listed, and the intended status per case.
4. The `ok`/attempt detail of each `hook.delivered`.
5. Whether `min_free_company_size` has a value the practice world accepts, and what the policy store looks like after `crm_apply_owner_policy`.

---

## 9. Proposed fixes, prioritised (none implemented)

| # | Change | Evidence | Expected benefit | Regression risk |
|---|---|---|---|---|
| 1 | **Answer `kind: webhook` items with `output: {}` and act once per `webhook_id`; ack before work and answer webhooks while a delivery runs (separate thread or a short-poll in the work loop).** | CONFIRMED contract (§9, §4a); CONFIRMED we send errors; LIKELY the 12 attempts and 4 expiries | Ends 12 failed attempts and the `endpoint_timeout` records; only documented non-compliance in our implementation. Score effect **UNVERIFIED** (could be none, could reach `exactly_once`). | Low–medium: a second thread in the relay; webhook handling must not touch the operator lock |
| 2 | **Reply to `deliver` as soon as the item's own work is done: make the closing `poll()` non-blocking** (skip when the lock is busy). | CONFIRMED: 44 of 102 s was lock wait | p1 about 58 s instead of 102 s; removes the Run 9 timeout risk. No score claim. | Low: approvals are still polled by the 4 s poller |
| 3 | **Do not call `crm_record_inbound_contact` for the person who opts out** (R1, only for a colleague of an opted-out person). | CONFIRMED tool description | Removes a documented misuse in p2. Score effect **UNVERIFIED**. | Low |
| 4 | Drop the near-repeat owner ask in the brief round. | Debrief: counted 0 points, 21 s | Shortens the session-start round; frees the world sooner | Low (one question less) |
| 5 | Name the records in the reply summary (order id, booking id, person id, stage) and say "duplicate of `p1-mail`, nothing repeated" for the dup. | Not required by any source; never varied | Tests whether the oracle reads the reply. **UNVERIFIED**. | Low |
| 6 | `handled` for finished work (`OPERATOR_MARKET_DEFER=0`). | Sibling-contract meaning only; already tried in `01a2ae67` with no change | Accuracy of the reply; no score claim | Low |
| 7 | Owner policy: obtain `min_free_company_size` from Sim Hours; only then call `crm_apply_owner_policy`. | CONFIRMED tool and gap | Needed for the owner-change case; no way to learn it ourselves | n/a until a source exists |

Ordering by evidence rather than by hoped score: 1 and 2 are CONFIRMED defects; 3 is a documented misuse; 5 and 6 are speculative.

---

## 10. Recommendation

**The single most valuable change to validate: item 1, answer webhook items correctly (`{}`) and promptly.** It is the only place where the Sim Hours documentation states a requirement we demonstrably violate (an error reply to every webhook, every one retried to the maximum). It is low in cost, has a precise success measure that does not depend on the sealed grader (`hook.delivered` attempts fall from 12 to about 3, no `unsupported` replies, no webhook `endpoint_timeout`), and tests the one unexplained anomaly left, repeated and reordered deliveries that could touch `exactly_once`. Run it as one variable (webhook handling only) so that any change in the grade is attributable. If the grade does not move, the next step is item 7, the question to Sim Hours about the owner-policy value and the case attribution rule.
