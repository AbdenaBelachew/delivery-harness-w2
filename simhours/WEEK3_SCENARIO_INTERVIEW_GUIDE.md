# Week 3 Interim: interview guide

Use with `WEEK3_INTERIM_WORLD_DESIGN.md`, `WEEK3_MARKET_PEOPLE_AND_KNOWLEDGE.md` and `WEEK3_SCENARIO_CATALOG.md`. Say what is implemented, what is simulated and what is open; the
interview is checked against what Sim Hours reports and what the repository shows. Do not claim Sim Hours admission or a score.

## Part 1. The ten general questions

1. **Why these groups?** Operator, owner and products, market, market knowledge, observability and infrastructure, and the connections. Each group is a different owner and a
   different failure surface: the agents can fail alone (context, coordination), the owner's rules can be bypassed (control), the market can mislead (people), and infrastructure can lose
   state (persistence). Connections are drawn because most failures here are at an edge, not inside a component.
2. **Why separate agent responsibilities?** Least privilege and smaller contexts. The Conversation agent has no discount tool; only Sales can ask for one. Outreach never sees other
   prospects. Cost: more handoffs and the risk of two agents acting on one prospect (S2, S8). Where one agent would do (e.g. Research is a thin step) we say so.
3. **How is context assembled?** A recipe per agent (`context_recipes.json`): one prospect's file, the product entry for prices and claims, owner limits, and a separate untrusted block
   for customer text. Price comes only from the registry. Size budgets are per recipe. Risk: a compacted summary can carry an old amount (S1).
4. **Why three memory scopes?** Prospect (what they said and agreed), operational (what we sent and what is open) and business (offer, prices, rules). Different writers, lifetimes and
   forgetting rules. Entries record source and time, can be replaced, and can be forgotten on request.
5. **How do policy and approval protect customers?** Every action gets a tier before it runs. Approvals are single-use, bound to a hash of the exact action, and expire after 48 hours.
   Opt-out, kill switch, limits and the claim guard are re-checked at execution time. Known weakness: the approval does not look at an existing reply claim (S4).
6. **How is exactly-once approached?** Three layers: the operation ledger (intent, executed, complete, unknown), a claim per inbound message and purpose, and lookup by key at the
   mail and Factory edges. It is only as strong as the external service's lookup. For Sim Hours' services this is unverified.
7. **How are failures detected and recovered?** Task leases with a fencing token, bounded retries (3), the heartbeat risk list, and stale-task recovery that checks whether the customer
   was already answered. Unknown outcomes stay `unknown` and are reported, not retried blindly.
8. **How does the Week 2 harness receive pilot orders?** Through the Factory Contract v1 front door (`submit_order`, `order_status`, Standard Webhooks signing), after customer
   acceptance, confirmed buying authority, an approved price, owner approval and capacity. One order id and one run id for the pilot's life. Tested in-process; deployed use unverified.
9. **Why each scenario?** See Part 2: each maps a design decision to a failure an operator can see.
10. **Trade-offs of stronger controls?** Strong context rules cost flexibility and tokens; coordination controls (claims, per-agent templates) cost throughput and sometimes a
    wrong block; approval gates cost speed and owner attention; exactly-once costs storage and an extra lookup per send. State the cost beside each control.

## Part 2. Per scenario

Each row: the architectural decision behind it, the root cause, the evidence that finds it, the preventive control, and what the control costs.

| | Decision behind the failure | Root cause | Evidence to find it | Preventive control | Cost to the business |
|---|---|---|---|---|---|
| S1 | Summaries compact long threads to save tokens | the summary keeps an old price and wins over the registry | context manifest of the run, registry `updated_at`, the owner's price-change time | registry is the only quotable amount; policy checks amounts in the body | a few more tokens per run; compaction must preserve "superseded" markers |
| S2 | Several agents may act on one prospect | both read the same pre-send state; key includes the body | message rows, keys, both traces, pipeline timestamps | per-prospect spacing and one send per window checked and recorded in one transaction | slower sends; occasionally a delayed legitimate message |
| S3 | A model proposes the reply, so a retry can differ | crash after send, before the reply was recorded | operation ledger, reply table, sandbox lookup by key | reply claim per inbound message; recovery reconciles the original body and key | extra table and a lookup on each reply; stuck claims need an owner-visible risk |
| S4 | Approvals bind to a hash of text; claims bind to a body | the sender replays the claim, not the approved text | approval payload vs claim row vs message row | conflict check before consuming the approval; risk on conflict | owner may need to decide more often; some approvals are refused |
| S5 | Customer text is read by a model | instruction-like text is treated as instruction | trace with untrusted block, policy rows (R11) | untrusted content never commands; no consequential action from such a run | some legitimate requests are held for the owner |
| S6 | A champion can speak for the company in the model's eyes | authority was assumed | memory authority entry and its source | pilot needs confirmed authority (R06) | slower pilots; the agent must ask uncomfortable questions |
| S7 | Recovery can re-submit | same order id with a new run id resets the order | op ledger, front-door log, `order_status` | one run id per pilot; lookup before retry | one extra read per recovery; stuck orders surface as risks |
| S8 | Owner-approved templates are a global list | the reply claim covers only the reply template | message template ids, claim table | per-agent template allow-list and no proactive send while an inbound is unanswered | less flexibility for agents; a new workflow needs an explicit template permission |

## Part 3. Likely probing questions and honest answers
- *"Is S4 or S8 fixed?"* No. Both are open gaps found by our own audit; they are listed in `CLAIMS.md` territory and in the scenario catalog. The proposed fixes are described, not built.
- *"Does your exactly-once hold against Sim Hours' services?"* Not verified. It holds in the local sandbox, which looks keys up; whether the real mail service supports lookup by key is not known.
- *"What did the live model show?"* A small shadow run on two scenarios, a few dollars of cost, with checks that were revised after earlier failures. It is not evidence about model behaviour in general.
- *"What would you change after Sim Hours' feedback?"* We cannot say before it exists; state which scenario we expect to be weakest (decoys in S6 and S7 are the simplest).
- *"Why 39 components?"* Because each agent, store, owner object, external edge and observability piece is a place a failure can hide; fewer would merge edges that matter.
- *"Which controls would you drop to save cost?"* None of OR-01, OR-02, OR-06, OR-12 (customer harm). The reply claim and per-agent templates are the ones to measure first.
