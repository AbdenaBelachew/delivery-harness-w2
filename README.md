# Week 3 Operator Agent: reviewer guide

Start at [docs/week3/FINAL_SUBMISSION_GUIDE.md](docs/week3/FINAL_SUBMISSION_GUIDE.md). The same documents as one file: [submission_evidence.pdf](docs/week3/evidence/submission_evidence.pdf).

| Rubric row | Start here |
|---|---|
| Architecture | [ARCHITECTURE.md](ARCHITECTURE.md), `market/registries/` |
| Context architecture | [CONTEXT.md](CONTEXT.md), `market/registries/context_recipes.json` |
| Memory and persistence | `memory/`, `src/operator_agent/memory/manager.py`, `tests/opagent/test_memory_context.py` |
| Validation and tests | [FAILURES.md](FAILURES.md), [RESULTS.md](RESULTS.md), `evals/`, `tests/opagent/` |
| Control and truth | [AUTONOMY.md](AUTONOMY.md), [OFFER.md](OFFER.md), [RULES.md](RULES.md), `src/operator_agent/policy/engine.py`, `traces/` |
| Cost and claims | [CLAIMS.md](CLAIMS.md), [RESULTS.md](RESULTS.md) |

The Sim Hours Market Week runs used a separate rule-based component with no language model; read CLAIMS.md gaps M1-M8. The Week 2 harness is described below.

# Verified Delivery Harness (TRP2 Week 2)
Python harness for Sim Hours Factory contract v1. What is verified against Sim Hours, and what is only locally tested, is in `docs/week2/IMPLEMENTATION_STATUS.md`.

## Repository map
| Path | What it is | Week |
|---|---|---|
| `src/harness/`, `migrations/`, `molds/`, `Dockerfile` | the Delivery Harness: Factory Contract v1 front door, build and verification pipeline | 2 |
| `tests/` (all except `tests/opagent/`) | Week 2 test suite | 2 |
| `conversations/`, `deliveries/`, `ledger/`, `workdir_run6/`, `molds/` | Week 2 run evidence and data read by Week 2 code or scripts, so they stay where they are | 2 |
| `checks_boundary/`, `deploy-procedures/` | Week 2 notes and deployment scripts | 2 |
| `src/operator_agent/` | the Operator Agent: agents, policy engine, memory, scheduler, service | 3 |
| `tests/opagent/` | Week 3 test suite | 3 |
| `market/` | simulated market (generator, fixtures, owner script) and the registries (owner, products, agents, context recipes) | 3 |
| `evals/`, `simhours/` | evaluation framework outputs and runner; the local Sim Hours world (not submitted) | 3 |
| `memory/`, `traces/` | outputs of the four-week simulation: weekly snapshots (`memory/week_N`, hash manifests) and execution traces. Generated, not agent memory at runtime | 3 |
| `scripts/` | run, report, backup and verification scripts | 3 (plus a few Week 2) |
| `OFFER.md RULES.md ARCHITECTURE.md CONTEXT.md AUTONOMY.md FAILURES.md RESULTS.md CLAIMS.md` | the required Week 3 documents | 3 |
| `Dockerfile.operator`, `docker-compose.yml`, `.env.example` | operator container, operator + PostgreSQL stack, configuration template | 3 |
| `docs/week2/`, `docs/week3/` | supporting documents per project; start at [docs/README.md](docs/README.md) | 2 / 3 |

## Start
```powershell
pip install -r requirements.txt
$env:PYTHONPATH = "src"
py -m uvicorn harness.api.main:app --host 0.0.0.0 --port 8080
```
`HARNESS_PRODUCT_MODE=refund_desk` (default) serves Halden Trail. `generated` builds an unknown product and needs `HARNESS_MODEL_STRONG` and `HARNESS_MODEL_CHEAP`. The environment fallback is Anthropic Messages when `SIMHOURS_MODEL_ANTHROPIC_BASE_URL` is set. Otherwise `SIMHOURS_MODEL_OPENAI_BASE_URL=https://openrouter.ai/api/v1` uses OpenAI-compatible chat completions. The API key stays in `SIMHOURS_MODEL_API_KEY` and is not written into the repo.

## Tests
```powershell
$env:PYTHONPATH = "src"
py -m pytest .\tests -q -p no:cacheprovider --basetemp=.pt_tmp
```
Collect only `tests/`. Do not collect `docker-backups/`, `.venv/`, generated product repos, or runtime data directories.
## Config
See `.env.example` (Sim Hours variables). Registered harnesses/models: TBD. Sim Hours registration: TBD (needs credentials).
## Credit / originality
No reused third-party code beyond FastAPI/uvicorn/httpx/pytest libraries. All source here is original scaffolding.

## Layout
```
src/harness/
  api/           FastAPI app (main.py)
  core/          config, db, auth, idempotency, registry, approvals
  delivery/      pipeline, agents, routing, discovery, mold, contract, repo, process_deployer, runtime
  verification/  examiner, independent_examiner, mutation, evidence
  product/       RefundDesk product: refund_desk, policy, services, builtin
  world/         MCP world client (client.py) and relay worker (relay.py)
migrations/      SQL migrations      tests/   pytest suite
docs/week2/      Week 2 design, audit, plan and status documents (docs/week3/ for Week 3; index in docs/README.md)
```

