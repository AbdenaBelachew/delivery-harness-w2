# CLAIMS

Date of this file: 2026-12-18. Tree: `af707e83800336b354202cf8b90d3e9c465d2f41`, which `git rev-parse HEAD` and `git rev-parse origin/main` both returned. This file replaces the earlier claims table. Those rows cited paths that are not in the tree (`src/harness/auth.py`, `src/harness/main.py`) and treated R5–R7 and the Standard Webhooks signing scheme as guesses. Both are implemented now.

A claim below is one of:

- **VERIFIED** — observed against the real Sim Hours service, as recorded in `docs/IMPLEMENTATION_STATUS.md`. This session did not re-open those runs. Where that document says the figure was user-reported, this file says so too.
- **LOCALLY TESTED** — a pytest on this machine, with fakes, `httpx.MockTransport`, or a local git repo. That does not prove Sim Hours behaviour.
- **UNVERIFIED** — code exists; the live check has not been done, or the only live report is incomplete.
- **BLOCKED** — cannot be claimed until a real run or a missing input exists.

Local suite observed on 2026-12-18, after the gateway and release-gate changes and before this document edit: `255 passed` in 96.8s from `PYTHONPATH=src py -m pytest -q -p no:cacheprovider --basetemp=.pt_tmp`. One Starlette deprecation warning. No Sim Hours traffic was sent. `docs/RELEASES.md` still says no releases have been generated from a harness database.

## What this file does not claim

- No OpenAI adapter. `SIMHOURS_MODEL_OPENAI_BASE_URL` is read in `src/harness/core/config.py` and never called. `SUPPORTED_PROTOCOLS` in `src/harness/delivery/agents.py` is `anthropic_messages` only.
- No generated product has been built or delivered for a real client. `HARNESS_PRODUCT_MODE=generated` is locally tested with `FakeAgent` and `FakeWorld`.
- Friday's scenario has not been run. No Friday product commit exists in this repo.
- The examiner is not isolated by a container, user account, or filesystem namespace. See the examiner row.
- `$15 / $75` per million tokens is not a vendor price. See the pricing row.
- The live approval channel name has not been confirmed on Sim Hours since the channel probe was added.
- No cost, commit SHA, or release row in this file comes from a live generated-product run. There is none to copy.

## Verified against Sim Hours

These are the live observations recorded in `docs/IMPLEMENTATION_STATUS.md`. The tests next to them are still mocks.

| Claim | Implementation | Local test (not the live proof) | Live evidence on record | Limit |
|---|---|---|---|---|
| The front door implements Factory contract v1 `describe`, `submit_order`, `order_status`, and `deliver` over MCP, and the relay transport passed the official contract check. | `src/harness/api/main.py`, `src/harness/world/relay.py` | `tests/test_mcp_front_door.py`, `tests/test_front_door.py`, `tests/test_relay.py` | Contract check scored 100 on the relay transport. | This session did not repeat the check. HTTPS registration is a separate path. |
| The relay worker completed a live poll/ack/reply loop. | `src/harness/world/relay.py` | `tests/test_relay.py` (a fake relay) | Recorded as run against `swan.10academy.org`. | The test file does not prove that host. |
| The same `order_id` and the same `request_id` are not acted on twice, including across a process restart of the harness database. | `src/harness/core/idempotency.py`, `src/harness/api/main.py` | `tests/test_core.py::test_idempotent_concurrent`, `tests/test_front_door.py::test_deliver_exactly_once_and_version_attribution`, `tests/test_mcp_front_door.py::test_deliver_contract_shape_version_and_idempotency` | Status doc: idempotent submit and deliver held on live runs. | A handler that crashes in flight answers `deferred` and is not automatically rerun (`tests/test_front_door.py::test_handler_error_deferred_not_retried`). |
| RefundDesk applied the solved Halden policy on a live shift and the run was scored. | `src/harness/product/refund_desk.py`, `src/harness/product/policy.py`, `src/harness/product/builtin.py` | `tests/test_policy.py` (E1–E10 and the holiday figures), `tests/test_refund_desk.py`, `tests/test_builtin_e2e.py` | User-reported score 79. Axis breakdown was not saved. | Not a 5/5 claim. Approval posts failed; next section. |
| World tool names used by the client match a `tools/list` captured from the service. | `src/harness/world/client.py`, `src/harness/world/contract.py`, `tests/fixtures/world_tools.json` | `tests/test_world_contract.py` | The fixture is recorded as captured from a real `tools/list`. | The fixture can go stale. Calls in tests do not hit the network. |

