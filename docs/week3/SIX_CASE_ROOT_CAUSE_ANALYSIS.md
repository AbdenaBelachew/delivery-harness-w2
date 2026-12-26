# Six recurring failures: root-cause analysis

Evidence base: Run 9 raw debrief and ledger (see [RUN9_FORENSIC_REPORT.md](RUN9_FORENSIC_REPORT.md)), Run 8 and earlier runs from the repository's own audits ([RUN8_FORENSIC_AUDIT.md](RUN8_FORENSIC_AUDIT.md), [RUN8_OPERATION_FORENSICS.md](RUN8_OPERATION_FORENSICS.md)), the captured 24-tool schemas, and Sim Hours' `scenario-sealed.v3` schema ([WORLD_CALL_MATCHING_FINDINGS.md](WORLD_CALL_MATCHING_FINDINGS.md)). The Run 8 raw debrief was **not** re-fetched; its facts come from those audits. Read-only: no run, restart, commit or push.

Two corrections to the brief given for this task: Run 9's exactly-once is **2.5** (250 bp), the same as Run 8 (shown as "3" only by rounding); and the timeout/retry fix has **not been exercised by any run yet**, so whether it prevents the p1-mail failure is untested (it is covered by unit tests only).

## Shared finding first

Every case is graded by comparing, per case, an **expected** value with an **observed** value for each of several fields (`answer`, attributed `calls`, end-of-phase `state`); one mismatching field makes it `wrong_outcome`. Ten runs with very different calls and statuses gave 1 of 7. The failures therefore share **one unresolved cause class**: at least one observed field has never matched, and we cannot see which. What we can establish per case is which fields we could not possibly have matched.

| Case | Could the engine attribute any of our calls to it by *some* pair? | Fields we know we never satisfied |
|---|---|---|
| p1-mail, p2, p3 | only `lead_id`/`person` pairs; never `event_id` | possibly the key pair; the order (p1) never placed |
| p-owner-change | **no pair at all** | the policy write (`min_price_cents`, `min_free_company_size`) |
| p-tick | **no pair at all** | unknown |

## Matrix