---

# Week 3: Operator Agent (simulation)

A persistent multi-agent **Operator** that finds simulated prospects, talks to them, books calls and hands accepted pilots to the Week 2 Delivery Harness through Factory Contract v1. It sits on top of the unchanged Week 2 engine. Everything is **simulated**: the agent "brains" are scripted test doubles, mail and calendar are sandboxes, prices are made-up figures, and no live model or real Factory order has been used. Honest status: RESULTS.md (goal 5 qualified calls, achieved 1), CLAIMS.md, FAILURES.md.

| Document | Content |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | roles, orchestration, registries, recovery, how to register products/rules/agents |
| [OFFER.md](OFFER.md) | registered products, prices, claims, limits |
| [RULES.md](RULES.md) | 13 owner rules with enforcement location and test |
| [CONTEXT.md](CONTEXT.md) | what each agent sees, writes, excludes |
| [AUTONOMY.md](AUTONOMY.md) | ACT / notify / approve / never, backed by traces |
| [FAILURES.md](FAILURES.md), [RESULTS.md](RESULTS.md), [CLAIMS.md](CLAIMS.md) | scenarios and fixes, measured results, claims and limits |
| [docs/week3/BACKUP_RESTORE.md](docs/week3/BACKUP_RESTORE.md) | database backup, restore and verification |
| [docs/week3/LIVE_MODEL_SHADOW_RUN.md](docs/week3/LIVE_MODEL_SHADOW_RUN.md) | the six agents on a real language model, simulation only: method, results, risks |
| [docs/week3/WEEK3_BASELINE.md](docs/week3/WEEK3_BASELINE.md), [docs/week3/WEEK3_PROGRESS.md](docs/week3/WEEK3_PROGRESS.md), [docs/week3/DEMO.md](docs/week3/DEMO.md) | baseline, evidence log, demo script |

## Prerequisites and install
Python 3.12+ (developed on 3.14), `pip install -r requirements.txt`. Docker optional. PostgreSQL optional (SQLite is the default).
```bash
export PYTHONPATH=src
```

## Configuration
Copy `.env.example` to `.env` (never commit it). Operator variables: `OPERATOR_DB` (SQLite path or `postgresql://` DSN), `OPERATOR_ADMIN_TOKEN` (empty disables the admin API), `OPERATOR_MODE=simulation`, `OPERATOR_LOG_LEVEL`, and **`OPERATOR_MODEL_PROVIDER` (required: `live` or `scripted`; empty refuses to start)**. No variable has a secret default.

## Database setup
PostgreSQL 17 is the primary database (docker compose); SQLite is for local development and the automated tests. Migrations in `src/operator_agent/migrations/` apply automatically at startup on both, one transaction each, serialised by an advisory lock so several replicas can start together. For PostgreSQL set `OPERATOR_PG_HOST`, `OPERATOR_PG_USER`, `OPERATOR_PG_PASSWORD`, `OPERATOR_PG_DBNAME` (any password characters work), or a `postgresql://` URL in `OPERATOR_DB`; the service uses schema `OPERATOR_PG_SCHEMA`. The connection is re-established after a drop (reads retry; a write that hit a dead connection raises and is reconciled, never blindly repeated). Backup, restore and **migration rollback** (migration 005 is not compatible with the previous app version): [docs/week3/BACKUP_RESTORE.md](docs/week3/BACKUP_RESTORE.md). Snapshot integrity: `python scripts/verify_manifest.py`.

## Start the service
**Which model runs the agents.** `OPERATOR_MODEL_PROVIDER=live` uses the real model gateway (`SIMHOURS_MODEL_OPENAI_BASE_URL`, `SIMHOURS_MODEL_API_KEY`, `HARNESS_MODEL_CHEAP` or `OPERATOR_LIVE_MODEL`; the launcher reads these from `.env` only when `live` is set explicitly, otherwise they must be in the environment). If the variable is empty and those settings are all in the environment, the service uses live and `/readyz` says `selected_by: inferred`; if they are incomplete it refuses to start. `scripted` is the deterministic test double (no language model; `/readyz` says so) and is never overridden by gateway settings that happen to be present. Invalid live settings refuse to start, and a failing gateway call is a traced `model_error` with no action: there is **no fallback to the scripted agents**. Optional process-lifetime hard stops (`OPERATOR_LIVE_HARD_MAX_CALLS`, `OPERATOR_LIVE_HARD_MAX_USD`) are off unless set; the owner's budgets always apply, and `/readyz` shows model usage and whether a hard stop was reached. Only the OpenAI-compatible chat-completions protocol is implemented (no Anthropic Messages adapter). Local tests of the live path use a mocked transport; **no live call through the service has been made**.
**Owner changes.** `POST /admin/owner-change` (bearer token) with `kind` (`owner` or `product`), `reason` and either a whole `entry` or a partial `changes` (objects merge, lists such as `approved_prices` are replaced whole). The entry is validated and versioned; it is published at once (durable; a restart loads it). If no worker cycle is running it is applied immediately (HTTP 200, `status: applied`); if one is running it is applied at that cycle's next task boundary, between runs (HTTP 202, `status: pending`), or first thing in the next cycle. Applying refreshes every holder of the owner or product entries, re-syncs business memory and publishes a `policy_change` or `price_change` event. `GET /admin/registry/...` shows `version` (stored) and `in_force_version` (used by the running objects); `/readyz` shows `pending_owner_changes`. A run already in progress finishes with the entries it started with. `GET /admin/registry/{owner|product}/{id}` shows the entry in force. Agent entries cannot be changed this way.
The service runs restart recovery at start-up and, unless `OPERATOR_LOOP_INTERVAL_SECONDS=0`, a background worker (`worker.py`: mail ingest, heartbeat every `OPERATOR_HEARTBEAT_SECONDS`, scheduler tick). The owner lists and decides approvals with `GET /admin/approvals` and `POST /admin/approvals/{id}/decide` (bearer token). Limits: mail and calendar are sandboxes, nothing feeds the sandbox inbox over HTTP, and no Factory client is configured, so pilot orders run only in the in-process simulation and tests.

