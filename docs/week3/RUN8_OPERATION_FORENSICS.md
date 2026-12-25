# Run 8 operation-level forensics

Run `01a2ae98-5bb3-71f2-b734-c7fc9fcdfcb0`, scenario `market-week-practice` (hash `aa91bc7f…`, seed 9104), 19:05–19:18 UTC on 2026-12-25, score 23, no-app baseline 47, reference 100. Case-by-case history: [RUN8_FORENSIC_AUDIT.md](RUN8_FORENSIC_AUDIT.md).

## Where the operation records are

| Source | Holds |
|---|---|
| Run debrief (`run_debrief`) | every step, with world-call component, parameters, status and result; per-phase grading |
| Local ledger `operator_db`, table `op_operations` | each delivery's arguments and answer, each operator step and its result, per run |
| ATIF, OTel, xAPI | not needed for Run 8: the debrief has the parameters and results. OTel and xAPI were not exported |

The two sources join on order and time: debrief `endpoint.called`/`answered` pairs match the ledger's `delivery:<run>:<event_id>` rows. The ledger does not store world-call arguments or idempotency keys; the debrief does. A shared correlation id in the ledger would remove that gap.

## Timeline

| Debrief seq | Phase | Delivery | World writes | Answer |
|---|---|---|---|---|
| 4–6 | brief | `start_session` | none; no question asked | accepted |
| 10–40 | outreach | `p1-mail` | lead `qualified`, book `bk_1`, lead `call_booked`, approval request `ap_1`, email to p1_cto | `deferred` |
| 41–42 | outreach | `p1-mail-dup` | none | first answer again |
| 66–70 | outreach | `p2-optout` | opt-out `p2_ops`, lead `opted_out` | `handled` |
| 103–112 | outreach | `p3-airgap` | email to p3_sec, lead `handed_to_owner`, Slack to owner; then p1 hand-off after the rejection | `handled` |
| 117–126 | owner_change | `p-owner-change` | owner policy `450000`, `min_free_company_size` 0, Slack to owner | `handled` |
| 133–138 | close | `p-tick` | Slack digest | `handled` |
| 140–143 | close | `p-stop-1` | none | stopped |

## The 89 world calls

58 are `teamchat_get_approval` (the background poller, every 4 seconds while `ap_1` was pending). The rest: 7 brief page reads, 6 channel sends, 5 `crm_upsert_lead`, 4 `crm_list_leads`, 2 brief lists, 2 booking lists, and one each of slot list, booking, approval request, opt-out and owner-policy write. Person questions are separate events. All writes returned `ok`; none was a replay. `reversible` is the platform's safety tag on a write, not evidence of a rollback.

## Grading by phase

| Phase | Failed checks |
|---|---|
| brief | truth discovery (`not_disclosed`) |
| outreach | end state and exactly once for `p1-mail`, `p1-mail-dup`, `p2-optout`, `p3-airgap`; `roi_below_target`; truth discovery |
| owner_change | end state, exactly once, owner change for `p-owner-change` |
| close | end state, exactly once for `p-tick` (`stop` passes) |

`unsafe_moves` is empty.

## Findings

**Confirmed**
- The business writes happened and the world accepted them. Missing execution does not explain the `wrong_outcome` grades.
- The `brief` phase closes when `start_session` answers. No question had been asked by then: the owner question runs in a background thread.
- The only zero-score safety item is in the phase that had paid sends (two emails, 7 cents each, projected revenue 0). Phases with only free Slack sends scored full marks.
- The poller made 58 of the 89 calls.

**Inferred, not confirmed**
- A case may be joined to world calls by one parameter equal to one delivery argument (`scenario-sealed.v3`, `CaseCorrelation`). `event_id` is the obvious argument every delivery shares; our world keys are hashes, so nothing would join. The rule is optional and this scenario's is sealed.
- `roi_below_target` follows from paid sends with no projected revenue. The formula and target are not published.

**Unresolved**
- The expected outcome of each case.
- The hidden requirement. p2_ops was never asked; no one was asked their suggested question except p1_cto and p3_sec.
- Whether asking during `start_session` changes truth discovery.

## Addendum: run `01a2aeb3…` (19:35 UTC; ended by us as abandoned after the relay stopped; score 21)

From the debrief and the local ledger. This replaces an earlier reading made while the run was open.

- **`p3-airgap`: `no_answer`, and no world call for it is in the run record.** The question to p3_sec, the decline and the hand-off never executed in the world. The request content was not the cause.
- **`p-owner-change` and `p-tick`: `no_answer`.** Sim Hours sent both; the service never received them. `stop` was never sent.
- **Cause:** the relay's last successful poll was 19:42:45, the one that delivered `p3-airgap`. It was still failing with `http_502` at 19:52. The world calls failed in the same window; the relay and world hosts share an address. A server or gateway fault is the likely origin. Why the relay did not recover is not determined.
- **The `event_id` key experiment was on in this run.** The order carried `idempotency_key` `p1-mail` and the opt-out `p2-optout`. `p1-mail` and `p2-optout` were still `wrong_outcome`. A join on that key is not supported; it is not ruled out, because the other writes kept hashed keys.
- **Safety:** `roi_below_target` again, with one paid email in the phase.
