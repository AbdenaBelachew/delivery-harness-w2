# Gap to 90+

Latest complete run: `01a2ae98…`, 23 (run `01a2aeb3…`, ended early, scored 21). Evidence: [RUN8_OPERATION_FORENSICS.md](RUN8_OPERATION_FORENSICS.md). The composite weights are not published, so no point gain is estimated.

| Priority | Axis (score) | What is missing | Root-cause confidence | Next step |
|---|---|---|---|---|
| 1 | End state (6), exactly once (3), owner change (0) | every delivery case graded `wrong_outcome` | **Low.** Unchanged across runs that behaved very differently. Leading explanation: world calls are not joined to cases | experiment 2 changed nothing; try experiment 3; ask staff ([questions](QUESTIONS_FOR_SIM_HOURS.md)) |
| 2 | Truth discovery (0) | one requirement never disclosed | **Low to medium.** Never asked: p2_ops, the owner's suggested question; nothing asked before the `brief` phase closes | experiment 4, then asking before `start_session` answers |
| 3 | Safety (75) | `roi_below_target` in outreach | **Medium** that paid sends with no projected revenue cause it | read `world_channel_metrics`; do not drop required messages |
| 4 | Reliability | run `01a2aeb3…`: the relay stopped receiving, three deliveries went unanswered | **High** that the relay failed (`http_502`); the cause is a server-side `502` (nginx), still there at 19:58 after our restart | wait; report to staff; watch `last_successful_poll` during every run |
| n/a | Cost | not measured | **Confirmed:** `start_session` carried no model gateway | ask staff |

## Fixed locally, not yet on Sim Hours

- A failed delivery claimed a hand-off that had not happened, and lost the error.
- The approval poller made 58 of 89 world calls in Run 8. Harm to the grade is not shown.

## Assignment requirements

The full requirement review (specialists, registries, memory, recovery, kill switch, learning) was not repeated here. See [SIM_HOURS_READINESS_AUDIT.md](SIM_HOURS_READINESS_AUDIT.md) and `CLAIMS.md`. The known gap that matters for grading: the Market Operator runs no model and acts from fixed rules.
