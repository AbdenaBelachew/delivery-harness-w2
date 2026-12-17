# Sim Hours integration: verified vs assumed
**Verified live:** relay transport and the four contract tools; contract check 100; world tool names/schemas (real `tools/list`, fixture `tests/fixtures/world_tools.json`); order payload keys seen: kind, order_id, run_id, client_name, virtual_now, request_text, product_id (change), world{mcp_url, factory_token, app_token, expires_at, inbound_url, inbound_secret, webhook_secret}.
**Never observed:** a `model_gateway` in an order, the gateway protocol, model ids and prices, a `generated`-mode run, a git remote.
**Tokens expire when the run ends** (`run_ended`). Idempotency keys: a repeat with the same key returns the first result (so never reuse a key across different channels or payloads).
**Open question:** posting approvals to `#refund-approvals` returned `channel_unknown` although a policy page and the persona named it.
Preflight before a real run: tests green → `/healthz` → console *Check health* → *Check contract* → only then start the run. Runs are scarce: no speculative runs.
