# P0 baseline on commit 55f52a9 (2026-12-24)

Local evidence only. None of this is Sim Hours validation.

| Check | Result |
|---|---|
| `tests/opagent` on SQLite and PostgreSQL 17 (throwaway Docker container, `OPERATOR_PG_DSN` set) | 709 passed, 0 skipped, 0 failed (320 s) |
| `tests/opagent` on SQLite only (earlier run, same code) | 501 passed, 208 skipped |
| Week 2 suite, run alone (`tests --ignore=tests/opagent`) | 673 passed, 7 skipped, 0 failed (504 s) |
| Week 2 suite, run at the same time as the PostgreSQL suite | 672 passed, 7 skipped, **1 failed**: `tests/test_relay_reliability.py::test_reply_is_not_marked_sent_until_endpoint_reply_succeeds`. The file passed 3 times in a row alone (27 passed each). Suspected load (timing) sensitivity; the cause was not investigated or proven. Week 2 code is unchanged. |
| pass^k, k=10, clean tree at `55f52a9` (`evals/results/evals_k10_55f52a9.json`) | all 46 case-variants as expected; system `dirty: False`, policy-1.1 |
| `tests/opagent/test_audit_fixes.py` at `3a047f4` (worktree; the import of `Worker` and `tree_fingerprint` stubbed so the file collects) | 17 of 18 fail, 1 passes (`test_a_permitted_claimed_body_is_still_replayed_exactly_once`, a regression guard that is meant to pass before and after) |

Not established: any difference between local behaviour and the Sim Hours grading environment, because nothing about the grading environment for the Operator is known from the repository.
The PostgreSQL container was started for this run and removed afterwards; it is not another project's database.
