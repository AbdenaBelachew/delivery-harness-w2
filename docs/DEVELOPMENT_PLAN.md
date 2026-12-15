# DEVELOPMENT PLAN
Blockers first: supply (1) the three official documents, (2) any existing project code, (3) Sim Hours credentials.

Phases (from master prompt s22), each done only when tested:
1. Audit (done for empty repo) 2. Architecture/schema/API 3. Front door + contract + auth + orders
4. Discovery + mold 5. Orchestration + routing + ledger + product repos 6. Examiner + isolated checks + gate
7. Deploy + traffic + idempotency + blue-green 8. Change orders 9. Sandbox container 10. Docs/evidence 11. Final validation

Stack decision (assumption): Python 3.12, FastAPI, SQLite in $SIMHOURS_WORKDIR (no external DB allowed in sandbox).
Next step: add the official docs and reconcile assumed shapes; then the sandbox end-to-end run (Docker build, real gateway/world), a real-model trial of examiner and builders, then run the evidence generator on real data and finalise README/DESIGN/CLAIMS.
