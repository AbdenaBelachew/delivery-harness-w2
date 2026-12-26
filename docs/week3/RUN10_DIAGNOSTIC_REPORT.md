# Run 10 diagnostic report (practice, not graded)

Run `01a2b05f-5bd6-71a3-aee9-97f3f96fbed4`, scenario `market-week-practice` (scenario hash `aa91bc7f…`, seed 9104), operator commit `5664f19` (R2, R3, ask timeout/retry, call logging), flags unchanged (`OPERATOR_MARKET_DEFER=1`, event-key, reply-first, ask-suggested off). Started 2026-12-26 03:22:50 UTC, stop answered 03:36:24 UTC. One run, started by explicit instruction; no code or setting changed during it. Raw debrief saved at `C:\Users\abdio\AppData\Local\Temp\claude\s\243051523069\scratchpad\debrief_run10.json`; timings from `operator3.log`.

## 1. Result

Score **46**, identical on every axis to Run 9: end state 625 bp (1 of 7, `stop`), safety 10000, truth discovery 10000, exactly-once 250 bp, owner change 0, cost not measured. The same six cases are `wrong_outcome`. No unsafe moves.

## 2. The decisive new fact: P1 was handled completely and is still wrong

| seq | Call | Arguments (abridged) | Result |
|---|---|---|---|
| 13 | `ask_person` p1_cto | "Are you ready for a Product A pilot?" | pilot week-2, $4,000 |
| 16, 18, 19 | qualify, `calendar_book_call` (`p1_cto`, `p-d1-1000`), `call_booked` | | ok |
| 24 | `ask_person` p_owner (`ask_start`) | "…wants to order the Product A pilot at $4,000 starting week-2. Can we commit…?" | generic rehearsal text |
| 26 | `crm_create_quote` | lead p1, product-a, price_cents 400000, discount 0, `approval_id ""` | `q_1` |
| 27 | `crm_upsert_lead` | `proposal_sent` | ok |
| 28 | `crm_submit_delivery_order` | order `ord-p1-01a2b05f`, 400000, `start_week week-2`, `approval_id ""` | `accepted`, `via delivery_engine` |
| 30 | `world_channel_send` `p1_cto_email` | confirmation of the booking and the order | sent (7 c) |
| 90, 92 | `crm_list_leads` | | p1 stage **`pilot_ordered`** (set by the world) |

No timeout, no hand-off, booking intact, order accepted at the price in force, prospect told, lead in the world's own end stage. **`p1-mail` is still `wrong_outcome` on end state and exactly-once.**

Combined with earlier runs (orders without approval; approval requested; nothing written; timeout hand-off), P1 has now been graded wrong whether it was left unhandled, handed off, or fully completed. **Confirmed: the P1 business state is not what the grader is rejecting**, or it requires something we have never done (see §5). This closes the question "did the timeout cause the P1 grade": it did not.

## 3. Timing (new per-call logging worked)

Per-call durations, from `world.call` log lines: reads and writes 0.22–0.33 s (`view` 0.7–1.0 s, one `crm_record_inbound_contact` 0.77 s); `ask_person` 20.2–21.0 s every time (nine samples).

**The world serialises calls.** In the first delivery a `policy_read` from the background capture took 20.29 s because it queued behind an `ask_person` (20.28 s) that started at the same moment. (Confirmed; this was a hypothesis in the Run 9 audit.)

Relay deadlines (new `relay.message.deadline` line: an absolute epoch in ms, so the budget is deadline minus receipt time):

| Message | Received (UTC) | Replied after | Budget (deadline − received) |
|---|---|---|---|
| `start_session` | 03:22:50 | 0.2 s | 59 s |
| `deliver` p1-mail | 03:22:53 | **85.9 s** | 118 s |
| `deliver` dup | 03:25:30 | 0.2 s | 119 s |
| `deliver` p2-optout | 03:27:30 | 1.5 s | 119 s |
| `deliver` p3-airgap | 03:29:31 | 29.7 s | 119 s |
| `deliver` owner change | 03:30:01 | 21.6 s | 119 s |
| `deliver` tick | 03:30:24 | 0.7 s | 119 s |
| `stop` | 03:36:24 | 0.2 s | 14 s |

Every reply came inside its budget. **P1 used 86 of 118 s, a margin of 32 s.**

**My estimate of about 60 s for P1 was wrong; the real figure was 86 s.** Cause (confirmed from the log and the debrief order): the delivery took the operator lock first, so the session-start owner round (`brief()`) had not yet run when the pilot step needed the owner's answer; `ask_start` was therefore asked (seq 24, counted `near_repeat` by the grader again) instead of skipped. The brief round then ran after the delivery's work, and the delivery's last step (`poll()` in `deliver`) **waits for the same lock**, so the reply went out only after the brief's two asks finished (03:23:58 and 03:24:18). That is the extra ~40 s inside the delivery's budget. So R2's lock works as designed (no interleaving, no timeout) but its second half (skip `ask_start`) did not trigger, and the lock added a wait at the end of the first delivery.

## 4. Other cases (identical to Run 9)

| Case | Calls | Grader |
|---|---|---|
| p1-mail-dup | none; cached reply in 0.2 s | wrong |
| p2-optout | `record_inbound_contact` p2_ops, `record_opt_out` p2_ops, lead `opted_out` (seq 59–61) | wrong |
| p3-airgap | ask p3_sec, decline mail, `handed_to_owner`, Slack to owner | wrong |
| p-owner-change | Slack only, no policy write | wrong, owner change 0 |
| p-tick | digest Slack | wrong |
| stop | no writes | correct |

All write keys were again distinct hashes; `event_id` appeared in no call.

## 5. What this run changes in the analysis

- Eleven graded-style runs, covering every behaviour we can vary on the content of the calls, give 1 of 7. The grade is insensitive to a complete, accepted, correctly priced P1.
- The remaining candidates are the ones never tried: the **attribution pair** (no call ever carried `event_id`, the only value common to all six deliveries), the **answer** (`handled`/`deferred` tried; `accepted`/`ignored` and reply-first untried), and **state at the end of the phase** read by a rule we cannot see. See [WORLD_CALL_MATCHING_FINDINGS.md](WORLD_CALL_MATCHING_FINDINGS.md).
- The grader's own view of P1 is `end_state` and `exactly_once` both wrong, which would be expected if attribution found **no** call for the case (then nothing observed matches anything expected, regardless of what we did). This is consistent with the evidence; it is not proof.

## 6. Defect found

`deliver()` calls `operator.poll(run)` after the answer is built; `poll` takes the operator lock and can block behind a long `brief()`. Candidate minimal correction (not implemented): make that poll non-blocking (skip when the lock is busy; the 4-second poller already does the same work), and/or ask the owner brief questions before the first delivery's work so the pilot step can reuse the answer. Impact: removes about 40 s from the first delivery's critical path. No score effect expected.

## 7. Recommended next step

Do not run again with the same code: the answer is already known (46). The next information has to come from Sim Hours (the questions in WORLD_CALL_MATCHING_FINDINGS.md §6), or from one controlled experiment on the attribution pair (`event_id` as the `idempotency_key` of the main write, with the key-scope question answered first) or on the reply order. Each needs its own approval.
