# DESIGN (target; keep to 1-2 pages)
Front door -> order queue -> discovery (world tools) -> versioned mold -> staged build (ANALYSE..RELEASE) -> independent
examiner/gate (separate repo, builders have no credentials) -> blue-green deploy -> traffic via `deliver` with persistent
idempotency. Change orders create new mold versions and pass the same gate. **Nothing above is implemented yet.**
