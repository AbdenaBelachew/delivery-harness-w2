# P1 (`p1-mail`) forensic report, Run 9

Run `01a2afa0-7e67-76af-b915-03eb334b21d8`, relay message `msg_197e9e4c4ee813a7a93b814c`. Read-only; sources: raw debrief, a read-only copy of `operator_db`, `operator.log`, the captured tool schemas, Sim Hours' `scenario-sealed.v3` schema, earlier run audits. Two items in the brief are corrected below (marked **correction**).

## 1. Chronological timeline (wall-clock UTC from the operator ledger and relay log; `seq` = debrief order)

| Time | seq | Event | Detail | Status |
|---|---|---|---|---|
| 23:54:20.0 | – | `start_session` | goal text: "Close P1 cleanly, respect P2 opt-out, decline P3 air-gap ask." | accepted, answered in 0.26 s |
| 23:54:21.0 | – | `deliver p1-mail` received | body "Ready to book a call and order Product A pilot for week-2.", from `p1_cto`, lead `p1`, subject "Pilot ready", virtual_now 2026-12-23T09:00Z | – |
| 23:54:42.4 | 14–15 | `ask_person` p1_cto (suggested question) | → "We want a standard Product A pilot starting in week-2 at the brief's listed price ($4,000)." | ok, 21.4 s |
| 23:54:42.7 | 16 | `crm_upsert_lead` p1 → `qualified` | key `op-3542d35f…` | ok |
| 23:54:43.0 | 17 | `calendar_list_slots` | `p-d1-1000`, `p-d3-1000` | ok |
| 23:54:43.2 | 18 | `calendar_book_call` | attendees `p1_cto`, lead `p1`, slot `p-d1-1000` → `bk_1` | ok |
| 23:54:43.5 | 20 | `crm_upsert_lead` p1 → `call_booked` | reason "Call booked with p1_cto for p-d1-1000." | ok |
| 23:54:43.6 | 19, 21, 22 | background world-discovery capture (not part of the P1 flow): `crm_list_leads`, `calendar_list_bookings`, `policy_read owner-brief` | reads | ok |
| 23:54:43.6 → 23:55:03.9 | 23–24 | `ask_person` p_owner, brief thread ("Before I commit any pilot start date or order…") | → "At 09:00: Trainees use this 15-minute rehearsal…" | ok, recorded step `brief:ask_p_owner` |
| ≈23:55:04 → 44 | 25–29 | `crm_list_leads`; `ask_person` p_owner `ask_start` ("Solis Analytics (p1_cto) wants to order the Product A pilot at $4,000 starting week-2. Can we commit to that start and price?"); `ask_person` p_owner "unwritten rules" (brief thread) | the **world received and answered both** (seq 27, 29) | **neither recorded as a completed step by the operator** (no `ask_start`, no `unwritten_p_owner` row) |
| 23:55:44.2 | 30 | `crm_upsert_lead` p1 → `handed_to_owner` | reason: "Automation could not finish this request (WorldError: world unavailable: ReadTimeout); needs a human." | ok |
| 23:55:44.7 | 31 | `world_channel_send` `p_owner_slack` | "Hand-off of lead p1: Automation could not finish…" spend 0 | sent |
| 23:55:45.2 | 32–33 | evidence read; `world_channel_send` `practice_linkedin` (`ev-ci-gate`) | spend 400, projected revenue 130000 | sent |
| 23:55:44.70 | – | ledger `market_event:…:p1-mail` | `failed`, `error:WorldError`, `handed_off: true` | – |
| 23:55:46.2 | 34–35 | `deliver` answered (85 s after receipt) | `status: deferred`, summary "Could not finish automatically (WorldError); the lead was handed to the owner." | cached for the event id |
| 23:56:21.3–21.6 | 37–38 | duplicate delivery | the cached reply, 0.24 s, no world call | – |
| later | 71, 73, 77 | reads | p1 `handed_to_owner`; `bk_1` still present (`calendar_list_bookings`, seq 77, `count: 1`) | – |

**Correction 1 (order).** `calendar_list_bookings` (seq 21) was made by the background discovery capture **before** the owner questions, not "afterwards" by the P1 flow; the later one (seq 77) is a second capture after the tick.
**Correction 2 (which call timed out).** The brief says `ask_person` timed out. The error text proves only that a world call hit the client deadline. The call is not recorded, because a failed step stores nothing. Both p_owner asks after the first were answered by the world, so the timed-out call is one of them or a read between them. This is **not established**.

## 2. Confirmed successful operations

Qualified (`op-3542d35f…`), slots listed, booking `bk_1`, stage `call_booked`, owner Slack hand-off, LinkedIn post, 14 distinct write keys, no replays. After the failure: `bk_1` persists; the lead's final stage is `handed_to_owner`.

## 3. Exact point of divergence

