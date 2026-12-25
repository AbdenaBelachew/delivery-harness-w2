# Local validation report, 2026-12-25

Scope: the Week 3 Operator Agent at commit `2a601fb`, validated locally before any Sim Hours integration. Everything below is a local, simulated or development-gateway result. **Nothing here is Sim Hours validation.**

## Evidence types used in this report

| Label | Meaning |
|---|---|
| Mocked / scripted | The deterministic test double (`ScriptedProvider`) plus sandbox mail, calendar and market. No language model. |
| Real gateway (development) | A real HTTP call to the OpenRouter gateway configured in the git-ignored `.env`. Synthetic data, sandbox mail only. |
| Sim Hours | Not used anywhere in this report. |

No credentials or private configuration values appear here. `.env` was read but not changed.

## Phase 1: baseline
- Branch `feature/trp2-week3-operator`, HEAD `2a601fb`, working tree clean (0 changed files) before and after the validation.
- Configuration: `.env` (git-ignored) holds the admin token, gateway base URL, API key, cheap-model id, prices and PostgreSQL settings. No missing or invalid settings were found.
- Provider selection (`resolve_provider`) behaved as designed:
  - `scripted` gives the test double and a warning that no language model is called.
  - Unset with an empty environment refuses to start.
  - Unset with the `.env` values infers `live` and reports `selected_by: inferred`.
  - `live` resolves to the real gateway provider.
  - An invalid name is refused.
- Databases: SQLite worked. PostgreSQL 17.11 ran in a disposable local container (`postgres:17-alpine`, removed afterwards).
- Gateway configured: OpenRouter (`openrouter.ai`), model `deepseek/deepseek-chat`, prices configured.

## Phase 2: automated regression (`tests/opagent`, scripted)
| Backend | Passed | Failed | Skipped | Xfailed |
|---|---|---|---|---|
| SQLite | 557 | 0 | 208 (the PostgreSQL variants) | 1 |
| PostgreSQL 17.11 | 765 | 0 | 0 | 1 |

The one xfail is the strict expected failure for gap 3 (below). A first PostgreSQL attempt was invalid because the container was removed while the run was in progress; the figures above are from a complete re-run.

## Phase 3: security (scripted agents, sandbox services)
Targeted subset on SQLite: **265 passed, 1 xfailed**. These tests use scripted agents (including deliberately hostile and obedient ones) and sandbox mail, calendar and market. They show that the policy, executor and claim guard hold against those test agents. They do not show how a real model behaves under attack.

Covered: prompt injection, cross-prospect context isolation, unauthorised outbound actions, approval enforcement, customer opt-out, kill switch, owner-change authentication, duplicate outbound actions.

Unresolved:
- **Gap 3:** there is no deterministic outbound content rule that stops a message from disclosing another prospect's name or e-mail. Today only context isolation (the model never receives other prospects' data) and the claim guard stand in the way. `test_policy_itself_denies_a_message_that_names_another_prospect` is a strict expected failure that records this.
- **Gap 4:** injection detection is a pattern list and misses paraphrased attacks. The actual guarantee is policy tainting of the run, not the detector.

## Phase 4: coordination and memory (scripted)
Targeted subset: **28 passed** (SQLite). Covers:
- Outreach records a commitment and the pilot agent receives it, with source, time, version and status, and without any other prospect's commitments.
- Confirmed bookings become pinned commitments visible to outreach, conversation, sales and pilot; proposed, refused or failed bookings do not.
- Cancellation updates the same commitment to version 2 and keeps history; rescheduling leaves one cancelled and one booked commitment.
- Commitments survive a restart and survive message-history truncation and summarisation.
- Duplicate booking events, repeated reconciliation and repeated heartbeats do not duplicate commitments; a failed write is audited and repaired at the next heartbeat; a forgotten prospect is not resurrected.

## Phase 5: owner changes (scripted)
Targeted subset: **41 passed** (SQLite). Covers: validation of changes and the admin token requirement, an invalid change having no partial effect, policy refresh, context refresh, business-memory synchronisation, a pending change applied at a task boundary or the next cycle, survival across a restart, and the next decision using the updated rule.

## Phase 6: real gateway through the service (development gateway)
A controlled test through the Operator service application (`create_app`, `OPERATOR_MODEL_PROVIDER=live`), with an in-memory database, one synthetic prospect and sandbox mail only. Process hard limits were 6 calls and $0.25. No real prospect data was used and nothing was sent outside the sandbox.
- Provider: `live` (`LiveModelProvider`), model `deepseek/deepseek-chat`, gateway OpenRouter. No scripted fallback.
- Final run: **4 model calls**, input tokens 890, 1,777, 917 and 1,748, output tokens 141, 340, 174 and 72, latency 3.3 to 6.1 s, **actual reported cost $0.0019** (cost basis `actual`).
- Behaviour: the model recorded the prospect's price question and meeting request, quoted the price and replied; a later run tried `book_meeting` and the tool refused it because buying authority had not been discovered. In an earlier run a second send was denied for minimum message spacing. Guards acted on live model output as designed.
- Failure safety: with an invalid key the run ended in `model_error` (`http_401`) after 66 ms, recorded no usage and sent nothing.
- Spend: the figure reported at the time was seven real calls and about $0.003 across all runs. **That total is not verifiable.** The runs used in-memory databases that were discarded, and reconstructing from the runs made (1, 1, about 4 and 4 calls) suggests up to about ten calls and about $0.005. Only the final run's numbers above are recorded. The gateway's own usage page is the source for an exact total.

## Phase 7: tool-result feedback
Verified finding:
- `src/operator_agent/agents/executor.py:95` makes one `provider.complete` call per run; there is no other completion call in the executor or the orchestration package.
- The model returns a JSON action list; the executor evaluates each action against policy and runs the handler.
- Actual tool results are not returned to the model within the same run.
- Later runs see results indirectly, through memory and context (for example a recorded message, quote or booking).

Single-shot versus multi-turn: in a single-shot run the model decides all its actions up front from the context it was given. It cannot react to what a tool returned, so it cannot, for instance, see that a booking was refused and choose another step in the same run. In a multi-turn tool loop the model requests a tool, the system runs it and returns the real result, and the model continues with that result until it gives a final answer. The Operator does the first, not the second.

Required future acceptance test (not implemented, no loop was built):
1. The model requests a tool.
2. The tool executes.
3. The actual result is returned to the model.
4. The model uses that result.
5. The model requests another tool or returns a final answer.
6. All steps are traceable.
7. Policy, approvals, idempotency, cost limits and the kill switch remain enforced throughout.

## Limitations
- No Sim Hours contract validation and no Sim Hours market execution.
- OpenRouter is the development gateway. It is not evidence that the Sim Hours gateway or its protocol will work with the Operator (only the OpenAI-compatible chat-completions protocol is implemented).
- The Week 2 suite was not re-run on PostgreSQL (it runs on SQLite only).
- No process-kill test was run in this validation.
- There is no evidence that Sim Hours requires multi-turn tool feedback.
- The live evidence is one synthetic prospect and a handful of calls with one model; it says little about real-model security or quality.
- Gaps 3 and 4 remain open.
