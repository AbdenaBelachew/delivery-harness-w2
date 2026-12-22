"""Backup / restore helpers for the operator database.

SQLite (local, tests):   python scripts/operator_backup.py backup  --db operator.db --out backup.db
                         python scripts/operator_backup.py restore --src backup.db --db operator.db      (refuses to overwrite an existing file)
Any backend:             python scripts/operator_backup.py verify  --db operator.db | --pg-dsn "<libpq conninfo or URL>" [--schema operator]
PostgreSQL dumps use pg_dump / pg_restore (see docs/week3/BACKUP_RESTORE.md); this script does not wrap them."""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def backup_sqlite(db: str, out: str) -> None:
    """Online backup (SQLite backup API): consistent even while the service is writing in WAL mode."""
    src = sqlite3.connect(db)
    try:
        dst = sqlite3.connect(out)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def restore_sqlite(src: str, db: str) -> None:
    if Path(db).exists():
        raise FileExistsError(f"{db} exists: move it away first (a restore never overwrites a live database)")
    s = sqlite3.connect(src)
    try:
        d = sqlite3.connect(db)
        try:
            s.backup(d)
        finally:
            d.close()
    finally:
        s.close()


def verify(db) -> dict:
    """Checks a database handle (OpDb or PgDb): migrations complete, no duplicate valid memory slots, every table readable."""
    from operator_agent.db import MIGRATIONS
    expected = len(list(MIGRATIONS.glob("*.sql")))
    tables = [r[0] for r in (db.all("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'op_%' ORDER BY name") if db.backend == "sqlite" else
                              db.all("SELECT table_name FROM information_schema.tables WHERE table_schema=? AND table_name LIKE 'op_%' ORDER BY 1", (db.schema,)))]
    counts = {t: db.one(f"SELECT COUNT(*) FROM {t}")[0] for t in tables}
    dup = db.one("SELECT COUNT(*) FROM (SELECT 1 FROM op_memory WHERE validity='valid' GROUP BY scope, entity_id, kind, slot HAVING COUNT(*) > 1) d")[0]
    migrations = db.one("SELECT COUNT(*) FROM op_schema_version")[0]
    integrity = db.one("PRAGMA integrity_check")[0] if db.backend == "sqlite" else "ok"
    return {"ok": migrations == expected and dup == 0 and integrity == "ok", "backend": db.backend, "migrations": migrations, "expected_migrations": expected,
            "duplicate_valid_memory_slots": dup, "integrity": integrity, "tables": len(tables), "rows": counts}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["backup", "restore", "verify"])
    ap.add_argument("--db"); ap.add_argument("--out"); ap.add_argument("--src"); ap.add_argument("--pg-dsn"); ap.add_argument("--schema", default="operator")
    a = ap.parse_args()
    if a.cmd == "backup":
        backup_sqlite(a.db, a.out); print(f"backed up {a.db} -> {a.out}")
    elif a.cmd == "restore":
        restore_sqlite(a.src, a.db); print(f"restored {a.src} -> {a.db}")
    else:
        from operator_agent.db import OpDb, PgDb
        r = verify(PgDb(a.pg_dsn, a.schema) if a.pg_dsn else OpDb(a.db))
        print(json.dumps(r, indent=1)); sys.exit(0 if r["ok"] else 1)
