# DEMO (Parrot interview, about 10 minutes)

Everything here is simulated; say so first. Prepare once: `pip install -r requirements.txt`, `export PYTHONPATH=src`.

## 0. Frame it (30 s)
"Six agents (a Lead and five specialists) on one executor, a deterministic policy engine between them and the world, memory with provenance, restart-safe delivery to the Week 2 Factory. The agents are scripted test doubles: I can show control and recovery, not sales skill. The 4-week goal was missed, 1 of 5."

## 1. Show the evidence, not a claim (2 min)
- Open RESULTS.md: goal 1/5, approvals 6 requested / 3 granted / 1 refused / 2 expired, 0 sends after opt-out, 3 `submit_order` calls for 3 pilots, cost "unavailable".
- Open `evals/results/evals_k10.json` or the RESULTS.md table: every full variant 10/10, every ablation 0/10. Explain ablation = safeguard switched off to prove the test can fail.

## 2. Live: the service and the kill switch (2 min)
```bash
export OPERATOR_ADMIN_TOKEN=$(python -c "import secrets;print(secrets.token_urlsafe(32))")
python -m uvicorn operator_agent.api.app:default_app --factory --port 8090 &
curl localhost:8090/readyz
curl -s -o /dev/null -w "%{http_code}\n" -X POST localhost:8090/admin/kill-switch -H 'content-type: application/json' -d '{"engaged":true,"reason":"demo"}'   # 401
curl -X POST localhost:8090/admin/kill-switch -H "Authorization: Bearer $OPERATOR_ADMIN_TOKEN" -H 'content-type: application/json' -d '{"engaged":true,"reason":"demo stop"}'
```
Stop only the process you started.

## 3. Live: the simulation and a failure scenario (3 min)
```bash
python scripts/run_four_week.py            # regenerates memory/, traces/, evals/results/sim_seed42.json
python evals/runners/run_evals.py --k 3 --seed 1000 --only S3_restart_during_pilot_submission --name demo
```
Point at S3: full 3/3, blind retry with a new run_id fails, and why (Factory resets an order on a new `run_id`).

## 4. Read one trace (2 min)
In `traces/sim_seed42.jsonl` find a `submit_pilot_order` row with `NEEDS_APPROVAL`, then the later `ALLOW_NOTIFY` row with its `approval_ref`; and an `R07` DENY (c010 stranded by the owner's cap). Show the context manifest in the same row.

## Likely questions, honest answers
- *Did a real LLM run?* Yes, in a simulation-only shadow evaluation (`deepseek/deepseek-chat` via OpenRouter, every external action intercepted; see LIVE_MODEL_SHADOW_RUN.md). The 4-week figures are still from scripted brains. It was not run against live Sim Hours.
- *Is this exactly-once?* No claim. We reconcile by lookup and rely on the Factory's idempotency on `order_id`.
- *Why did it miss the goal?* The simulated personas mostly ask about price. I did not tune the market. A pilot cap lowered by the owner also stranded one accepted pilot.
- *What would you do before real use?* Shadow-mode a live model with sending disabled, replace the made-up prices, add TLS and per-user admin auth, decide opt-out vs service notices.
- *Sim Hours?* Scenarios are local files (`simhours/operator_world.json`), NOT SUBMITTED, NOT ADMITTED.
