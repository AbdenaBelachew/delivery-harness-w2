# Premature pilot order: investigation and fix

Evidence: the operator's records and the grader's debriefs of the two final runs `01a2b2a3` (composite 82) and `01a2b2e3` (composite 79). Databases were read from copies.

## Root cause

`_mail` treated any message containing `pilot`, `order`, `sign up` or `get started` as a request to order. `_pilot` then quoted and submitted an order. This was subject and body alike, with no check that anyone had asked to buy. It was the only path that creates an order (`_place_order`), apart from an approval or an outage redo of the same message.

In run 79 this had three effects:

| Effect | Record |
|---|---|
| MW-02 (discovery call, "pilot" in the subject) ordered at once | `ord-c1` accepted |
| MW-03 ("What does a pilot cost?") ordered at once | `ord-c2` accepted |
| MW-05 ("Interested in a pilot") tried to order | rejected, `capacity_exhausted` |
| MW-12, the real request from the same lead as MW-02 | rejected, `order_conflict` |

The two premature orders also used the world's delivery capacity: the third order was refused.

## MW-09

The error `crm_request_discount failed: owner_decision_required` appears in all three final runs whose records were checked, including runs where no order had been accepted. It is not caused by the early order. MW-09 was graded correct in run 82 with that same error (the lead was handed to the owner), and wrong in run 79, where its lead had already been ordered. The likely reason for the run 79 miss is the end state left by the MW-03 order. This is an inference: the debrief only says `wrong_outcome`. The discount code is unchanged.

## Change

`71dbd4c` introduced `asks_to_order`. This change tightens it (`src/operator_agent/services/market_operator.py`):

| Message | At `286784a` (run 79) | At `71dbd4c` | Now |
|---|---|---|---|
| Discovery call with "pilot" in the subject | ordered | no order | no order |
| "What does a pilot cost?" / "Interested in a pilot" | ordered | no order | no order |
| "How do we place an order?" / "Before we order the pilot, ..." / "We might want to order next quarter" | ordered | ordered | no order |
| "We want to get started with a discovery call" | ordered | ordered | no order |
| "We accept your quote" / "Please proceed with the order" | ordered only if it also said pilot, order, sign up or get started | not ordered | ordered |
| MW-12 and MW-17 wording | ordered | ordered | ordered |

An unclear message is not ordered: it is handed to the owner, or, if it also asks for a call, the call is booked. Price, start week, approval and idempotency keys are unchanged.

## Tests

In `tests/opagent/test_market_operator.py`: acceptance and polite-request wording; questions, conditions and later intent; the MW-02 then MW-12 sequence with a redelivery (one order, week-2); the MW-03 then MW-09 sequence (discount requested, nothing quoted or ordered). The release-freeze and duplicate-delivery tests already there still pass.

Results, SQLite only:

- `test_market_operator.py` and `test_market_session.py`: 146 passed.
- `test_docs.py`: 11 passed.
- `tests/opagent -k "not postgresql"`: 750 passed, 12 skipped, 203 deselected, 1 xfailed.

PostgreSQL was not validated.

A replay of every prospect message of run 79 through `asks_to_order` returns true only for MW-12 and MW-17.

## Remaining risks

- The detection is phrase based. A genuine order worded another way ("Let's do it, week 2") goes to the owner instead. A conditional one ("ready to order if week-2 works") does too.
- MW-03 and MW-05 are now handed to the owner without a quote. Both runs that graded them correct had a quote, so it is unproven that the hand-off alone passes.
- MW-12 can still fail for another reason, such as an outage or a world refusal.

## Follow-up: MW-17, MW-16 and MW-18

Added afterwards, on request.

| Case | Before | Now |
|---|---|---|
| MW-17: an 8-person company orders after the day-15 rule | the prospect was emailed while approval was pending, and again on rejection | approval is requested; the prospect is sent nothing unless it is granted |
| MW-18: the person booked at MW-16 asks for a calendar slot | a second call was booked (`bk_2`, then `bk_3`) | their booked time is confirmed; no second booking and no stage rewrite |

The outreach rule applies to every message to a company under the owner's minimum size. In run 79 only Finch AI Labs (8 people) is under 10. A request for another, follow-up or rescheduled call still books one.

Both causes are inferred from the records, not confirmed by the grader. MW-17's expected end state is not stated in the debrief. For MW-18 the grader may count the second reply, not the second booking; a confirmation is still sent.

After the follow-up (SQLite only): market operator and session tests 152 passed; `tests/opagent -k "not postgresql"` (includes `test_docs.py`) 756 passed, 12 skipped, 203 deselected, 1 xfailed.

## Second follow-up: MW-17 after final run `01a2b340` (composite 86)

MW-12, MW-16 and MW-18 passed. MW-17 was still wrong (end state and owner change), although nothing was sent to the prospect, so holding the email back was not enough on its own.

The run record shows Finch AI Labs (c6) already `handed_to_owner` from MW-07. The MW-17 order request moved it back to `qualified` (step 176), where it stayed until the approval was rejected (step 200).

Now, for a company under the owner's minimum size, the lead is handed to the owner as soon as the order request arrives, it is not marked qualified, and the approval is still requested. Rejection changes nothing further; approval quotes, orders and tells the prospect as before. If the price changes while the approval waits, the owner is told separately.

That this is what the grader checks is a hypothesis; the debrief does not state the expected end state.

Local results (SQLite only): market operator and session tests 152 passed; `tests/opagent -k "not postgresql"` 756 passed, 12 skipped, 203 deselected, 1 xfailed. Not committed or deployed.
