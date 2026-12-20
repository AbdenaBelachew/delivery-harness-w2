# CONVERSATIONS

Discovery transcripts (`ask_person` / `view` / policy reads) copied unchanged from the harness run-6 working directory (`workdir_run6/conversations/`, run date 2026-12-16 to 2026-12-17). Each file holds `qa[]` entries with `ref`, `topic`, `person`, `question`, `answer`.

| File | Order | Kind | Product |
|---|---|---|---|
| halden-order-1.json | halden-order-1 | new | prod-halden-order-1 |
| halden-change-1.json | halden-change-1 | change | prod-halden-order-1 |
| check-order-1.json | check-order-1 | new | prod-check-order-1 (factory-contract-check) |
| check-change-1.json | check-change-1 | change | prod-check-order-1 |

Limits: these are Halden Trail and contract-check conversations, not a Friday or sandbox client. The `molds` table is empty in every recorded run database, because Halden ran on the built-in RefundDesk, so no live run produced a mold. `molds/prod-halden-order-1.v1.json` (from halden-order-1) and `.v2.json` (from halden-change-1, `parent_version` 1) are offline reconstructions: `python scripts/mold_from_conversation.py conversations/halden-order-1.json conversations/halden-change-1.json`. Evidence refs (`qa:26` ...) point into these files.
