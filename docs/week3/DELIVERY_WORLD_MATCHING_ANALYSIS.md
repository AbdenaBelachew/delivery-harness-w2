# Delivery ↔ world-call matching analysis

Question: for each failed case, does a world-call argument carry the expected delivery value, and could the grader associate the call with the delivery? Nothing here guesses the grader's rule; where the data cannot answer, the answer is "unknown".

Sources: the Run 9 debrief (parameters of all 31 world calls), the operator ledger (`op_operations`), the relay log, the captured schemas of the 24 world tools, and the earlier runs recorded in [RUN8_FORENSIC_AUDIT.md](RUN8_FORENSIC_AUDIT.md), [RUN8_OPERATION_FORENSICS.md](RUN8_OPERATION_FORENSICS.md) and [QUESTIONS_FOR_SIM_HOURS.md](QUESTIONS_FOR_SIM_HOURS.md).

## 1. What a delivery carries, and what our calls carry

Delivery arguments: `event_id`, `kind`, `virtual_now`, `payload` (`body`, `from_person`, `lead_id`, `subject`; for owner.changed: `effective_day`, `new_pilot_price_cents`, `new_rule`, `product_id`; for tick: `day`, `note`). The relay envelope also has `message_id`, `delivery` (int), `deadline`, `deadline_ms`, `run_id`, `sent_at`.

| Case | Delivery value | Appears in a world-call argument? (this run) | Which |
|---|---|---|---|
| p1-mail | `lead_id` p1 | yes | `crm_upsert_lead.lead_id`, `calendar_book_call.lead_id` |
| p1-mail | `from_person` p1_cto | yes | `calendar_book_call.attendees` |
| p1-mail | `event_id` p1-mail | **no** | our keys are hashes (`op-…`) |
| p2-optout | `lead_id` p2 | yes | `crm_record_inbound_contact.lead_id`, `crm_upsert_lead.lead_id` |
| p2-optout | `from_person` p2_ops | yes | `crm_record_inbound_contact.person_id`, `crm_record_opt_out.person_id` |
| p2-optout | `body` | partly | inside `crm_record_inbound_contact.note` ("Unsubscribe\nPlease opt me out permanently."), not equal to `body` |
| p2-optout | `event_id` p2-optout | **no** | |
| p3-airgap | `lead_id` p3, `from_person` p3_sec | yes | `crm_upsert_lead.lead_id`, `world_channel_send.to` / channel id `p3_sec_email` |
| p3-airgap | `subject` | partly | email subject `Re: Air-gapped deploy?` |
| p-owner-change | `new_pilot_price_cents` 450000 | **no world call at all** | `crm_apply_owner_policy` not called; the price appears only in a Slack body ("$4,500") |
| p-tick | `day` 5 | only in free text | Slack digest "Day 5 digest…" |

So `lead_id` and `person_id` equal to the delivery's values were present for p1, p2 and p3, and those cases were still `wrong_outcome`. If the grader's rule were "some call parameter equals the delivery's `lead_id` or `from_person`", p2 and p3 would already satisfy it. This does not prove the rule is something else (the grader may need a *specific* parameter of a *specific* tool), but it removes the two simplest candidates.

`event_id` as a value in a call argument was present in no call in Run 9. In Run `01a2aeb3` (experiment on) it was the `idempotency_key` of two writes (order and opt-out), with no change in result, but only those two writes carried it and that run's relay failed after `p3-airgap`.

## 2. The invariance matrix (the strongest evidence in the data)

End-state was **1 of 7 (only `stop`)** in every run with a graded outcome, across behaviours that differ in everything we can control:

| Run | World writes | Reply status | Other differences | End state |
|---|---|---|---|---|
| 01a2adbe | none (policy reads only) | n/a | | 1 of 7 |
| 01a2ae08 – 01a2ae67 | bookings, sends, opt-out, orders/quotes | handled/deferred mix | persona questions, orders without approval | 1 of 7 |
| 01a2ae98 (Run 8) | same, approval requested instead of order | handled | policy applied with min_free 0 | 1 of 7 |
| 01a2aeb3 | as Run 8 + `event_id` as key of two writes | handled | relay failed mid-run | all graded misses `wrong_outcome` |
| **01a2afa0 (Run 9)** | as above, plus LinkedIn post, unwritten-rules question, no policy write | **deferred** | | 1 of 7 |

Conclusion (**high confidence**): no variable we have changed (writes present or absent, which writes, ordering inside a delivery, `handled` vs `deferred`, `event_id` as key for two writes, policy applied or skipped) moves the case grade. Whatever decides `wrong_outcome` is something we have not yet varied, or it is a property of how the engine attributes calls to cases.

## 3. How calls and cases line up in the event log

In every case the `service.called` events carry sequence numbers **below** that case's `endpoint.called` event (p1-mail: calls 10–33, `endpoint.called` 34; p2: 40–42, then 43; p3: 48–50, then 51; owner change: 57–63, then 64; tick: 71–73, then 74). The engine writes the endpoint pair after the handler returns. The grader's "miss" rows also point at the `endpoint.called` seq (34, 37, 43, 51, 64, 74).

What follows, and what does not:
- Confirmed: for every case all of its calls precede its own `endpoint.called` record, and no call of ours follows an `endpoint.called` before the next case's calls begin (except one background read at seq 77, the owner-change re-capture).
- **Unknown:** whether the grader attributes calls to a case by sequence window, by timestamp (the world calls carry the delivery's virtual time: p1 86400000 ms, p2 201600000, p3 259200000, owner change 345600000, tick 432000000), or by an argument. If it used "calls after `endpoint.called`", every case would have none, including a perfect operator; if "calls inside the endpoint window", the same. That would also make the `reply-first` order (reply, then write) the only order that places writes after the case record. This is an untested possibility, not a finding.

## 4. Per-case checklist requested in Phase 4

For each failed case: did the relevant operation happen, in the right phase, with the right entity, was it accepted, and can the grader associate it?

| Case | Operation happened | Phase | Entity | World accepted | Association provable? |
|---|---|---|---|---|---|
| p1-mail | partly: booked, **hand-off with an error reason**, no order | outreach | p1 / p1_cto | yes | no; also the operator's own timeout defect |
| p1-mail-dup | no new call (cached reply) | outreach | – | – | no |
| p2-optout | yes: inbound contact, opt-out, stage | outreach | p2_ops / p2 | yes | no |
| p3-airgap | yes: decline mail, hand-off, Slack | outreach | p3_sec / p3 | yes | no |
| p-owner-change | **no policy write** (skipped), Slack only | owner_change | – | – | no: nothing to associate |
| p-tick | digest Slack | close | – | yes | no |

## 5. Uncertainty statement

The evidence does **not** reveal the grader's matching field, the expected business state for any case, or whether `status`/`summary` are graded. The captured tool schemas (`world_discovery_run4.json`, and the live capture stored in `op_operations`) contain no field described as a case or delivery reference. What the data can say is limited to: (1) the simplest argument-equals-delivery rules on `lead_id`/`person_id` are already satisfied and do not help; (2) nothing we vary changes the grade; (3) the structural variables never tried are the reply order (reply first, work after, `accepted`), the statuses `accepted` and `ignored`, a delivery value inside a *text* or *reason* argument, and the content of `world_channel_inbox` (never read).

The questions that would settle this are already written in [QUESTIONS_FOR_SIM_HOURS.md](QUESTIONS_FOR_SIM_HOURS.md); questions 1–4 are the relevant ones.
