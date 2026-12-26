# Week 3 Operator Agent: submission guide

## Read this first

- The **six-agent system** (lead plus research, outreach, conversation, sales, pilot) is exercised by tests and evals with scripted test doubles; a live model was used only in shadow runs.
- The **Sim Hours Market Week runs** used one rule-based component, `src/operator_agent/services/market_operator.py`. It uses no model, no Policy Engine and no registries. Scores are not evidence for the six-agent system.
- The graded code is commit `4a6471e`. Changes made after it (kill switch in the Market Week path, `.gitattributes`, these documents) were not run in Sim Hours.
- The second product is **simulated**.

## Grading criteria to evidence

| Criterion | Read | Implementation | Check it |
|---|---|---|---|
| Architecture | [ARCHITECTURE](ARCHITECTURE.md) | `market/registries/`, `src/operator_agent/orchestration/orchestrator.py` | [second_product.json](evidence/generated/second_product.json) |
| Context architecture | [CONTEXT_ARCHITECTURE](CONTEXT_ARCHITECTURE.md) | `src/operator_agent/context/builder.py`, `market/registries/context_recipes.json` | [context_snapshots.json](evidence/generated/context_snapshots.json), `tests/opagent/test_memory_context.py` |
| Memory and persistence | [MEMORY_AND_PERSISTENCE](MEMORY_AND_PERSISTENCE.md) | `src/operator_agent/memory/manager.py`, `src/operator_agent/services/exactly_once.py`, `src/operator_agent/migrations/` | [memory_lifecycle.json](evidence/generated/memory_lifecycle.json), [restart_recovery.json](evidence/generated/restart_recovery.json) |
| Validation and tests | [VALIDATION_AND_TESTS](VALIDATION_AND_TESTS.md) | `evals/runners/run_evals.py`, `tests/opagent/` | [eval results](../../evals/results/evals_k10_week3_final.json), `evidence/tests/` |
| Control and truth | [CONTROL_AND_TRUTH](CONTROL_AND_TRUTH.md) | `src/operator_agent/policy/engine.py`, `market_operator.py` | [policy_decisions.json](evidence/generated/policy_decisions.json), [market_operator_control.json](evidence/generated/market_operator_control.json) |
| Cost and claims | [COST_AND_CLAIMS](COST_AND_CLAIMS.md), [CLAIMS](../../CLAIMS.md), [OWNER_DECISION_NOTE](OWNER_DECISION_NOTE.md) | `evals/live_model/` | [cost_summary.json](evidence/generated/cost_summary.json) |

## Market Week record

[final_runs.json](evidence/market_week/final_runs.json) lists the final runs: 59, 82, 79, 86, 100 (mean of the two best: 93). Debriefs are committed for [86](evidence/market_week/debrief_01a2b340_score86.json) and [100](evidence/market_week/debrief_01a2b37c_score100.json) only. The phrase rules were adjusted after reading results on the same scenario, so 100 is not an unbiased estimate.

## Run it locally (no external service)

```powershell
pip install -r requirements.txt
$env:PYTHONPATH = "src"
python -m pytest tests/opagent -k "not postgresql"
python evals/runners/run_evals.py --k 10 --name my_run
python scripts/make_week3_evidence.py   # overwrites docs/week3/evidence/generated/
```

For the PostgreSQL tests also set `OPERATOR_PG_DSN` to a throwaway PostgreSQL 17 database.

## Main limitations

1. The Market Week path has no Policy Engine, and orders at the price in force without owner approval.
2. No live-model run of the whole six-agent flow in production, and no real customers, mail or payments.
3. Restarts are simulated by closing and reopening the database, not by killing a process.
4. An event interrupted mid-handling resumes only if it is redelivered.
5. The full list is in [CLAIMS.md](../../CLAIMS.md), section "Read first".
