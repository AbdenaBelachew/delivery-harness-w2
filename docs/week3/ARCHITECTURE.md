# Architecture (Week 3 Operator Agent)

The short version required by the tests is [../../ARCHITECTURE.md](../../ARCHITECTURE.md). This is the full one.

## 1. Two execution paths

The repository holds **two** ways of operating. They share the database, the opt-out list, memory's opt-out record and the kill switch, and little else.

| | Six-agent system | Market Week operator |
|---|---|---|
| Runs in | local simulation, evals, the operator service, live-model shadow runs | Sim Hours, through a relay endpoint. **This is what was graded there** |
| Decides | a brain per agent (scripted test double, or a live model in shadow runs) | phrase patterns and rules in code; no model |
| Gate | Policy Engine on every action | its own checks |
| Registries | agents, products, owner | not used |

```mermaid
flowchart TB
  subgraph A["Six-agent system"]
    E[Event bus<br/>op_events] --> S[Scheduler]
    O[Opt-out detector] --> E
    S --> L[Lead]
    L -->|delegate_task<br/>op_tasks| X[Specialists:<br/>Research, Outreach, Conversation,<br/>Sales, Pilot]
    X --> C[Context Builder] --> B[Brain] --> P[Policy Engine] --> T[Tools]
    T --> Mail[sandbox mail and calendar]
    T --> F[Factory Contract v1]
    R[(Registries)] --> C
    R --> P
  end
  subgraph M["Market Week path"]
    SH[Sim Hours] --> Rel[relay.py] --> MS[market_session.py] --> MO[market_operator.py] --> W[World door: CRM, calendar,<br/>channels, approvals, personas]
  end
  P --> DB[(Operator DB)]
  MO --> DB
  K[Kill switch] --> P
  K --> MO
```

## 2. Lead and specialists

Registered in `market/registries/agents.json`, validated by `src/operator_agent/models/registries.py`, stored and versioned by `registries/store.py`. One code path runs all of them (`agents/executor.py`); they differ only by their entry.

| Agent | Input (trigger) | Output (tools) | Memory | May not |
|---|---|---|---|---|
| `agent-lead` (lead) | heartbeat, owner decision, price or policy change, recovery, and each batch of routed events | `delegate_task`, `analyze_pipeline`, `generate_report` | reads prospect; writes operational | touch a prospect |
| `agent-research` | `new_prospect` | `research_prospect`, `update_pipeline` | writes prospect | send anything |
| `agent-outreach` | `outreach_due`, `follow_up_due` | `draft_message`, `send_message`, `schedule_followup` | writes prospect | quote, discount, order |
| `agent-conversation` | `customer_reply` | `send_message`, `quote_price`, `record_incoming_message` | writes prospect | book, discount, commit |
| `agent-sales` | `sales_review` | `record_decision`, `book_meeting`, `offer_discount` (approval) | writes prospect | place orders |
| `agent-pilot` | `pilot_accepted`, `pilot_status_changed`, recovery | `submit_pilot_order` (approval), `notify_customer` | **reads** prospect only | write prospect facts |

## 3. Handoffs

1. An event enters the bus, deduplicated by event id (`scheduler/events.py`).
2. The Scheduler batches routed events (8 per plan) to the Lead.
3. The Lead proposes `delegate_task`; each becomes a row in `op_tasks`, deduplicated by `dedupe_key`.
4. The Orchestrator claims a task with a lease token and runs the specialist (`orchestration/orchestrator.py`).
5. Specialists cannot delegate (only the Lead has the tool). A hand-off between specialists is an event: Conversation records a discount request, which publishes `sales_review`, which the Lead routes to Sales.

## 4. Why split the work

| Reason | What it buys | Evidence |
|---|---|---|
| Least privilege | the agent that reads hostile customer text cannot order or discount | tool lists above; `test_registry_and_policy.py` |
| Small context per role | Research never sees pricing history; Pilot never sees transcripts | [CONTEXT_ARCHITECTURE.md](CONTEXT_ARCHITECTURE.md) |
| Separate budgets | one role cannot spend another's daily limit | `executor.py` `_check_budgets` |

The cost: more hand-offs to get wrong (dropped events, duplicate sends). Both happened and are in [../../FAILURES.md](../../FAILURES.md). One general agent would have fewer moving parts and a larger blast radius. No measured comparison between the two designs was made.

## 5. How a product uses the agents

A product is one registry file, `market/registries/product_*.json`: prices, capabilities with evidence, limits, `delivery_channel`. Events carry a `product_id`; the Context Builder reads that entry live and the Policy Engine checks prices and claims against it. No agent code names a product.

**Second product:** `prod-compliance-reports`. It is a **simulated product with no software behind it**, registered to show the mechanism. Recorded run: [evidence/generated/second_product.json](evidence/generated/second_product.json) (Lead delegates to Research; Conversation quotes 490.00 USD from the registry; Sales raises a discount for approval). Tests: `test_same_agents_sell_second_product_with_only_registry_entry`, eval `e_second_product`.

**Factory Contract v1** is the delivery channel of the **first** product (the Week 2 Delivery Harness), through `integrations/factory.py` and `services/pilots.py`. It is not a second product. The second product has no Factory delivery: `PilotService.validate` refuses a product whose channel is not `factory_contract_v1`.

## 6. Not true of this architecture

- The service builds no Factory client, so pilot submission runs only in the simulation and tests.
- The Market Week path sells the world's `product-a` only and ignores the registries.
- No live model has driven the six agents outside shadow runs.