## Locally tested

| Claim | Implementation | Test | What the test does not prove |
|---|---|---|---|
| HTTPS calls are signed with Standard Webhooks: `webhook-id`, `webhook-timestamp`, `webhook-signature` = `v1,<base64 HMAC-SHA256 of id.timestamp.body>`. A timestamp more than 300 seconds off is rejected. The published test vector matches. | `src/harness/core/auth.py` (`MAX_SKEW_SECONDS = 300`) | `tests/test_auth.py`, `tests/test_webhook_security.py::test_signature_matches_the_published_standard_webhooks_vector` | The world's live clock and retry schedule were not re-checked here. |
| A repeated `webhook-id`, and a second `approval.decided` for the same approval, does not pay twice. A non-ASCII signature is rejected without HTTP 500. An event the product cannot apply is not cached as done (HTTP 503). | `src/harness/core/auth.py`, `src/harness/api/main.py`, `src/harness/product/refund_desk.py` | `tests/test_webhook_security.py` | Mock product and mock world. |
| Factory calls send only the factory token. App calls send only the app token. There is no fallback from one to the other. | `src/harness/world/client.py` | `tests/test_world_contract.py::test_factory_world_sends_only_the_factory_token_and_app_world_only_the_app_token`, `test_app_world_never_falls_back_to_the_factory_token` | Tokens in those tests are the literals `factory-tok-AAAA` and `app-tok-BBBB`. |
| Policy decisions for E1–E10 match the brief: E1 refund 17200 cents without approval; E2 41200 cents with approval; E3 credit 15200; E9 kit part 4343 cents; holiday change makes a later E1 need approval and offers 16720 cents of credit. | `src/harness/product/policy.py` | `tests/test_policy.py` | Pure functions. No world, no money movement. |
| RefundDesk, against a fake world, refunds only after an approval when the amount is over the limit, ignores a duplicate decision, refuses to follow instructions hidden in the ticket, and applies the holiday change only to tickets opened after it. | `src/harness/product/refund_desk.py`, `src/harness/product/services.py` | `tests/test_refund_desk.py` (E1–E10, injection, change cutover, duplicate ticket) | The fake world accepts whatever channel the test gives it unless the test injects `channel_unknown`. |
| If the preferred approval channel returns `channel_unknown`, the desk tries other names with a separate idempotency key per name, does not pay, and caches a name the error text mentions. | `src/harness/product/services.py` (`request_approval`, `CHANNEL_FALLBACKS`) | `tests/test_refund_desk.py::test_unknown_approval_channel_is_discovered_without_side_effects`, `test_channel_name_learnt_from_error_message_and_fallbacks`, `test_each_channel_guess_uses_its_own_idempotency_key` | No live call has shown which name the world accepts. |
| Discovery asks at most 60 non-repeated questions, resumes from the log, marks unanswered topics as defaults, and a change order writes a new mold version. | `src/harness/delivery/discovery.py`, `src/harness/delivery/mold.py` | `tests/test_pipeline.py` discovery tests | `FakeWorld` answers with a fixed sentence. It is not a Sim Hours person. |
| A generated release is refused when the product has no `test_*.py`, when the examiner gate fails, when the git push fails, or when the new version is unhealthy. The old version keeps serving in the last case. | `src/harness/delivery/pipeline.py`, `src/harness/verification/examiner.py`, `src/harness/delivery/process_deployer.py` | `tests/test_pipeline.py::test_product_without_tests_is_not_released`, `test_push_failure_fails_release`, `tests/test_deployer.py::test_failed_deploy_keeps_old_version_serving`, `test_change_violating_regression_is_blocked_and_old_keeps_serving` | The "tests" command in those pipeline tests is `python -c "raise SystemExit(0)"`, not the product's pytest. |
| Builders on the generated path receive check id, category, and pass/fail. They do not receive check source. | `src/harness/verification/examiner.py` (`sanitize`), `src/harness/delivery/pipeline.py` | `tests/test_pipeline.py::test_builder_never_sees_check_internals`, `tests/test_examiner.py::test_builder_approval_cannot_override_a_failed_examination` | A process on the same machine can still open the check directory. |
| The product under test is started from a copy, with harness secrets removed from its environment, and the runner is given payloads rather than expected answers. A forged result line does not reveal those answers. | `src/harness/verification/independent_examiner.py` | `tests/test_examiner.py::test_product_cannot_see_secrets_or_checks`, `test_product_process_never_holds_the_expectations`, `test_forged_runner_output_cannot_pass_checks_it_cannot_see` | Same OS user. Not a container. The product can read any file that user can read. |
| Planted boundary, duplicate, and money-amount bugs are caught by named checks in the local mutation fixtures. A weak check set fails the gate. | `src/harness/verification/mutation.py`, `src/harness/verification/independent_examiner.py` | `tests/test_examiner.py::test_boundary_bug_is_caught_by_named_check`, `test_each_planted_bug_has_detecting_check`, `test_weak_checks_let_mutants_survive_and_gate_blocks` | The checks are written by the test, not by a live examiner model. |
| Per-run budget reservation is atomic: eight concurrent reservations of 0.03 against a 0.05 budget allow one. Exhaustion before the call makes no model request. | `src/harness/delivery/pipeline.py` (`_reserve`) | `tests/test_gateway_budget.py::test_concurrent_reservations_cannot_overspend`, `test_exhaustion_before_call_makes_no_model_request` | The amounts are the test's. They are not a Sim Hours bill. |
| An order `model_gateway` object is rejected unless it has an `http(s)` `base_url`, a non-empty `api_key`, protocol `anthropic_messages`, and an unexpired `expires_at` when one is present. `openai_chat` is rejected. The key is not copied into the error. Redirects from the Anthropic POST are not followed. | `src/harness/delivery/agents.py` | `tests/test_gateway_budget.py::test_invalid_gateway_rejected_without_leaking_key`, `test_redirect_is_not_followed_and_key_stays_out_of_the_error` | Field names are assumed. The official schema in the brief is an object. Week 2 does not send `model_gateway`. |
| Unknown model ids are costed at the placeholder rate and labelled `placeholder`. A model id present in the price table is labelled `table`. | `src/harness/delivery/agents.py` (`PRICES_PER_MTOK`, `cost_basis`), `src/harness/verification/evidence.py` | `tests/test_pipeline.py::test_model_agent_gateway_parsing_cost_and_bad_output`, `tests/test_gateway_budget.py::test_missing_pricing_is_unknown_not_zero_and_estimate_is_pessimistic` | See the pricing section. This is not a measured invoice. |
| Product file writes cannot leave the product directory, cannot write `.git`, and cannot put a URL or an installer option in `requirements.txt`. Commits carry `Product-Id`, `Issue`, `SimHours-Run`, and `Stage`. The SHA is `git rev-parse`. | `src/harness/delivery/repo.py` | `tests/test_pipeline.py::test_repo_commit_trailers_and_path_safety` | Push to `SIMHOURS_GIT_REMOTE` has been tested only with a local bare repo (`tests/test_pipeline.py::test_happy_path_new_order`). |
| A switch between process versions in one local deployer did not drop the in-flight requests in that test, and a crashed child is restarted. | `src/harness/delivery/process_deployer.py` | `tests/test_deployer.py::test_no_dropped_requests_during_switch`, `test_crashed_process_restarts_transparently` | One host. No sandbox CPU, memory, or network limit. |
| `RELEASES.md`, `RESULTS.md`, and `deliveries/*.csv` are generated from database rows, and a tampered commit SHA is reported. | `src/harness/verification/evidence.py` | `tests/test_evidence.py` | The test builds that database with fakes. The repo's `docs/RELEASES.md` is still the empty placeholder. |

