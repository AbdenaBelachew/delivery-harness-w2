# OFFER

Mirrors the Product Registry (`market/registries/product_*.json`); `tests/opagent/test_docs.py` fails if the ids, prices or capability ids here drift from the registry. **Prices are simulated figures I made up. They are not real, and the owner must replace them before any real use.**

Agents may state only what is on this page. Anything else is an unsupported claim (rule R08).

## prod-delivery-harness - Verified Delivery Harness (v0.1.0, active)
Builds, verifies and serves a small business software product from a client request, behind the Sim Hours Factory Contract v1.

- **Customers:** small software teams with a backlog of small internal tools; operations teams needing a rule-driven support desk.
- **Technologies:** Python, FastAPI, SQLite.
- **Price:** `price-pilot-std`, standard pilot, one product, **2500.00 (250000 cents), simulated currency**. (The 4-week simulation's owner raised it to 2750.00 on day 10; the registry in the repo holds 2500.00.)
- **Discount:** none without owner approval (`max_discount_pct_without_approval` 0); hard ceiling 10%.
- **Pilot conditions:** 14 days; one product from one written request; customer written acceptance required; owner approval required for each pilot order; capacity 3; lead time 7 days.

| Capability | Claim | Evidence in repo |
|---|---|---|
| `cap-factory-v1` | Accepts orders through Factory Contract v1 tools describe, submit_order, order_status and deliver over MCP, signed with Standard Webhooks. | `src/harness/api/main.py`, `tests/test_mcp_front_door.py`, `tests/test_front_door.py` |
| `cap-idempotent-orders` | submit_order and deliver are idempotent: a repeated request is not executed twice. | `src/harness/core/idempotency.py`, `tests/test_reliability.py` |
| `cap-examiner-gate` | Generated products pass an independent examiner and a mutation gate before release (local default-mold mutation 23/25; live 7/25 historical). | `src/harness/verification/mutation.py`, `tests/test_examiner.py` |
| `cap-blue-green` | Releases deploy blue-green with rollback on a local process deployer. | `src/harness/delivery/process_deployer.py`, `tests/test_deployer.py` |

- **Unsupported:** non-Python products; 24/7 production hosting SLA; PostgreSQL-backed generated products.
- **Known limitations:** generated mode has never served a real client order; not a per-product container and the sandbox is not an OS jail; the official factory-contract-check was not re-run after local hardening. The live mutation score (7/25) is lower than the local one and must be disclosed if asked.
- **Common objections:** price - the pilot is fixed price, discounts need owner approval; security - the sandbox is not an OS jail.

## prod-compliance-reports - Compliance Report Pack (simulated product) (active)
Exists to prove a second product needs only a registry entry. **No real software stands behind it.**

- **Price:** `price-monthly`, **490.00 (49000 cents) per month, simulated currency.**
- **Capability:** `cap-monthly-pdf`: Produces a monthly compliance summary document from supplied ledger exports (simulated).
- **Capability:** `cap-audit-trail`: Includes an audit trail table of source rows (simulated).
- **Unsupported:** real-time dashboards; regulatory filing submission.
- **Limitations:** simulated product with no real software; no live data connectors. Capacity 10.

## Evidence status
Capability evidence above is Week 2 test evidence run locally. None of it has been verified by a real customer. Delivery through the Factory in the operator simulation is an in-process front door with a stubbed build step.

## Market Week offer (Sim Hours world)

The graded runs did not sell the registry products above. They used the world's Owner Brief: Verified Change Delivery (`product-a`), pilot $4,000, changed to $5,000 during the run, with claims limited to the world's evidence catalogue. These are simulated figures from the world.
