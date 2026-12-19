# Configuration (environment)
| Variable | Meaning |
|---|---|
| PORT | listen port (default 8080) |
| SIMHOURS_WORKDIR | durable state (SQLite, products, ledger, conversations) |
| HARNESS_REGISTRATION_SECRET | HTTPS front door: Standard Webhooks (`webhook-id`, `webhook-timestamp`, `webhook-signature`) |
| HARNESS_PUBLIC_URL | externally reachable base URL (webhook_url in release) |
| HARNESS_RELAY_URL / HARNESS_RELAY_KEY | relay transport (key is secret: environment only, never a file/log) |
| HARNESS_PRODUCT_MODE | `refund_desk` (default) or `generated`; anything else stops start-up |
| HARNESS_AMOUNT_UNIT | `cents` (default) for the refund desk |
| HARNESS_MODEL_STRONG / _CHEAP / _EXAMINER | real model ids for `generated` mode (never defaulted) |
| SIMHOURS_MODEL_ANTHROPIC_BASE_URL / SIMHOURS_MODEL_API_KEY | environment fallback when an order carries no `model_gateway` and this URL is set. Protocol: Anthropic Messages `POST {base}/v1/messages`, header `x-api-key`, `anthropic-version: 2023-06-01`. Week 2 does not send `model_gateway`. |
| SIMHOURS_MODEL_OPENAI_BASE_URL | OpenAI-compatible chat completions. A host of `openrouter.ai` is selected even when the Anthropic URL is also set; any other OpenAI base is used only when the Anthropic URL is empty. OpenRouter's base is `https://openrouter.ai/api/v1`. The harness posts to `{base}/chat/completions` with `Authorization: Bearer` and the same `SIMHOURS_MODEL_API_KEY`. Do not append `/chat/completions` to the base. Model ids stay in `HARNESS_MODEL_STRONG`, `HARNESS_MODEL_CHEAP`, and `HARNESS_MODEL_EXAMINER` (OpenRouter ids look like `provider/model`). No live call has been made. |
| SIMHOURS_BUDGET_USD | per-run budget (0 = unlimited). A call reserves its worst-case cost first. If that reservation is larger than the remaining budget, the harness lowers `max_tokens` so the reservation still fits. The call is refused only when even a 256-token completion cannot fit. |
| HARNESS_MODEL_PRICES | optional JSON object of model id to verified input/output USD per million tokens. Example shape: `{"provider/model-name":{"input_per_mtok":0.0,"output_per_mtok":0.0}}`. Unknown models keep the pessimistic `$15/$75` fallback. Do not invent a price. |
| SIMHOURS_GIT_REMOTE | remote for generated products; `{product_id}` is substituted |
Per-order data (never environment): `world.mcp_url`, `world.factory_token`, `world.app_token`, `world.expires_at`, and the observed optional fields `world.webhook_secret`, `world.inbound_url`, `world.inbound_secret`, plus optional `model_gateway`.
`submit_order` requires `order_id`, `run_id`, `kind` (`new_product` or `change`), `client_name`, `request_text`, `world`, and `virtual_now`. `product_id` is required for `change`.
Background World calls run only when `world.mcp_url` starts with `https://`. A Check contract order with a synthetic URL is accepted, then the pipeline skips World discovery and does not mark a live release.
