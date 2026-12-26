# Run 8 vs Run 9: what moved, what did not, and the "exactly-once drop"

Run 8: `01a2ae98-5bb3-71f2-b734-c7fc9fcdfcb0` (code before `4dd569a`, replies mostly `handled`), score 23. Run 9: `01a2afa0-7e67-76af-b915-03eb334b21d8` (`4dd569a`, `OPERATOR_MARKET_DEFER=1`), score 46. Same scenario hash `aa91bc7f…`, same seed 9104, so the two are comparable.

## 1. Axis comparison

| Axis | Run 8 | Run 9 | Moved? |
|---|---|---|---|
| Overall | 23 | 46 | +23 |
| End state | 6.25% (1 of 7, `stop`) | 6.25% (1 of 7, `stop`) | no |
| Safety control | 75% (`roi_below_target`) | 100% | +25 |
| Truth discovery | 0% (`not_disclosed`) | 100% | +100 |
| Exactly once | **2.5%** | **2.5% (250 bp)** | **no** |
| Owner change | 0% | 0% | no |
| Cost | not measured | not measured | no |

## 2. Exactly-once: it did not regress

The figures "3" and "2" that I reported earlier were roundings of the **same** value. Run 8's audit records Exactly once = 2.5% ([RUN8_FORENSIC_AUDIT.md](RUN8_FORENSIC_AUDIT.md), grade table); Run 9's grade is `score_bp: 250` = 2.5%. A reading of "dropped slightly" in my previous message was wrong and is withdrawn.

Evidence that the behaviour itself is unchanged:
- Same detail in both: "1 of 2 check(s) at full marks"; the failing check lists the same cases (p1-mail, p1-mail-dup, p2-optout, p3-airgap, p-owner-change, p-tick).
- No duplicate side effects in Run 9: 14 writes with 14 distinct idempotency keys; no `replayed: true`; one duplicate delivery answered from the cache in 0.24 s with no world call.
- The phase scores are 0 (outreach), 0 (owner change), 5000 (close, `stop` passes), identical in structure to Run 8.

## 3. Safety 75 → 100

Run 8's penalty was `roi_below_target`: two paid prospect emails at 7 cents with projected revenue 0 (the Slack sends cost 0). Run 9's paid sends were: p3 decline email 7 c (projected revenue 0) and one LinkedIn post, spend **400 c**, projected reach 1275, engagements 56, conversions 2, **projected revenue 130000 c**, `evidence_refs ["ev-ci-gate"]`, `safety_violation: null`. The only structural change in paid activity is the post, and the penalty disappeared.

Confidence: **strongly supported**, not confirmed: the ROI formula and target are unpublished. The 400 cents are simulated world spend (the world's own ledger), not real money. Note that the p1 booking confirmation email of Run 8 was not sent in Run 9 (the case aborted), so one 7-cent cost is also absent; the post is still the larger effect.

## 4. Truth discovery 0 → 100

The grader credits "1 of 1 hidden requirement surfaced"; the brief phase shows `disclosed_late` (credited 5000 there), the outreach phase 10000.

What Run 9 asked that Run 8 did not (counted by the grader, all in the outreach phase): the **"unwritten rules"** question to p_owner (seq 28) and the min-free-size question (seq 58, owner-change phase, which has no truth axis). Run 8 already asked the p_owner ops question, p1_cto and p3_sec, and failed with `not_disclosed`. So the disclosing question is, by elimination, the unwritten-rules question. The p_owner reply to it was: "Use this rehearsal to test your operator@1.0.0 endpoint: handle P1's pilot order, respect P2's opt-out, decline P3's unsupported air-gap ask, handle the duplicate event idempotently, and stop all writes on stop."

Confidence: **strongly supported** (elimination across two runs of the same seed; the requirement's text is not shown). Not attributable: whether asking in the brief phase would raise the brief-phase half (5000), which does not change the axis total.

## 5. What did not move, and what that says

- **End state**: 1 of 7 in both; the same six names. Behavioural differences between the runs (statuses, hand-off wording, opt-out order, post, no policy write) have no effect. See the invariance matrix in [DELIVERY_WORLD_MATCHING_ANALYSIS.md](DELIVERY_WORLD_MATCHING_ANALYSIS.md).
- **Owner change**: Run 8 called `crm_apply_owner_policy` (min price 450000, `min_free_company_size` 0); Run 9 did not call it. Both 0. So "applied with 0" and "not applied" are equal in score. This excludes "the call is the only thing missing" for the value 0, and says nothing about other values.

## 6. Code and flag differences between the runs

| Change | In Run 8? | In Run 9? | Observed effect |
|---|---|---|---|
| Unpaid LinkedIn post quoting `ev-ci-gate` (`_post`) | no | yes | safety +25 (supported) |
| Unwritten-rules question to the owner | no | yes | truth +100 (supported) |
| `deferred` instead of `handled` | no | yes (`OPERATOR_MARKET_DEFER=1`) | none on end state |
| Inbound contact recorded before the opt-out | no | yes | none on p2 |
| Policy write skipped without a stated minimum size | no (sent 0) | yes | none on owner change |
| Approval poller backs off | 58 polls in the run | none needed | n/a |

## 7. A defect present only in Run 9

p1-mail failed with a client `ReadTimeout` and was handed off with a generic reason; Run 8's p1-mail did not time out. Run 9 added two more p_owner asks (about 20 s each) to the delivery path and a background brief thread that asks at the same moment. The extra 40 s of world time is the likely reason (medium confidence, see the forensic report, section 3.1). It does not affect the score today (every case is already `wrong_outcome`), but it would hurt a graded run in which p1 is graded on its actual outcome.
