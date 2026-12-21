"""Operator storage. Portable SQL with `?` placeholders. SQLite is the local/test backend; PostgreSQL is added behind the same class
(see storage notes in docs). Migrations are versioned in op_schema_version and applied once each."""
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parent / "migrations"


_CLOCK: list = [None]


def set_clock(fn) -> None:
    """Simulation/test hook: all domain timestamps come from one injectable clock so virtual time stays consistent. None = real UTC time."""
    _CLOCK[0] = fn


def utcnow() -> str:
    return (_CLOCK[0]() if _CLOCK[0] else datetime.now(timezone.utc)).isoformat()


class OpDb:
    backend = "sqlite"
    IntegrityError = sqlite3.IntegrityError

    def has_table(self, name: str) -> bool:
        return bool(self.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)))

    def __init__(self, path: str = ":memory:"):
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.lock = threading.RLock()
        self.conn.execute("PRAGMA foreign_keys=ON")
        if path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("CREATE TABLE IF NOT EXISTS op_schema_version (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
        for f in sorted(MIGRATIONS.glob("*.sql")):
            if self.conn.execute("SELECT 1 FROM op_schema_version WHERE name=?", (f.name,)).fetchone():
                continue
            self.conn.executescript(f.read_text())
            self.conn.execute("INSERT INTO op_schema_version VALUES (?,?)", (f.name, utcnow()))

    def execute(self, sql: str, params=()):
        with self.lock:
            return self.conn.execute(sql, params)

    def one(self, sql: str, params=()):
        return self.execute(sql, params).fetchone()

    def all(self, sql: str, params=()):
        return self.execute(sql, params).fetchall()

    def audit(self, kind: str, ref: str | None, detail: str) -> None:
        self.execute("INSERT INTO op_audit (kind,ref,detail,created_at) VALUES (?,?,?,?)", (kind, ref, detail, utcnow()))

    def transaction(self):
        return _Tx(self)


class _Tx:
    def __init__(self, db): self.db = db
    def __enter__(self):
        self.db.lock.acquire(); self.db.conn.execute("BEGIN IMMEDIATE"); return self.db
    def __exit__(self, et, ev, tb):
        try:
            self.db.conn.execute("ROLLBACK" if et else "COMMIT")
        finally:
            self.db.lock.release()


class PgDb:
    """PostgreSQL backend with the same interface. The SQLite migrations are translated mechanically (one source of truth for the schema):
    AUTOINCREMENT -> IDENTITY, REAL -> DOUBLE PRECISION, every other table gets a trailing `seq` identity column (insertion order; replaces SQLite's rowid),
    INSERT OR IGNORE -> ON CONFLICT DO NOTHING, `?` -> `%s`. Each instance lives in its own schema (isolation for tests, or a deployment schema)."""
    backend = "postgresql"

    def __init__(self, dsn: str, schema: str = "operator"):
        import psycopg
        self.IntegrityError = psycopg.errors.IntegrityError
        self.schema = schema
        self.lock = threading.RLock()
        boot = psycopg.connect(dsn, autocommit=True)
        boot.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
        boot.close()
        self.conn = psycopg.connect(dsn, autocommit=True, options=f"-c search_path={schema}")
        self.conn.execute("CREATE TABLE IF NOT EXISTS op_schema_version (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
        for f in sorted(MIGRATIONS.glob("*.sql")):
            if self.conn.execute("SELECT 1 FROM op_schema_version WHERE name=%s", (f.name,)).fetchone():
                continue
            for stmt in self._translate_ddl(f.read_text()):
                self.conn.execute(stmt)
            self.conn.execute("INSERT INTO op_schema_version VALUES (%s,%s)", (f.name, utcnow()))

    @staticmethod
    def _translate_ddl(text: str) -> list[str]:
        import re
        out = []
        for stmt in [x.strip() for x in text.split(";\n") if x.strip()]:
            stmt = stmt.rstrip(";")
            stmt = re.sub(r"INTEGER PRIMARY KEY AUTOINCREMENT", "BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY", stmt)
            stmt = re.sub(r"\bREAL\b", "DOUBLE PRECISION", stmt)
            if stmt.upper().startswith("CREATE TABLE") and "IDENTITY" not in stmt:
                stmt = stmt[: stmt.rindex(")")] + ", seq BIGINT GENERATED ALWAYS AS IDENTITY)"
            out.append(PgDb._sql(stmt))
        return out

    @staticmethod
    def _sql(sql: str) -> str:
        import re
        ignore = re.match(r"\s*INSERT OR IGNORE INTO", sql, re.I) is not None
        if ignore:
            sql = re.sub(r"INSERT OR IGNORE INTO", "INSERT INTO", sql, count=1, flags=re.I) + " ON CONFLICT DO NOTHING"
        sql = re.sub(r"\bORDER BY rowid\b", "ORDER BY seq", sql)
        sql = re.sub(r", rowid\b", ", seq", sql)
        return sql.replace("%", "%%").replace("?", "%s")

    def execute(self, sql: str, params=()):
        with self.lock:
            return self.conn.execute(self._sql(sql), tuple(params))

    def one(self, sql, params=()): return self.execute(sql, params).fetchone()
    def all(self, sql, params=()): return self.execute(sql, params).fetchall()

    def has_table(self, name: str) -> bool:
        return bool(self.one("SELECT 1 FROM information_schema.tables WHERE table_schema=? AND table_name=?", (self.schema, name)))

    def audit(self, kind, ref, detail) -> None:
        self.execute("INSERT INTO op_audit (kind,ref,detail,created_at) VALUES (?,?,?,?)", (kind, ref, detail, utcnow()))

    def transaction(self):
        return _PgTx(self)

    def drop_schema(self):
        self.conn.execute(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE')


class _PgTx:
    def __init__(self, db): self.db = db
    def __enter__(self):
        self.db.lock.acquire(); self._t = self.db.conn.transaction(); self._t.__enter__(); return self.db
    def __exit__(self, et, ev, tb):
        try:
            return self._t.__exit__(et, ev, tb)
        finally:
            self.db.lock.release()
