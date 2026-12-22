# Shadow-run trace files (simulation only; every external action was executed against sandboxes)

Each `.jsonl` file is the redacted `op_traces` export of one scenario run (one JSON object per agent step: agent, model, tokens, cost, latency, proposed action,
policy decision, result). `actions_*.jsonl` lists every intercepted external-effect action (intended recipient, parameters, simulated result).

| Folder / file | What it is |
|---|---|
| `probe_contract_v1_live_S01.jsonl`, `probe_contract_v2_live_S01.jsonl` | single-scenario probes while developing the prompt contract (v1, v2) |
| `run1_contract_v2/` | first full run (contract v2) |
| `run2_contract_v3/` | second full run, 3 repeats (contract v3). **Raw trace files for S05 and S08 were overwritten by the diagnostic run below, so those two scenarios' traces are not in this folder; their results are in `evals/live_model/shadow_run_2_contract_v3.json`** |
| `diag_reason_missing/` | diagnostic re-run of S05 and S08 (3 repeats) after adding validator field locations to the trace; found the missing `reason` field |
| `run3_contract_v4/` | third full run (contract v4, first heuristic version of the unsupported-claim check) |
| `run4_final_contract_v4/` | the previous 39/39 run (contract v4, lenient S02, opt-out left to the model), `shadow_run_4_final`: kept untouched |
| `probe_v5_s02_s05/` | probe of contract v5 on S02 and S05 before the full run |
| files in this folder with no subfolder | the new evaluation (contract v5, deterministic opt-out, strict S02), `shadow_run_5_optout_s02_strict` |