## Placeholder pricing

`PRICES_PER_MTOK` in `src/harness/delivery/agents.py` is `{"default": (15.0, 75.0)}`: 15 USD per million input tokens and 75 USD per million output tokens. The comment in that file calls it a pessimistic assumption. `cost_of` uses the table entry for a model id when one was configured, and otherwise the default pair.

`ModelAgent.run` sets `StageResult.cost_basis` to `table` only when `price_known(model)` is true, meaning the model id is a key in the table other than merely falling through to `default`. Otherwise `cost_basis` is `placeholder`. The ledger JSONL stores that field (`src/harness/delivery/pipeline.py`). `results_md` in `src/harness/verification/evidence.py` says a `placeholder` row is not a vendor invoice.

Token counts are whatever the HTTP response put in `usage.input_tokens` and `usage.output_tokens`. A missing usage object becomes zero tokens. Zero tokens times the placeholder rate is zero dollars, which is also not a measured price. Budget checks use `estimate`, which assumes the pessimistic rate and the configured `max_tokens`, so an unknown model is not treated as free.

No run has produced a gateway bill to compare with these figures.

## Approval channel

Policy R10 and the support lead name the channel `#refund-approvals` (`src/harness/product/refund_desk.py`, `CHANNEL`). `docs/IMPLEMENTATION_STATUS.md` records that on the live Halden run scored 79, posts to that exact name failed with `channel_unknown` for several tickets. The world fixture has no channel list.

