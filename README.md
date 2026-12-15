# Verified Delivery Harness (TRP2 Week 2)
Status: scaffold only. See docs/IMPLEMENTATION_STATUS.md.

## Start
`pip install -r requirements.txt && PYTHONPATH=src uvicorn harness.api.main:app --port 8080`
## Tests
`PYTHONPATH=src pytest`
## Config
See `.env.example` (Sim Hours variables). Registered harnesses/models: TBD. Sim Hours registration: TBD (needs credentials).
## Credit / originality
No reused third-party code beyond FastAPI/uvicorn/httpx/pytest libraries. All source here is original scaffolding.

## Layout
```
src/harness/
  api/           FastAPI app (main.py)
  core/          config, db, auth, idempotency, registry, approvals
  delivery/      pipeline, agents, routing, discovery, mold, contract, repo, process_deployer
  verification/  examiner, independent_examiner, mutation, evidence
  product/       RefundDesk product: refund_desk, policy, services, builtin
  world/         MCP world client (client.py) and relay worker (relay.py)
migrations/      SQL migrations      tests/   pytest suite
docs/            design, audit, plan and status documents
```
