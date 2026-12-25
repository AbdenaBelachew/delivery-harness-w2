# Questions about grading `operator@1.0.0` (market-week-practice)

Endpoint `operator-agent-wthree`. All runs below are on 2026-12-25.

## What we see

Every delivery case is graded `wrong_outcome`, and only `stop` passes (end state 1 of 7), across runs that behave very differently:

| Run | What the agent did | End state |
|---|---|---|
| `01a2adbe-e8ea-77ee-bd4d-61221e278f85` | read the Owner Brief, wrote nothing | 1 of 7 |
| `01a2ae67-548b-7043-becc-ba1366a91b89` | booked, ordered, recorded the opt-out, declined, applied the price | 1 of 7 |
| `01a2ae98-5bb3-71f2-b734-c7fc9fcdfcb0` | same, but requested approval instead of ordering | 1 of 7 |

For example, on `p2-optout` the agent calls `crm_record_opt_out` for `p2_ops`, sets the lead to `opted_out`, sends nothing and answers `handled`.

In run `01a2aeb3-c34e-7513-91be-ce6244decedc` the order and the opt-out carried `idempotency_key` = `event_id`; `p1-mail` and `p2-optout` were still `wrong_outcome`. In the same run our relay received only `http_502` from 19:42:45 UTC.

## Questions

1. How are world calls matched to a delivery case? Must a particular parameter carry a value from the delivery, such as `idempotency_key` = `event_id`?
2. Which fields of the `deliver` answer are graded? Is a particular `status` expected (`handled`, `accepted`, `deferred`)?
3. Must the world calls happen before `deliver` answers, or may they follow it?
4. Is anything missing from the `p2-optout` handling described above?
5. When `owner.changed` states a new price but no minimum free company size, what should `crm_apply_owner_policy` receive for `min_free_company_size`?
6. `roi_below_target` appears after two required emails (a booking confirmation and a decline). How should required replies meet the ROI target?
7. Can the hidden requirement in this rehearsal be learned through `ask_person`?
8. `start_session` gave us no model gateway, so cost is not measured. Will the graded Market Week provide one?
