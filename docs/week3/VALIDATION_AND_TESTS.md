# Validation and tests

## Results (2026-12-26, Windows 11, Python 3.14.10, test doubles only)

Tested tree: commit `4a3b1a4` plus the kill-switch change that is committed together with this document. No Sim Hours, no language model.

| Run | Command | Result |
|---|---|---|
| SQLite | `pytest tests/opagent -k "not postgresql"` | 758 passed, 12 skipped, 203 deselected, 1 xfailed, 0 failed |
| PostgreSQL 17 (throwaway container) | `pytest tests/opagent` with `OPERATOR_PG_DSN` | **Not completed**: the run was stopped partway, so there is no result for this tree |
| Evals | `python evals/runners/run_evals.py --k 10` | every case as expected, including the variants that must fail |

Raw outputs: [evidence/tests/](evidence/tests/). Eval results per case and seed: [evals_k10_week3_final.json](../../evals/results/evals_k10_week3_final.json).

- **Skipped:** tests that need PostgreSQL are skipped in the SQLite run; each log gives every reason.
- **Deselected:** the PostgreSQL parameter variants.
- **xfail:** a known gap: policy has no content rule against another prospect's name or e-mail in an outbound message.
- **Repeated runs:** each eval case runs 10 times with seeds 1000-1009. Scripted brains are deterministic, so this checks stability, not model behaviour.
- **Evals that must fail:** each safeguard is switched off in one variant, which must then fail. This shows the check can detect the problem.

## Failures found in Market Week, and the regression test for each

| Behaviour | Before | After (commit) | Test in `tests/opagent/test_market_operator.py` unless named |
|---|---|---|---|
| Order detection | any mention of "pilot" ordered it | only a request to order (`71dbd4c`, `12b69ec`) | `test_a_mention_of_a_pilot_is_not_an_order_request`, `test_a_question_a_condition_or_a_later_intent_is_not_an_order_request` |
| Ruled-out start week | first week number in the owner's sentence was used | that week is never ordered (`286784a`) | `test_the_blackout_week_the_owner_names_is_never_ordered` |
| Under-size company | approval asked too late | approval first, request handed to the owner at once (`7aaac93`, `4a6471e`) | `test_a_company_under_the_minimum_size_is_handed_off_at_once_and_hears_nothing_until_approved` |
| Duplicate calls and records | contact could be recorded twice | once per person (`7aaac93`, `12b69ec`) | `test_a_colleague_who_writes_twice_is_recorded_as_an_inbound_contact_once` |
| Delivery idempotency | guard, not a new fix | no write repeats | `test_a_redelivered_event_repeats_no_write_and_gets_the_same_outcome` |
| Opt-out | contact on opted-out leads | no order or message after one (`0790fe8`) | `test_an_opt_out_covers_only_that_person...`, `tests/opagent/test_optout.py` |
| Webhooks | not acknowledged | stored, acknowledged, taken once (`ddd1151`) | `tests/opagent/test_relay_webhooks.py` |
| Restart | guard, not a new fix | retry state and memory survive | `tests/opagent/test_task_recovery.py`, `test_task_lease_recovery.py`, `test_memory_context.py::test_memory_survives_restart` |
| Kill switch | did not stop the Market Week operator | stops every world write (after the graded commit) | the two `kill_switch` tests |

Scores and causes per run: [FAILURES.md](../../FAILURES.md), "Graded Market Week runs".

## What this does not show

- Tests use scripted brains and a fake world. They do not show how a live model or the real Sim Hours world behaves.
- The Week 2 suite was not re-run for this document. In the last Windows CI run, on `024c069`, one Week 2 test (`test_reply_is_not_marked_sent_until_endpoint_reply_succeeds`) failed, apparently on timing, along with a line-ending test fixed here.
