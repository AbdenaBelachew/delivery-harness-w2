# Verified Delivery Harness (TRP2 Week 2)
Python harness for Sim Hours Factory contract v1. What is verified against Sim Hours, and what is only locally tested, is in `docs/IMPLEMENTATION_STATUS.md`.

## Start
```powershell
pip install -r requirements.txt
$env:PYTHONPATH = "src"
py -m uvicorn harness.api.main:app --host 0.0.0.0 --port 8080
```
`HARNESS_PRODUCT_MODE=refund_desk` (default) serves Halden Trail. `generated` builds an unknown product and needs `HARNESS_MODEL_STRONG` and `HARNESS_MODEL_CHEAP`. The environment fallback is Anthropic Messages when `SIMHOURS_MODEL_ANTHROPIC_BASE_URL` is set. Otherwise `SIMHOURS_MODEL_OPENAI_BASE_URL=https://openrouter.ai/api/v1` uses OpenAI-compatible chat completions. The API key stays in `SIMHOURS_MODEL_API_KEY` and is not written into the repo.

## Tests
```powershell
$env:PYTHONPATH = "src"
py -m pytest .\tests -q -p no:cacheprovider --basetemp=.pt_tmp
```
Collect only `tests/`. Do not collect `docker-backups/`, `.venv/`, generated product repos, or runtime data directories.
## Config
See `.env.example` (Sim Hours variables). Registered harnesses/models: TBD. Sim Hours registration: TBD (needs credentials).
## Credit / originality
No reused third-party code beyond FastAPI/uvicorn/httpx/pytest libraries. All source here is original scaffolding.

## Layout
```
src/harness/
  api/           FastAPI app (main.py)
  core/          config, db, auth, idempotency, registry, approvals
  delivery/      pipeline, agents, routing, discovery, mold, contract, repo, process_deployer, runtime
  verification/  examiner, independent_examiner, mutation, evidence
  product/       RefundDesk product: refund_desk, policy, services, builtin
  world/         MCP world client (client.py) and relay worker (relay.py)
migrations/      SQL migrations      tests/   pytest suite
docs/            design, audit, plan and status documents
```
