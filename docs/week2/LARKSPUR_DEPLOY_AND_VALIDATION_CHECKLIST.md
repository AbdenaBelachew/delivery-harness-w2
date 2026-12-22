# Larkspur Pantry: deployment and live-validation checklist

Nothing here has been executed. Every step that touches a container, a database, the relay or Sim Hours needs your explicit go-ahead.
Never paste `.env` or container environment dumps into chat or logs; read single named variables only.

## 0. Preconditions (local, read-only)
- [ ] `python -m pytest tests -q` is green on the exact tree you will build (542 passed, 7 skipped at the time of writing).
- [ ] `git status` / `git diff` reviewed; changes committed by you on a branch of your choice. Nothing is force-pushed; no tags or published branches are moved.
- [ ] The OpenRouter key that was printed earlier has been rotated at the provider, and the new value placed in the deployment secret store only.
- [ ] You know how many Sim Hours attempts remain and agree that the next one is the controlled validation attempt.

## 1. Protect existing state (copy, never edit)
- [ ] Identify the running image and keep it as the rollback image (`docker image ls`, record the image id; do not prune it).
- [ ] Copy both SQLite databases and the volume contents to a timestamped backup directory (use the SQLite online backup or stop-free file copy plus `PRAGMA integrity_check` on the COPY). Do not open the originals read-write.
  - the historical database under `/data/workdir/harness.sqlite3`
  - the misplaced database directly under `/data/` (archive only; it is not imported)
- [ ] Record row counts of `orders`, `releases`, `stage_ledger`, `discovery_log` from the copies. These are the "unchanged" reference numbers.

## 2. Build
- [ ] Build under a NEW tag (never overwrite the rollback tag): `docker buildx build --platform linux/amd64 -t verified-delivery-harness:<new-tag> .`
- [ ] The image now defaults `SIMHOURS_WORKDIR=/data/workdir` and sets `HARNESS_EXPECT_WORKDIR=/data/workdir`. Confirm without dumping the environment: `docker image inspect <tag> --format "{{json .Config.Env}}"` and read only those two entries.

## 3. Recreate (only after you authorise)
- [ ] Same volume mount as the current container (`/data`), same published port, same network and restart policy.
- [ ] Pass secrets through the existing mechanism. If you use `--env-file .env`, note that `.env` sets `SIMHOURS_WORKDIR=./workdir` for local runs; put `-e SIMHOURS_WORKDIR=/data/workdir -e HARNESS_EXPECT_WORKDIR=/data/workdir` AFTER `--env-file` so they win. If they are wrong the process refuses to start (that is the guard working).
- [ ] Keep the previous container stopped, not removed, until section 5 passes.

## 4. Post-deploy checks (no Sim Hours, no relay)
- [ ] `/healthz` is OK and the container stays up for a few minutes.
- [ ] Container logs show product mode `generated` and no workdir error.
- [ ] `/data/workdir/harness.sqlite3` is the file in use (its modification time moves; `/data/harness.sqlite3` does not change). Row counts of the four tables are >= the reference numbers.
- [ ] The `HARNESS_MODEL_*`, relay and registration variables are present (check presence of each name, not values).

## 5. Go / no-go for the live attempt
Go only if all of the above pass and you confirm. Rollback plan: stop the new container, start the old one on the same volume, restore nothing (state is append-only; the pre-deploy copies are the safety net).

## 6. Controlled live validation (one attempt, you start it)
Before: write down the attempt count, the seed/scenario, and the time.
While running, watch for these in the harness data (read-only):
- [ ] `audit_events.kind = 'discovery_report'`: `status` must be `ok`, `facts` > 0, `unknown` empty. `incomplete` or `no_facts` fails the order before any model spend by design.
- [ ] `discovery_log`: rows with topic `view` and `tool_schemas` exist (first real capture of the Larkspur view and tool schemas); each of the ten topics and `order_cue` has questions to every persona; no topic above its per-topic cap; total persona questions <= 60.
- [ ] `conversations/<order>.json`: `report.per_topic`, `limit_refusals`, and per-reply `raw` / `disclosure` flags.
- [ ] Compare the captured `tool_schemas` with the assumptions in section 7 before trusting any live-desk result.
- [ ] Live desk results: no `deferred` body with `reason` in `missing_required_argument`, `invalid_argument`, `tool_not_listed`, `approval_channel_unknown`, `tool_call_failed` unless you understand why. Each names the tool and argument.
Stop and do NOT start another attempt if: discovery is incomplete or finds no facts, a tool schema differs from section 7, or any unexpected money movement appears.

## 7. Assumptions that only the live run can confirm
- Larkspur tool names and argument schemas (refund/credit tool, order lookup tool, approval tool, line identifier field, price field).
- Amount unit is integer minor units (cents); approval `amount` accepts the same unit and, for non-money changes, 0 only if the schema allows it.
- Approval webhook payload fields (`approval_id`, `approved`/`decision`).
- Whether scenario-vocabulary context in questions makes personas disclose facts, and whether tool/policy reads count as disclosures.
- Which discovered facts, if any, are among the grader's seven hidden requirements. None is claimed.
- Gates exist only where discovered rules state an office prefix, a threshold and a named channel; if discovery misses the rule the desk will not gate it, so check the report before the run.

## 8. After the attempt
- [ ] Export the run's harness evidence (discovery report, conversation JSON, ledger) before any cleanup; preserve history.
- [ ] Record which scorer outcome maps to which run id (still unresolved for the earlier 0/7 result).
- [ ] No replay of failed orders; no overwrite of product v1.
