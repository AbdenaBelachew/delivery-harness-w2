# Cost and claims

## Cost

| Part | Cost | Kind | Source |
|---|---|---|---|
| Live-model shadow runs (14 files, `deepseek/deepseek-chat`) | **US$0.382484** | measured (provider-reported) | [cost_summary.json](evidence/generated/cost_summary.json), `evals/live_model/` |
| Final shadow evaluation alone | US$0.065179 | measured | `shadow_run_5_optout_s02_strict.json` |
| Four-week simulation (176 scripted calls) | **unavailable** | the scripted double has no price; tokens are chars/4 estimates | [../../RESULTS.md](../../RESULTS.md) |
| Market Week operator, model cost | **no model call is made** | follows from the code: it imports no model provider | `services/market_operator.py` |
| Market Week, Sim Hours cost axis | **not measured** | no model gateway in the run | debriefs in [evidence/market_week/](evidence/market_week/) |
| Hosting, database | not measured | runs on the developer's machine | - |
| AI coding assistant used to build this | not measured | outside the repository | - |

The US$0.38 is only what the committed files report; a run that left no file is not counted. It is not reconciled against a provider invoice.

## Claims ledger

"Local" means test doubles on this machine.

| # | Claim | Code | Evidence | Status |
|---|---|---|---|---|
| C1 | A lead delegates to specialists through durable tasks | `orchestration/orchestrator.py` | `second_product.json` `delegated_tasks` | verified, local |
| C2 | A second product needs only a registry entry | `registries/store.py` | `second_product.json`; named test | verified, local; the product is simulated |
| C3 | Context is scoped per agent and budgeted | `context/builder.py` | `context_snapshots.json` | verified, local; token estimate |
| C4 | Commitments survive compaction, old amounts do not | same | same; named test | verified, local |
| C5 | Memory is versioned, forgettable, scoped | `memory/manager.py` | `memory_lifecycle.json` | verified, local |
| C6 | A crash after the Factory accepts creates no duplicate | `exactly_once.py`, `pilots.py` | `restart_recovery.json` | verified against an in-process Factory |
| C7 | Policy denies restricted actions | `policy/engine.py` | `policy_decisions.json` | verified, local; six-agent path only |
| C8 | The owner kill switch stops the Market Week operator | `market_operator.py` | `market_operator_control.json`; two tests | verified, local; **not** in the Sim Hours runs |
| C9 | Sim Hours final runs: 59, 82, 79, 86, 100 | `services/market_operator.py` at the listed commits | `evidence/market_week/` | debriefs committed for **86 and 100 only**; the run list for the others was copied by hand from Sim Hours |
| C10 | Local test and eval results | - | [evidence/tests/](evidence/tests/) | verified on the working tree |
| C11 | Live model broke no invariant in the shadow runs | `shadow/` | `evals/live_model/` | simulation, one model, small sample |

## Known gaps
[../../CLAIMS.md](../../CLAIMS.md), sections "Read first" (M1-M8), "Known gaps" and "What is not claimed".

## Owner decisions
[OWNER_DECISION_NOTE.md](OWNER_DECISION_NOTE.md).
