# Context architecture

Code: `src/operator_agent/context/builder.py`. Recipes: `market/registries/context_recipes.json`. Per-agent table: [../../CONTEXT.md](../../CONTEXT.md). Recorded contexts for all six agents: [evidence/generated/context_snapshots.json](evidence/generated/context_snapshots.json).

## How a context is built
1. The agent's recipe lists items, each with a source, a token share and flags: `pinned`, `untrusted`, `compactable`.
2. Each source reads the registries or the database for **one** `prospect_id` and `product_id`.
3. Budget = the smaller of the recipe's `max_tokens` and the agent's `token_budget`.
4. Pinned items are added whole. If they alone exceed the budget the build raises `ContextBudgetError`; nothing authoritative is silently dropped.
5. Other items are truncated to what is left, keeping the most recent entries.
6. A manifest (items, tokens, truncation, registry versions, exclusions) is written with the trace.

Tokens are **estimated** as characters divided by 4. No tokenizer is used.

## Recorded run
A prospect with one commitment, one old message quoting $1,900 and 60 further messages:

| Agent | Estimated tokens / budget | Commitment present | Old price present |
|---|---|---|---|
| conversation | 1186 / 4000 | yes | no |
| sales | 1061 / 3500 | yes | no |
| outreach | 903 / 2500 | yes | no |
| pilot | 259 / 2500 | yes | no |
| lead | 152 / 3500 | not in its recipe | no |
| research | 499 / 3000 | not in its recipe | no |

## Shared facts and consistency
Price, product, limits and owner rules are read live from the registries on every build, so no agent holds its own copy. Commitments are one memory kind, pinned in every recipe that talks to the prospect. After an owner price change the new price beats a stale summary (`test_latest_price_after_owner_change_beats_stale_summary`).

## Compaction
When history exceeds its share, all but the last 3 messages fold into a summary, and money amounts become `[amount omitted: use current registry price]` (`compact_text`). Commitments are a separate pinned item, so compaction cannot remove them.

## Tests
`tests/opagent/test_memory_context.py`: `test_context_isolated_to_one_prospect`, `test_agent_contexts_differ_by_recipe`, `test_untrusted_content_separated`, `test_compaction_preserves_commitments_and_respects_budget`, `test_pinned_overflow_fails_loudly`, `test_compact_text_strips_amounts`. Evals: stale price after compaction (S1), commitment retention, isolation.

## Limits
- Amount stripping is a regular expression; a price written in words passes it. The policy price rule is the backstop.
- The character estimate can be off from a real tokenizer.
- The Market Week operator calls no model and uses **none** of this.
