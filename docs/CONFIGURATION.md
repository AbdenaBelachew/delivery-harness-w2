# Configuration (environment)
| Variable | Meaning |
|---|---|
| PORT | listen port (default 8080) |
| SIMHOURS_WORKDIR | durable state (SQLite, products, ledger, conversations) |
| HARNESS_REGISTRATION_SECRET | verifies Authorization + X-SimHours-Signature on the front door |
| HARNESS_PUBLIC_URL | externally reachable base URL (webhook_url in release) |
| HARNESS_RELAY_URL / HARNESS_RELAY_KEY | relay transport (key is secret: environment only, never a file/log) |
| HARNESS_PRODUCT_MODE | `refund_desk` (default) or `generated`; anything else stops start-up |
| HARNESS_AMOUNT_UNIT | `cents` (default) for the refund desk |
| HARNESS_MODEL_STRONG / _CHEAP / _EXAMINER | real model ids for `generated` mode (never defaulted) |
| SIMHOURS_MODEL_ANTHROPIC_BASE_URL / SIMHOURS_MODEL_API_KEY | optional fallback gateway when an order carries no `model_gateway` (**ASSUMED** Anthropic-messages protocol) |
| SIMHOURS_BUDGET_USD | per-run budget (0 = unlimited) |
| SIMHOURS_GIT_REMOTE | remote for generated products; `{product_id}` is substituted |
Per-order data (never environment): `world.mcp_url`, `world.factory_token`, `world.app_token`, `model_gateway`.