**One command** (reads the `OPERATOR_*` settings from `.env`, ignores the Week 2 keys, never prints secrets):
```bash
python scripts/run_operator.py            # http://127.0.0.1:8090  (health /healthz, readiness /readyz)
python scripts/run_operator.py --check    # connect, migrate, verify and exit, without starting the server
```
Options: `--env-file PATH`, `--host`, `--port` (or `OPERATOR_HOST` / `OPERATOR_PORT`). Variables already set in your shell win over `.env`. With `OPERATOR_PG_HOST` set it uses PostgreSQL, otherwise the SQLite file. Equivalent: `PYTHONPATH=src python -m operator_agent`. Manual form:
```bash
OPERATOR_ADMIN_TOKEN=$(python -c "import secrets;print(secrets.token_urlsafe(32))") \
  python -m uvicorn operator_agent.api.app:default_app --factory --port 8090
curl localhost:8090/healthz ; curl localhost:8090/readyz
curl -X POST localhost:8090/admin/kill-switch -H "Authorization: Bearer $OPERATOR_ADMIN_TOKEN" -H 'content-type: application/json' -d '{"engaged":true,"reason":"demo stop"}'
```

## Run the agents and the market simulation
The four-week simulation drives all six agents (Lead plus five specialists) through a simulated market (seed 42) with owner interventions, mail outages, a restart and an injected crash:
```bash
python scripts/run_four_week.py            # SQLite; add --pg-dsn postgresql://... for PostgreSQL
python scripts/make_reports.py             # regenerate RESULTS.md and FAILURES.md from the result files
```
Outputs: `memory/week_1..4/` (snapshots with sha256 manifest), `traces/sim_seed42.jsonl`, `evals/results/sim_seed42.json`.

## Tests and evaluations
```bash
python -m pytest tests/opagent -q -p no:cacheprovider          # operator suite on SQLite; PostgreSQL variants and concurrency tests run only when OPERATOR_PG_DSN is set (otherwise SKIPPED)
python -m pytest tests -q -p no:cacheprovider --ignore=tests/opagent   # Week 2 regression
python evals/runners/run_evals.py --k 10 --seed 1000 --name evals_k10   # pass^k with ablations
python simhours/validate_world.py                                       # structural check of the local Sim Hours world
```
On Windows with a locked `%TEMP%`, add `--basetemp=<your own dir>`.

## Docker
```bash
docker build -f Dockerfile.operator -t operator-agent .
POSTGRES_PASSWORD=... OPERATOR_ADMIN_TOKEN=... docker compose up --build    # operator + PostgreSQL, simulation mode
```
Compose refuses to start without both values. The Week 2 harness keeps its own `Dockerfile`.

## Sim Hours
`simhours/operator_world.json` holds an interim world (30 components in 4 groups, 6 failure scenarios) written as a local file. **NOT SUBMITTED. NOT ADMITTED.** Sim Hours has not validated it.

## Limitations
The reported 4-week figures come from scripted brains; a live-model run (`deepseek/deepseek-chat` via OpenRouter) was made only as a simulation-only shadow evaluation and is not an unbiased estimate (see docs/week3/LIVE_MODEL_SHADOW_RUN.md); free-text claim detection is a keyword/regex heuristic (RULES.md OR-09) and a failed model task is retried at most 3 times, after which it is reported as not done; the Factory build step is a stub in the in-process front door; goal not met (1 of 5); a pilot customer who opts out gets no further status notices; the service has one shared admin token and no TLS of its own. Full list: CLAIMS.md.

## Credits and reused components
FastAPI, uvicorn, httpx, pydantic, psycopg, pytest. No third-party agent framework: the workflow runner, policy engine, memory and evals are original code in this repo. The Week 3 brief is `TRP2_Week3_Operator_Agent_Master_Prompt.md`.
