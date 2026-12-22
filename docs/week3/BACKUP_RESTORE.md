# BACKUP AND RESTORE (operator database)

Primary database: PostgreSQL 17 (docker compose, volume `pgdata`). SQLite is for local development and automated tests. Every command below was run on 2026-12-22 against the compose stack (PostgreSQL 17.11) or against SQLite; where a step is not automated it says so.

What is stored: all operator state in one schema (`operator`): registries (versions), memory (prospect, business, operational), pipeline, approvals, traces, policy evaluations, events, tasks, operations (exactly-once records), messages, meetings, pilots, audit, kill switch. **Not stored:** secrets (they live in the environment) and the Week 2 harness state (its own SQLite volume, see `deploy-procedures/`).

## PostgreSQL (compose)
Passwords: any characters work (the service receives separate `OPERATOR_PG_*` fields), except that Compose treats a single `$` as the start of a variable, so write each literal `$` in `POSTGRES_PASSWORD` as `$$` when it is set in a Compose `.env` file or interpolated by Compose.

Backup (online, consistent, custom format; run from the repo directory with the compose environment set):
```bash
docker compose exec -T postgres pg_dump -U operator -Fc operator > operator-$(date +%F).dump
```
Restore into a **fresh database** to inspect or verify (does not touch the live one):
```bash
docker compose exec -T postgres createdb -U operator operator_restore
docker compose exec -T postgres pg_restore -U operator -d operator_restore --no-owner < operator-YYYY-MM-DD.dump
```
Restore **in place** (disaster recovery; the service is down while it runs):
```bash
docker compose stop operator
docker compose exec -T postgres psql -U operator -d postgres -c "DROP DATABASE operator WITH (FORCE)"
docker compose exec -T postgres psql -U operator -d postgres -c "CREATE DATABASE operator"
docker compose exec -T postgres pg_restore -U operator -d operator --no-owner < operator-YYYY-MM-DD.dump
docker compose start operator        # startup checks run; /readyz turns 200 when migrations and registries are intact
```
Verified: with the kill switch engaged at backup time and released afterwards, the in-place restore brought back the engaged state and the service became ready.

Verify a restored copy (any PostgreSQL reachable from where you run it; `--schema` defaults to `operator`):
```bash
PYTHONPATH=src python scripts/operator_backup.py verify --pg-dsn "host=... user=... password=... dbname=operator_restore"
```
It checks that every migration is applied, no memory slot has two valid records, and every table is readable, and prints row counts. Exit code 1 means not OK. Verified on a restored dump: 5 of 5 migrations, 19 tables, 0 duplicate slots.

Volume-level copy (cold backup) also works but needs the stack stopped: `docker run --rm -v <project>_pgdata:/v -v "$PWD":/b alpine tar czf /b/pgdata.tgz -C /v .` (not exercised in this review).

## SQLite
```bash
python scripts/operator_backup.py backup  --db operator.db --out backup.db     # online backup API; safe while the service writes (WAL)
python scripts/operator_backup.py restore --src backup.db --db operator.db     # refuses to overwrite an existing file: move the old one away first
python scripts/operator_backup.py verify  --db operator.db
```
Round trip covered by `tests/opagent/test_db_hardening.py::test_sqlite_backup_restore_round_trip_and_verify`.

## Migration rollback and compatibility (read before rolling the application back)
Migrations only go forward; there are no down-migrations. Migration `005_memory_one_valid_per_slot.sql` adds a unique index (one valid memory record per scope, entity, kind and slot) and is **not compatible with the previous application version (commit `781c446` and earlier)**: that code writes a new memory record *before* it marks the old one superseded, so against schema 005 every memory *update* fails with `IntegrityError` (first writes still work). Verified by running the old code against a database migrated to 005, and again after the rollback below.

So: **do not roll the application back past this change without rolling the schema back first.** Rolling forward is safe in any order, and a rolling deploy of old and new replicas side by side is not (old replicas fail on memory updates once any new replica has migrated).

Rollback procedure for migration 005 (stop every operator instance first). The statements are identical on both backends:
```sql
DROP INDEX IF EXISTS op_memory_one_valid_per_slot;
DELETE FROM op_schema_version WHERE name = '005_memory_one_valid_per_slot.sql';
```
- SQLite: `sqlite3 operator.db` and paste the two statements.
- PostgreSQL (compose): `docker compose exec -T postgres psql -U operator -d operator -c "SET search_path TO operator; DROP INDEX IF EXISTS op_memory_one_valid_per_slot; DELETE FROM op_schema_version WHERE name = '005_memory_one_valid_per_slot.sql';"` (use your `OPERATOR_PG_SCHEMA` if it is not `operator`).

Then start the older application version. Data written while 005 was active stays valid (superseded records are not touched). Starting the current version again re-applies 005; if the old code created duplicate valid records in the meantime, 005 supersedes all but the newest per slot before creating the index. `tests/opagent/test_db_hardening.py` executes exactly the statements above on both databases, shows the old write order failing on 005 and working after the rollback, and checks that migrating forward again succeeds.

## Recovery behaviour to expect
- **Registries are the source of truth in the database.** After a restore the service uses the restored registry versions; editing `market/registries/*.json` does not change an existing database (publish through `Registry.publish`).
- **Operations in flight at backup time** (state `intent`, `executed`, `unknown`) are reconciled by the normal recovery path on start; nothing is re-sent blindly. A backup restored after the Factory accepted an order that the backup does not know about is the one case that needs a human: compare `op_operations` with the Factory's `order_status`.
- Restoring an old backup rewinds memory, approvals and the kill switch to that moment. Check `/admin/kill-switch` after any restore.
- Automated scheduling of backups is not provided. Schedule `pg_dump` yourself and test restores regularly; retention and off-host copies are your decision.

## Not verified
Restoring a dump from a different PostgreSQL major version; dumps of very large databases; point-in-time recovery (needs WAL archiving, not configured).
