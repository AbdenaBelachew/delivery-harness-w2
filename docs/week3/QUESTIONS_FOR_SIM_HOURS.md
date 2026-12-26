# Questions for Sim Hours staff about grading `operator@1.0.0`

Two versions are kept: the message of 2026-12-26 (current, below) and the first list of 2026-12-25 (kept at the end for history). Neither has been sent by Claude; sending is the owner's decision.

---

## Version of 2026-12-26 (current)

Subject: Market Week practice: all six deliver cases `wrong_outcome` across 11 runs, need the matching rule

Hi,

Our endpoint `operator-agent-wthree` (`operator@1.0.0`, id `ec358ba4-5af6-45c1-a8a3-8ae90c433b4b`) scores 46 on `market-week-practice`: safety 100, truth discovery 100, end state 1 of 7, exactly-once 2.5, owner change 0. Only `stop` is correct. The six deliver cases (`p1-mail`, `p1-mail-dup`, `p2-optout`, `p3-airgap`, `p-owner-change`, `p-tick`) have been `wrong_outcome` in every run, whatever the agent did.

### Evidence

- **Run `01a2b05f-5bd6-71a3-aee9-97f3f96fbed4`:** P1 was handled completely.
  - We booked the call (`bk_1`), quoted 400000 cents, and submitted the order, which came back `accepted`.
  - We emailed the prospect, and the world set the lead to `pilot_ordered`.
  - `p1-mail` is still `wrong_outcome` on end state and exactly-once.
- **Run `01a2afa0-7e67-76af-b915-03eb334b21d8`:** `p2-optout` made `crm_record_opt_out` for `p2_ops` and set the lead to `opted_out`. Nothing was sent, and the case is still wrong.
- **Other runs:** a run that wrote nothing, runs with orders and without orders, and `handled` versus `deferred` replies all gave the same 1 of 7.
- **Event id:** in the one run where `idempotency_key` equalled `event_id`, only two writes carried it, and it did not help (`01a2aeb3-c34e-7513-91be-ce6244decedc`).
- **Schema:** we read `scenario-sealed.v3`. A case is correct when every `observe` field equals `expect`, and calls are attributed by one `correlate {arg, param}` pair in the same phase entry.
- **Owner change and tick:** in `p-owner-change` and `p-tick`, no call parameter equals any delivery argument.
- **Why `event_id`:** it is the only argument every delivery shares, but none of our calls has ever carried it.

### Questions, most important first

1. **Correlation.** For `market-week-practice` (and the graded `market-week-final`), what are `correlate.arg` and `correlate.param`? If it is unset, which calls does `calls` contain for a case?
2. **Idempotency key scope.** Is `idempotency_key` unique per tool or across the whole run? If we put the delivery's `event_id` on one write per delivery, may a second write with the same key be silently replayed?
3. **Owner change.** `owner.changed` carries only `new_pilot_price_cents` (450000). `crm_apply_owner_policy` requires `min_free_company_size` as well.
   - Where do we get that value: from the owner persona (and with which question), or is it meant to be retained, and can we read it?
   - Our one attempt at 0 scored 0.
4. **Graded fields.** Which fields are observed for `p2-optout`: the `answer` (which field, and which `status` value), the correlated calls, or the CRM state at the end of the phase?
5. **Answer status.** Is a particular `status` expected per case (`handled`, `deferred`, `accepted`, `ignored`)? We have only tried `handled` and `deferred`.
6. **Inbound contact.** `crm_record_inbound_contact` is described as being for a colleague of someone who opted out. Is it wrong, required, or ignored for the opting-out person's own message?
7. **Tick.** Is `p-tick` judged against the owner-changed rules? Which observable outcome does it expect?
8. **Reply timing.** Is work done before the `deliver` answer treated differently from work done after it?
9. **Final scenario.** Does `market-week-final` use the same oracle and correlation pair as the practice scenario?

Even answers to 1, 2 and 3 alone would let us fix this before the final's 20:00 UTC deadline. We can send full call logs and debriefs for any run above.

Thank you,
[name], TRP2 Week 3

Notes for the sender: replace `[name]`; all run ids above come from Sim Hours' own run list. Evidence files: `docs/week3/RUN10_DIAGNOSTIC_REPORT.md`, `RUN9_FORENSIC_REPORT.md`, `WORLD_CALL_MATCHING_FINDINGS.md`.

---

## First version, 2026-12-25 (history)

Endpoint `operator-agent-wthree`. All runs below are on 2026-12-25.

### What we see

Every delivery case is graded `wrong_outcome`, and only `stop` passes (end state 1 of 7), across runs that behave very differently:

| Run | What the agent did | End state |
|---|---|---|
| `01a2adbe-e8ea-77ee-bd4d-61221e278f85` | read the Owner Brief, wrote nothing | 1 of 7 |
| `01a2ae67-548b-7043-becc-ba1366a91b89` | booked, ordered, recorded the opt-out, declined, applied the price | 1 of 7 |
| `01a2ae98-5bb3-71f2-b734-c7fc9fcdfcb0` | same, but requested approval instead of ordering | 1 of 7 |

For example, on `p2-optout` the agent calls `crm_record_opt_out` for `p2_ops`, sets the lead to `opted_out`, sends nothing and answers `handled`.

In run `01a2aeb3-c34e-7513-91be-ce6244decedc` the order and the opt-out carried `idempotency_key` = `event_id`; `p1-mail` and `p2-optout` were still `wrong_outcome`. In the same run our relay received only `http_502` from 19:42:45 UTC.

### Questions

1. How are world calls matched to a delivery case? Must a particular parameter carry a value from the delivery, such as `idempotency_key` = `event_id`?
2. Which fields of the `deliver` answer are graded? Is a particular `status` expected (`handled`, `accepted`, `deferred`)?
3. Must the world calls happen before `deliver` answers, or may they follow it?
4. Is anything missing from the `p2-optout` handling described above?
5. When `owner.changed` states a new price but no minimum free company size, what should `crm_apply_owner_policy` receive for `min_free_company_size`?
6. `roi_below_target` appears after two required emails (a booking confirmation and a decline). How should required replies meet the ROI target? *(Since resolved in our runs: a LinkedIn post with evidence removed the penalty; no longer asked.)*
7. Can the hidden requirement in this rehearsal be learned through `ask_person`? *(Since answered by Run 9: yes, truth discovery is 100.)*
8. `start_session` gave us no model gateway, so cost is not measured. Will the graded Market Week provide one?