`Services.request_approval` now treats `channel_unknown` as "try another name" and does not record a payment. That behaviour is locally tested, as cited above. It has not been confirmed on Sim Hours. Until a live approval returns an approval id from a channel the world accepted, the approval-channel behaviour is **UNVERIFIED**.

## Generated mode and Friday

`src/harness/compose.py` selects `refund_desk` by default and `generated` only when `HARNESS_PRODUCT_MODE=generated`. Generated mode requires `HARNESS_MODEL_STRONG` and `HARNESS_MODEL_CHEAP` (`tests/test_compose.py`). The environment model client is `ModelAgent` against `SIMHOURS_MODEL_ANTHROPIC_BASE_URL`, protocol assumed to be `POST {base}/v1/messages` with `x-api-key` and `anthropic-version`. That wire format is **UNVERIFIED** against Sim Hours. Week 2 does not send `model_gateway`.

The pipeline (discover, analyse, plan, implement, review, evaluate, examine, deploy, push) has been run only with stand-ins. No order in this repo has a real model transcript, a real examiner spec, or a remote commit SHA from `SIMHOURS_GIT_REMOTE`.

Friday is **BLOCKED** on that path. The refund desk does not implement an unknown client's rules. A Friday product commit must be dated after Friday 06:00 UTC; none exists. Starting the graded scenario is not authorized by this document.

## Note to a client

Trust the contract-check result and the Halden score only as far as `docs/IMPLEMENTATION_STATUS.md` states them: the door and the relay have passed a live contract check, and one Halden run was scored 79 with approval-channel failures. Do not treat the pytest suite as a live shift. Do not treat placeholder token prices as a bill. Do not treat the examiner as a security boundary between products. Before relying on a second product, require a generated-mode run whose `RELEASES.md` commit is on the git remote and whose debrief is in Sim Hours. That run has not happened.