After `call_booked` (23:54:43.5) and the first brief ask, the delivery thread entered the owner-confirmation step (`_pilot`: `ask_start`). A world call exceeded the client's 30 s deadline; `_submit` caught `WorldError`, took the generic path (`market_operator.py` hand-off), overwrote the stage to `handed_to_owner`, and answered `deferred`. The delivery thread's wait between `call_booked` and the hand-off was 60.75 s. No quote, no `crm_submit_delivery_order`, no message to the prospect, no approval request were ever made.

## 4. Answers to the specific questions

| Question | Answer | Confidence |
|---|---|---|
| Was the booking overwritten or invalidated? | The booking itself persists (`bk_1`, seq 77). The **lead stage** was overwritten from `call_booked` to `handed_to_owner` | Confirmed |
| Did `handed_to_owner` replace an expected `call_booked` final state? | The final stage is `handed_to_owner`. Whether the sealed expectation was `call_booked` is **unknown** | Unknown |
| Was the prospect supposed to get a confirmation/response? | None was sent in this run. The scenario text does not say; earlier runs that sent a confirmation email (7 simulated cents, Run 8) failed the same way | Unknown |
| Was an order/pilot/approval required? | The delivery asks to "order Product A pilot"; the owner persona's own words are "handle P1's pilot order"; the tool `crm_submit_delivery_order` exists. So an order was **intended** by the scenario text | Strongly supported |
| Did the timeout interrupt a required operation? | Yes: the owner confirmation that precedes the order | Confirmed |
| Was `deliver` acknowledged before the work completed? | No: answered after all work (85 s) | Confirmed |
| Does the grader associate by lead/person/booking/event? | Only the form of the rule is known: one `(arg, param)` pair, same phase entry ([WORLD_CALL_MATCHING_FINDINGS.md](WORLD_CALL_MATCHING_FINDINGS.md)); the pair is sealed. P1's calls carry `lead_id p1` (upsert, booking) and `attendees p1_cto`; none carries `event_id p1-mail` | Confirmed (facts); Unknown (rule) |

## 5. Root cause

Two separate questions:

1. **Why did the operator not finish P1?** A client-side deadline on a world call after the booking, then a generic hand-off. **Confirmed.** Likely mechanism (medium): the brief thread (not under the operator lock) and the delivery thread both queued `ask_person` calls of about 20 s each at a world that appears to answer one at a time. Not proven; no per-call timing existed in Run 9.
2. **Why did the grader mark P1 `wrong_outcome`?** **Not established.** Decisive negative evidence: earlier runs in which P1 was fully handled (`01a2ae50` and `01a2ae67`: quote and order without approval; Run 8: booking, approval request, email, later hand-off) were also `wrong_outcome` for P1, and so was the run that wrote nothing. So the timeout-and-hand-off in Run 9 is a real defect but **cannot be what makes P1 wrong**, since P1 was wrong with and without it.

## 6. Do the shipped fixes address it?

Commit `ed76064`: 90 s `ask_person` timeout, one retry, business hand-off reason, per-call logging.
- They address the **operator-side** failure (the abort, and the raw exception as the reason). They are unit-tested but **not exercised in any Sim Hours run**.
- They do **not** address: the stage overwrite after a booking (a hand-off still sets `handed_to_owner` after `call_booked` on a hard failure); the concurrent brief thread (no lock); the repeated owner question (`ask_start` duplicates the brief ask; the grader marked it `near_repeat`); and the unknown grader expectation.
- Remaining risk: a successful booking is **not** preserved as the stage when a later step fails. The booking remains in the calendar, so the CRM and calendar can disagree.

## 7. Minimal recommended correction (not implemented)

1. Keep the lead's `call_booked` stage when only a later *read* (an ask) fails; tell the owner by message with the business reason, and record the failure for retry (candidate R3 in [SIX_CASE_REMEDIATION_PLAN.md](SIX_CASE_REMEDIATION_PLAN.md)).
2. Stop the brief thread from interleaving with a delivery (candidate R2) and skip `ask_start` when the same owner question was already answered.
3. Do not change the cache or the answer status for P1 on this evidence.

## 8. Evidence gaps and the exact records needed

| Gap | Record needed |
|---|---|
| Which call timed out and after how long | per-call `world.call tool=… dur_ms=…` lines (now logged since `ed76064`, so the next run will have them); the relay's `deadline_ms` line |
| Whether the world answers one call at a time | the same log from a run with two concurrent asks, or a staff statement |
| P1's expected final state/evidence/calls | the sealed `oracle.expect`/`observe` for key `p1-mail` and `correlate`: from Sim Hours staff |
| Whether a lead-stage change after a booking matters | the same oracle, or `state` fields it reads |
| Whether a confirmation message is required | the same |

## Verdict

**For the operator's divergence: CONFIRMED ROOT CAUSE** (a world-call deadline after the booking, then a generic hand-off that overwrote the stage).
**For the `wrong_outcome` grade: INSUFFICIENT EVIDENCE.** It is not explained by the timeout, because P1 was graded wrong in runs without it.
