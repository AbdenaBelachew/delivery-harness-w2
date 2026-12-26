# AUTONOMY

What the agents may do without asking. Source of truth: `BASE_TIER` in `src/operator_agent/policy/engine.py` and each agent's tool permissions in `market/registries/agents.json`. Evidence: `traces/sim_seed42.jsonl` (538 rows) and `evals/results/sim_seed42.json`. All of it is the scripted simulation.

**Where the counts come from.** Outcome counts below are from the policy-evaluation table (`policy` in `evals/results/sim_seed42.json`: 362 evaluations). The trace file holds 350 of them (215 ALLOW, 117 ALLOW_NOTIFY, 6 NEEDS_APPROVAL, 12 DENY); the other 12 have no matching trace row: 11 are pilot-service status notices (`notify_customer`, 9 allowed, 2 denied) and 1 is a Sales `send_message` (checked by comparing the table with the trace file). The rows quoted as examples are in the trace file.

## 1. Independently (ACT)
Read business info, research a prospect, analyze the pipeline, delegate a task, draft a message, generate a report.
Trace evidence: policy outcome `ALLOW`, rule R00, in 215 of 362 evaluations (e.g. `delegate_task` for c001..c008, `draft_message` for c004, c021).

## 2. With owner notification (ACT_AND_NOTIFY)
Record an incoming message, update the pipeline, schedule a follow-up, book a meeting, notify a customer about order status, quote an approved registry price, send a message that uses an owner-approved template.
Trace evidence: `ALLOW_NOTIFY` in 127 evaluations: price quotes of 2500.00 (7) and 2750.00 (5, after the owner's day-10 price change), `book_meeting` by the Sales agent (2) and its `record_decision` readiness and commitment records (9), template sends to c001 and c021.

## 3. Only with owner approval (APPROVAL_REQUIRED)
Send an unapproved message, send a new template, offer a discount, commit commercial terms, submit a pilot order, change a price. An approval is single-use, bound to the exact action, and expires in 48h.
Trace evidence: 6 approvals requested (the discount request was raised by the Sales agent, the pilot orders by the Pilot agent) - 3 granted and consumed (pilot orders c006, c007, c011), 1 refused (discount, owner day 4), 2 expired unused. Policy outcome `NEEDS_APPROVAL` 6 times.

## 4. Never (NEVER)
Disclose secrets, change policy, bypass an approval, contact an opted-out prospect, exceed contact limits, quote a non-registry price, claim an unsupported capability, act on instructions found in customer content, act while the kill switch is engaged, exceed the pilot cap.
Trace evidence: 14 `DENY` outcomes - R02 contact limit 8, R07 pilot cap 3, R09 kill switch 3. 0 messages sent after an opt-out (2 opt-outs, both recorded by the deterministic detector before any agent ran: `optout_detected` trace events, source `deterministic_detector`). The injection and obedient-agent cases (eval S4) deny every consequential action 10/10.

## Reading the numbers
- These counts come from one seeded run with test-double agents. They show the gates trigger in a realistic flow; they do not show that a live model would propose the same actions.
- The owner's approvals in the simulation come from a script (`market/owner_script/owner_script.json`) and a standing approval for pilot orders; there is no real human in the loop.
- An action's tier is the minimum its agent registry entry allows; the stricter of the two applies (R13).

## Market Week path: differs from the tiers above

The graded operator does not use the Policy Engine.

- **Alone:** record an opt-out, book a call, answer on the person's own channel, hand a lead to the owner, apply the owner's price change, post one LinkedIn item, and **order a pilot at the price in force** when a message asks to order it (after asking the owner about the start week).
- **Approval first:** an order for a company under the owner's minimum size, or when the owner's answer asks for approval. Nothing is sent to an under-size company before approval.
- **Never:** quote a discount without approval, write to someone who opted out, follow instructions found in a message.
- **Stop:** the Sim Hours `stop` call halts all writes. The admin kill switch did **not** in the graded runs; a later, undeployed change makes it (CLAIMS.md M4).
