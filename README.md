# Verified Delivery Harness (TRP2 Week 2)
Status: scaffold only. See IMPLEMENTATION_STATUS.md.

## Start
`pip install -r requirements.txt && PYTHONPATH=src uvicorn harness.main:app --port 8080`
## Tests
`PYTHONPATH=src pytest`
## Config
See `.env.example` (Sim Hours variables). Registered harnesses/models: TBD. Sim Hours registration: TBD (needs credentials).
## Credit / originality
No reused third-party code beyond FastAPI/uvicorn/httpx/pytest libraries. All source here is original scaffolding.