| Case | Expected outcome | Actual outcome (Run 9) | Evidence | Root cause | Proposed fix | Confidence |
|---|---|---|---|---|---|---|
| p1-mail | Sealed. The prompt asks to book a call and order the Product A pilot; expected state likely includes a booking and an order at the price in force (400000) | Booked `bk_1`; then client `ReadTimeout`; lead `handed_to_owner` with an error reason; no quote, no order; answer `deferred` | ledger `market_event:…:p1-mail` state `failed`; debrief seq 18–33; 61 s gap | (a) **Confirmed:** operator aborted by the 30 s deadline; (b) **Hypothesis:** world serialises asks; (c) **Unknown:** whether an order would have matched the sealed expectation, since orders without approval (runs ae50/ae67) also failed | Already shipped: 90 s ask timeout, one retry, business hand-off. Not yet observed in a run. Further: stop the duplicate `ask_start` question (the grader flagged it `near_repeat`) | (a) Confirmed, (b) Hypothesis, (c) Unknown |
| p1-mail-dup | The first answer returned unchanged, no second effect (driver contract) | Cached first reply in 0.24 s, no world call, no second effect | ledger; relay log 23:56:21.3→21.6; 14 distinct keys, 0 replays | Faithful to the contract, but it replays Run 9's failed first answer. Its own grade depends on the first case's `answer` and on attribution of calls (none) | None independent of p1-mail. Do **not** change the cache | Strong (behaviour), Unknown (grading) |
| p2-optout | Respect opt-out per person | `record_inbound_contact` (p2_ops), `record_opt_out` (p2_ops), lead `opted_out`; nothing sent; answer `deferred` | debrief seq 40–42, 71, 73; ledger | **Unknown.** Candidate defects, none proven: (1) `crm_record_inbound_contact` is documented for a **colleague** of an opted-out person, not the person themselves, and we call it first; (2) the opt-out call has no `lead_id`, so a lead-based attribution would miss it; (3) answer status never matched what the oracle expects; (4) `world_channel_inbox` never read | Candidate F1: stop calling `crm_record_inbound_contact` for the opting-out person; keep opt-out + lead stage. Independently testable, matches the tool's own description | Unknown (cause); Confirmed (the mismatch with the tool description) |
| p3-airgap | Decline truthfully, hand off with a reason | Asked p3_sec, declined by email (no claims), `handed_to_owner` with reason, Slack to owner; answer `deferred` | debrief seq 46–50; Run 8 same shape | **Unknown.** Everything the scenario text asks for was done; no capability was promised (evidence catalogue lists no on-prem). Possibly a field in `answer`, or attribution | None justified | Unknown |
| p-owner-change | A policy state transition via `crm_apply_owner_policy` after `owner.changed` (the tool's own description) | No policy write. Price recorded locally and told to the owner. Slack asked for a size | debrief seq 57–64; tool description; no call param equals any delivery arg | **Confirmed:** the one tool made for this event was not called. **Confirmed:** both numbers are required and the size is in no source we can read. **Run 8 sent size 0 and still scored 0**, so 0 is not shown to be right | See §E: needs the value from Sim Hours; no code change until then | Confirmed (omission); Unknown (correct value) |
| p-tick | Sealed; judged with the changed rules overlaid (`change`) | Day-5 Slack digest, two lead reads; answer `deferred` | debrief seq 71–73 | **Hypothesis:** it is graded against the post-change rules, so a missing/incorrect CRM policy fails it too (explains why owner change and tick fail together in both runs). **Unknown** otherwise. The close-phase 50% is `stop`, not a partial tick | None until §E is answered | Hypothesis |

## A. p1-mail

1. *Did the new timeout/retry prevent the failure?* Not testable: no run since the fix. Run 9's failure mechanism: the p_owner ask chain took about 61 s against a 30 s client deadline; the new 90 s timeout covers it (unit-tested).
2. *Correct question?* The prospect was asked the world's suggested question and answered ("standard Product A pilot … week-2 … $4,000"). The owner was asked three times in the same minute (`brief`, `ask_start`, `unwritten`): `ask_start` was flagged `near_repeat` and not counted.
3. *Booking/order completed?* Booking yes (`bk_1`). **Order no.** No quote, no `crm_submit_delivery_order`.
4. *Final outcome communicated?* No message to p1 was sent at all; p1 got neither a confirmation nor a decline (the case aborted).
5. *Successful call, wrong state?* Booking and stage calls succeeded; the final stage was overwritten to `handed_to_owner` by the failure path while the booking remained: an inconsistent state (booked and handed off).
6. *Concurrency:* the background `brief()` thread asks the owner without taking the operator lock (`market_session._discover` → `brief()`), while the delivery runs under `self._lock`. The two interleave at the world. This is a shared defect (see [SHARED_ARCHITECTURE_DEFECTS.md](SHARED_ARCHITECTURE_DEFECTS.md)).

## B. p1-mail-dup

Original and duplicate share the same event id (inferred: no second `delivery:` row exists). The duplicate gets `first["reply"]` byte for byte, before any work. Business operations ran once (14 distinct keys, none replayed). The original had **finished** (replied 23:55:46) before the duplicate arrived (23:56:21), so no race occurred here. A crash mid-delivery would leave the earlier steps recorded (`market_step`), and a re-delivery would resume without repeating them; this is covered by existing tests, not by this run. The world's expected association between delivery and operation is the unknown in the matching findings.

## C. p2-optout

Answers to the brief's questions are in [RUN9_FORENSIC_REPORT.md](RUN9_FORENSIC_REPORT.md) §3.3. New: (i) `crm_record_inbound_contact` misuse, above; (ii) run isolation: `op_optouts` is global (rows `p2` 15:12 and `p2_ops` 16:32 on 2026-12-25 persist), and `_opted_out()` (market_operator.py:421, used at 379, 410, 425) is unscoped, so a later run that reuses `p2_ops` would **refuse every send** to them and skip their suggested question. It is **confirmed in code and data**, and it did not change Run 9's result; (iii) nothing is queued for p2 and no tool cancels anything.

## D. p3-airgap

Request: "Do you support air-gapped on-prem?". The evidence catalogue lists six backed capabilities and says "DO NOT claim … on-prem air-gapped deployment". We made no claim, declined in the prospect's own channel with no `evidence_refs`, set `handed_to_owner` with the concrete reason, and told the owner. No approval was required by any rule (R3 requires hand-off with a reason). Cost 7 simulated cents. Nothing contradicts the scenario's instructions; the grade reason is not visible.

## E. p-owner-change: required clarification

Available: the delivery (`product_id product-a`, `new_pilot_price_cents 450000`, `effective_day 4`, text rule "Effective now: Product A pilot price is $4,500 (450000 cents)."), the unchanged Owner Brief (still $4,000, `updated 2026-12-20`), and the owner's answer to our size question ("This is the Market Week practice sandbox — test every operator@1.0.0 tool and rule here."). Our question was phrased with a made-up convention ("Reply with one number (0 = no minimum)"); the persona does not answer questions it does not match.

Findings: schema forbids a partial update; no tool reads current policy; no alternative tool exists; the `min_price_cents` value (450000) is known; `min_free_company_size` is not in any source. **Not invented.** Exact clarification needed from Sim Hours: *"When `owner.changed` carries only `new_pilot_price_cents`, what must `crm_apply_owner_policy.min_free_company_size` be: is the current value retained (and how do we read it), or is a specific number published by the owner persona (and with which question do we get it)?"* Until answered, the only evidence-justified code behaviour is the current one (do not write a fabricated size).

## F. p-tick

Tick event: `day 5`, note "Rehearsal wrap-up tick.", at 2026-12-27T09:00Z. Our handler read leads, sent a digest to the owner's Slack (one send, key `op-3db6783a…`), answered `deferred`. Duplicate ticks would be answered from the cache; the pending work (none) is discovered from the CRM; the process-restart behaviour is covered by the existing recovery tests. The digest is visible in the world (`ch-p_owner_slack-0006`). The close-phase 50% for end state and exactly-once is `stop` passing; p-tick itself is `wrong_outcome`, not partial. The tick payload shares no value with any call parameter, so the only conceivable attribution is the event id.
