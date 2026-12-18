# IMPLEMENTATION STATUS
Labels: **VERIFIED** (observed against the real Sim Hours service) · **TESTED LOCALLY** (automated tests, fakes/mocks) · **IMPLEMENTED** (code exists, no meaningful test) · **ASSUMED** (shape guessed, isolated) · **MISSING**.
Test suite: 279 passing in 155.55s (`$env:PYTHONPATH="src"; py -m pytest -q -p no:cacheprovider --basetemp=.pt_suite`), re-run on 2026-12-18 after the execution-boundary changes. One Starlette deprecation warning. Exit code 0. `.pt_tmp` could not be removed (access denied), so this run used `.pt_suite`.

| Area | Status | Evidence / limits |
|---|---|---|
| Factory contract v1 front door (describe/submit_order/order_status/deliver), MCP + REST | VERIFIED | Official `factory-contract-check` scored 100 (relay transport). tests/test_front_door.py, test_mcp_front_door.py |
| Relay worker (inbox_next / ack / reply, reply-first, keepalive) | VERIFIED | Ran live against swan.10academy.org; tests/test_relay.py |
| Idempotent submit_order / deliver, durable | VERIFIED + TESTED LOCALLY | live runs; tests |
| Halden Trail via built-in RefundDesk (policy v1/v2, approvals, retries, discovery) | VERIFIED (score 79, user-reported; axis breakdown not captured) | tests/test_refund_desk.py, test_policy.py, test_desk_discovery.py. Known live weakness: approval posts to `#refund-approvals` failed `channel_unknown` for several tickets (cause unknown; every failing request in the 64 run used exactly `#refund-approvals`, the name in policy R10 and from the support lead; the world gives no channel list) |
| Product-mode composition (`refund_desk` default / `generated`) | TESTED LOCALLY | src/harness/compose.py, tests/test_compose.py. `generated` has never served a real order |
| Generic Pipeline (discover→mold→model stages→examiner→release→deploy) | TESTED LOCALLY (fake agent/world) | tests/test_pipeline.py, test_examiner.py |
| Per-order model gateway | TESTED LOCALLY, field names **ASSUMED** | `agent_from_gateway` accepts `{base_url, api_key, protocol=anthropic_messages, expires_at}`. No real order has ever carried a `model_gateway`; the official schema is unknown (only `{"type":"object"}`). Unsupported protocols are rejected, never guessed |
| Model gateway wire protocol (`/v1/messages`) and prices | **ASSUMED** protocol; prices marked | Anthropic Messages only. Unknown model ids are `cost_basis=placeholder` ($15/$75 per million), not a vendor price. `SIMHOURS_MODEL_OPENAI_BASE_URL` is stored and has no adapter. Redirects are not followed. |
| Per-run budget with atomic reservation | TESTED LOCALLY | tests/test_gateway_budget.py |
| Secret redaction in model errors / ledger / audit | TESTED LOCALLY | `agents.redact` |
| World MCP client vs published tool schemas | VERIFIED names/schemas (fixture captured from real `tools/list`) + TESTED LOCALLY | tests/test_world_contract.py. Real tool names: view, ask_person, mark_build_complete, report_change_live, practice_reset, policy_*, helpdesk_*, payments_*, teamchat_*. `world_brief`/`world_ask`/`world_clock` do NOT exist; virtual time arrives as `virtual_now` in the order |
| Factory vs app token separation | TESTED LOCALLY | `app_world` requires `app_token` (no fallback); `factory_world` uses only the factory token |
| Independent examiner, mutation engine, release gate | TESTED LOCALLY | product contract (`app.py: handle`) is our own invention; real-model check quality untested. The runner's audit hook is not an OS jail (see the boundary row) |
| Generated-code execution boundary | TESTED LOCALLY for the hook, the allowlist, and the Windows job object. POSIX rlimits **IMPLEMENTED, not run on this host**. Separate user, mount namespace, network namespace **BLOCKED** | `src/harness/delivery/sandbox.py`, `tests/test_execution_boundary.py`. A separate process is not isolation. `HARNESS_REQUIRE_OS_ISOLATION=1` fails closed when the OS control is unavailable |
| Blue-green ProcessDeployer, rollback, restart recovery | TESTED LOCALLY | job object (memory, process count, CPU rate, kill on handle close) on this Windows host; 1_000_000 byte body cap; client timeout kills the process; snapshot not writable by the product. Network stays open for the product. Not a per-product container |
| Git push per product | TESTED LOCALLY | one remote cannot hold several products' `main`; use a `{product_id}` placeholder in SIMHOURS_GIT_REMOTE for one repo per product |
| Docker image | **MISSING / UNVERIFIED** | never built. Docker Hub returns 429; the public.ecr.aws mirror pulls the base image (`--build-arg BASE=public.ecr.aws/docker/library/python:3.12-slim`) but `apt-get install git` was too slow to finish |
| Sandbox run, Friday unknown-client run | MISSING | not executed |
| Generic product generation against a real client | MISSING | never run with a real model |
