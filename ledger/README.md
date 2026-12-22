# LEDGER

No model-call ledger exists. The `stage_ledger` table is empty in every recorded run database, because the only runs on record served Halden Trail through the built-in RefundDesk (no model calls). `docs/week2/RESULTS.md` therefore shows 0.000000 USD, which means "none recorded", not a measured price. A generated-mode run writes `ledger/<run>.jsonl` via `src/harness/delivery/pipeline.py`.

To fill this directory: run one generated-mode order with a real model gateway (requires `HARNESS_PRODUCT_MODE=generated`, `HARNESS_MODEL_STRONG`, `HARNESS_MODEL_CHEAP`, and an authorised budget), copy `workdir/ledger/<product>.jsonl` here, then regenerate `docs/week2/RESULTS.md` with `src/harness/verification/evidence.py`. Until then nothing in `docs/week2/RESULTS.md` is a measured cost.
