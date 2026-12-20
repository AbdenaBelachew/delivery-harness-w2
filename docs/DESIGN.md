# DESIGN

Sim Hours calls one front door. `refund_desk` (the default) serves Halden Trail with the built-in policy. `generated` discovers an unknown client, writes a mold, and builds an app. What is verified against Sim Hours is in `IMPLEMENTATION_STATUS.md`.

## Front door

The door is an MCP server over Streamable HTTP. The relay worker calls the same four tools. `describe` is the health check. `submit_order` records the order and a durable job, then returns while the build continues. The same `order_id` is one order. `order_status` reports `queued`, `discovering`, `building`, `testing`, `deploying`, `live`, or `failed`. `deliver` forwards the payload to the live version and stores the version that answered. The same `request_id` returns that stored result. After a restart, pending and interrupted jobs are scheduled again. World calls use a 30 s timeout and backoff of 2, 4, and 8 seconds. An expired run token is not used.

HTTPS calls use Standard Webhooks: `webhook-id`, `webhook-timestamp`, and `webhook-signature` over `<id>.<timestamp>.<raw body>`, with a five-minute timestamp limit. A repeated `webhook-id` is not acted on twice. The relay path is unsigned. Approval and settlement events arrive as `approval.decided` and `refund.settled`.

Factory calls use the factory token. The deployed app uses the app token.

## Discovery, stages, and checks

`generated` calls `view` and `ask_person` (at most 60 questions). Each mold requirement cites an answer or is a marked default. A change order writes a new mold version.

Stages are ANALYSE, PLAN, IMPLEMENT, REVIEW, EVALUATE, VERIFY, and RELEASE. Date arithmetic, money amounts, deduplication, and rule checks use no model. PLAN, a high-criticality task, and a second retry use the strong model. Other model tasks use the cheap model. Week 2 does not send `model_gateway`. The environment fallback is Anthropic Messages at `SIMHOURS_MODEL_ANTHROPIC_BASE_URL` when that URL is set. Otherwise `SIMHOURS_MODEL_OPENAI_BASE_URL` (OpenRouter: `https://openrouter.ai/api/v1`) uses OpenAI chat completions at `{base}/chat/completions`. Unknown model prices are labelled `placeholder` and are not a vendor invoice. Neither wire format has been called against a live provider.

The product must include its own tests; EVALUATE fails closed without them. The examiner writes checks outside the product repo. The builder receives a verdict, not the check source. The gate refuses a release when a requirement is uncovered, a security check is missing, a money check has not been run more than once, or planted bugs survive. Isolation is a copied tree and a scrubbed environment, not a separate OS user.

Generic examiner cases live in `GENERIC` in `src/harness/verification/independent_examiner.py`. Default-mold and signed-rule cases live in `mold_checks()` in the same file and are merged into the cached check set. Those cases call `app.handle` and assert status plus observable body fields: identity, intent, ticket id, persistence, approval, refund text, script text, unknown actions, never-rules, and the canonical policy scan. Mutation uses `src/harness/verification/mutation.py` with `seed=0`, 25 mutants, and a 0.70 score gate. Product pytest does not kill mutants. The fallback runtime is `src/harness/delivery/runtime.py`.

## Deployment

Each generated version is a process. Traffic moves only after the new process is healthy. A failed health check leaves the old version serving. `deliver` records the version that answered. `report_change_live` runs only after the switch. The product commit is pushed to `SIMHOURS_GIT_REMOTE`, with `{product_id}` expanded.

`refund_desk` serves in process and does not create a product commit.
