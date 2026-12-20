# LEDGER

No model-call ledger exists. The `stage_ledger` table is empty in every recorded run database, because the only runs on record served Halden Trail through the built-in RefundDesk (no model calls). `docs/RESULTS.md` therefore shows 0.000000 USD, which means "none recorded", not a measured price. A generated-mode run writes `ledger/<run>.jsonl` via `src/harness/delivery/pipeline.py`.
