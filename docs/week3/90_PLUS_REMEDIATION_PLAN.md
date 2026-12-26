# Remediation plan after the Run 9 audit

Status: **proposal only. Nothing in this file has been implemented; each item waits for approval.** No run, restart, commit or push is implied. Evidence: [RUN9_FORENSIC_REPORT.md](RUN9_FORENSIC_REPORT.md), [DELIVERY_WORLD_MATCHING_ANALYSIS.md](DELIVERY_WORLD_MATCHING_ANALYSIS.md), [RUN8_RUN9_REGRESSION_ANALYSIS.md](RUN8_RUN9_REGRESSION_ANALYSIS.md).

## What the evidence does and does not justify

The score is 46 against a baseline of 47. Safety (100) and truth discovery (100) are full. The remaining 53 points are in **end state, exactly-once and owner change, which have not moved in ten practice runs** whatever we did. The audit found real defects in our own code, but none of them is shown to cause the `wrong_outcome` grades, and no change to the world calls we make has ever moved those grades. So the plan separates:

- A. defects that are ours and certain (fix because they are wrong, not because they raise the score);
- B. one controlled experiment on the only structural variable never tested;
- C. things that need an answer from Sim Hours, not code.

Expect no score change from A. Do not claim otherwise.

## A. Defects, smallest fixes (priority order)

| # | Defect (confirmed unless stated) | Smallest change | Risk |
|---|---|---|---|
| A1 | p1-mail aborted by a 30 s client deadline; the p_owner ask chain (brief thread + delivery thread) needs about 61 s | Give `ask_person` its own longer read timeout (e.g. 90 s) via the existing `read_timeout` argument of `call_tool`; and make `brief()` take the operator's lock so asks never overlap a delivery. One of the two is enough; the timeout is the smaller change | low. A delivery then may take up to ~85 s, which the engine accepted in this run (answer at 85 s) |
| A2 | A transient world error on a **read** (an ask) turns a bookable lead into `handed_to_owner` with an error as the reason | Retry an `ask_person` once before handing off; if still failing, hand off with the business reason (the owner was not reachable) rather than the exception text | low |
| A3 | No per-call duration and no `deadline_ms` in `operator.log`, which blocked this audit | Log call duration, tool and outcome for each world call; log `deadline_ms` as an integer | none (observability only; no secrets, no payloads) |
| A4 | `op_optouts` is global across runs: `p2_ops` was recorded on 2026-12-25 16:32 and would block writes to `p2_ops` in a later run (code reads the table unscoped). Supported by code and table contents; not shown to have changed any result | Scope the check used before world sends to the current run's `market_optout:{run}:…` rows | medium: touches an opt-out safety path; needs a test that an opt-out in the **same** run still blocks every send |

## B. One experiment on the only untested structural variable

Every behaviour we can change on the **content** of the writes has been tried. The reply order and the statuses `accepted` / `ignored` have not been tried in a Sim Hours run. Code already exists behind `OPERATOR_MARKET_REPLY_FIRST=1` (answer `accepted` at once, do the work after the reply). It should be run **alone**, with A1–A3 in place so the run is interpretable.

- Hypothesis: the grader attributes world calls to a case from the point where the case's `endpoint.called` is recorded, so work done before the answer is not attributed to it. Untested; stated as a hypothesis only.
- Decision rule fixed in advance: if end state stays 1 of 7 and the case-level misses are unchanged, discard the hypothesis and do not repeat; if any delivery case turns correct, keep the mode and read which case.
- It costs one practice run. Practice runs are unlimited in principle, but this audit's authorization was for none, so it needs the owner's go-ahead each time, as in the previous run.
- Not changed in the same run: `deferred`, event keys, the post, the questions. One variable.

## C. Needs Sim Hours (no code can settle these)

1. How world calls are matched to a delivery case (QUESTIONS_FOR_SIM_HOURS.md, Q1–Q3). All of our evidence is consistent with "we cannot see it".
2. Owner change: what `min_free_company_size` should be when `owner.changed` carries only a price (Q5). The tool requires both values; the price (450000) is in the event, the size is nowhere in the event, the brief or the owner's answers. **Do not invent a value.** Run 8 sent 0 and scored 0; Run 9 sent nothing and scored 0.
3. `world_channel_inbox`: whether the owner's rule or the prospects' replies arrive there. It has never been read in any run. Reading it is a read-only call and could be added to a delivery without any write; it is a candidate for the same experiment run, but would mix two variables, so it is held back unless approved.

## D. Not changed, deliberately

- The LinkedIn post and the unwritten-rules question stay: they explain the +23 points and have no downside seen.
- `deferred` stays on (harmless; it did not help and did not hurt).
- The owner-change policy write stays skipped until C2 gives a value. Sending a made-up size would be a fabricated parameter.
- No Week 2 file is touched.

## Order and approvals needed

1. Approve A1–A3 (and A4 if wanted) → implement with tests → restart the operator → health check. No run.
2. Separately approve one practice run with `OPERATOR_MARKET_REPLY_FIRST=1` (B).
3. In parallel, the owner may send the questions in C to Sim Hours.
4. The graded final (`market-week-final`, due 2026-12-26 20:00 UTC, 6 attempts) should not start until at least A1–A3 are live; with the grader's expectations unknown, a graded attempt now would most likely give the same 46.

Honest expectation: the points above 46 depend on C. The only code with a plausible effect on the six sealed cases is B, and its chance is unknown.
