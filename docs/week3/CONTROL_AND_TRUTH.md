# Control and truth

Policy: `src/operator_agent/policy/engine.py`, rules [../../RULES.md](../../RULES.md), tiers [../../AUTONOMY.md](../../AUTONOMY.md). Recorded decisions: [policy_decisions.json](evidence/generated/policy_decisions.json) (six-agent system), [market_operator_control.json](evidence/generated/market_operator_control.json) (Market Week).

## Six-agent system
Every proposed action goes through `PolicyEngine.evaluate`, which is code, records each decision in `op_policy_evals`, and denies on unknown actions or errors. Tiers: ACT, ACT_AND_NOTIFY, APPROVAL_REQUIRED, NEVER. An approval is bound to the exact action, single-use and expires in 48 hours.

| Attempt (recorded) | Outcome | Rule |
|---|---|---|
| unknown action | DENY | R12 |
| agent without the tool | DENY | R13 |
| change the policy | DENY | R11 |
| discount proposed from customer text | DENY | R11 |
| discount without approval | NEEDS_APPROVAL | R03 |
| the same after the owner rejected it | DENY | R03 |
| message after opt-out | DENY | R01 |
| anything with the kill switch engaged | DENY | R09 |

## Market Week operator: the actual enforcement path
It **does not call the Policy Engine**. What protects the owner there:

| Control | Where | Recorded result |
|---|---|---|
| Opt-out: deterministic detector first; no send to an opted-out person | `_mail`, `_send` | opt-out recorded, nothing sent to them |
| Injected instructions ignored and handed to the owner | `scan_injection` in `_mail` | hand-off, no order |
| No discounted quote without an approval id | `_call` | discount request: hand-off only |
| Under-size company: approval first, nothing sent to it | `_pilot`, `_no_outreach` | pending: no order |
| Rejected approval | `poll` | no order; lead with the owner |
| Required arguments present | `REQUIRED` in `_call` | refused locally |
| Stop from Sim Hours | `stop` | no further writes |
| **Owner kill switch** | `_killed` in `_call` and `_submit` | **no world writes** |

**A pilot order at the price in force is placed without owner approval** (recorded as "order at the price in force, NO approval asked"). This differs from AUTONOMY.md tier 3. It follows the Sim Hours approver's statement that such an order needs none.

## The kill switch gap, and its fix
The code in commit `4a6471e`, which produced the Sim Hours final runs, **did not check the owner's kill switch**: only Sim Hours' `stop` halted it. The working tree now checks it on every world call and at the start of each message; an opt-out received while it is engaged is still remembered locally. Tests: `test_the_owners_kill_switch_stops_every_world_write_and_still_remembers_an_opt_out`, `test_a_waiting_approval_is_not_acted_on_while_the_kill_switch_is_engaged`.

This change has **not** run in Sim Hours and is not deployed. A message delivered while the switch is engaged is answered `ignored` and is not replayed after release.

## Remaining gaps
- No policy engine on the Market Week path: no per-action policy record, contact-frequency limits or claim check there. Its replies are fixed templates.
- Injection and order detection are pattern lists; new wording can pass or be missed.
- One shared admin token; no TLS in the service itself.
- No rule blocks an outbound message that names another prospect (a strict expected-failure test records this).
