"""Operator storage. Portable SQL with `?` placeholders. SQLite is the local/test backend; PostgreSQL is added behind the same class
(see storage notes in docs). Migrations are versioned in op_schema_version and applied once each."""
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parent / "migrations"


_CLOCK: list = [None]


def split_statements(text: str) -> list[str]:
    """Migration files hold one statement per `;` + newline."""
    return [x.strip().rstrip(";") for x in text.split(";\n") if x.strip()]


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

    @staticmethod
    def is_unique_violation(exc: BaseException) -> bool:
        """True only for a UNIQUE / PRIMARY KEY clash (a race another writer can win). CHECK, NOT NULL and foreign-key violations are permanent and return False."""
        return isinstance(exc, sqlite3.IntegrityError) and str(exc).startswith(("UNIQUE constraint failed", "PRIMARY KEY"))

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
            self._apply(f)

    def _apply(self, f: Path) -> None:
        """One migration = one transaction (SQLite DDL is transactional): a failure leaves neither partial changes nor a version row.
        BEGIN IMMEDIATE takes the write lock, so two processes starting together apply each migration once."""
        if self.conn.execute("SELECT 1 FROM op_schema_version WHERE name=?", (f.name,)).fetchone():
            return
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            if not self.conn.execute("SELECT 1 FROM op_schema_version WHERE name=?", (f.name,)).fetchone():     # re-check under the lock
                for stmt in split_statements(f.read_text()):
                    self.conn.execute(stmt)
                self.conn.execute("INSERT INTO op_schema_version VALUES (?,?)", (f.name, utcnow()))
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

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
    INSERT OR IGNORE -> ON CONFLICT DO NOTHING, `?` -> `%s`. Each instance lives in its own schema (isolation for tests, or a deployment schema).

    Operations: one autocommit connection per instance, guarded by a lock (concurrency across instances/processes is handled by the database: unique
    indexes, single-statement compare-and-set updates, advisory lock for migrations). The connection is re-established after a drop. Only reads are
    retried transparently; a write that hit a broken connection raises, because its outcome is unknown (callers reconcile, see services/exactly_once.py)."""
    backend = "postgresql"
    RECONNECT_BACKOFF_S = 1.0

    def __init__(self, dsn: str, schema: str = "operator", statement_timeout_ms: int = 30000, lock_timeout_ms: int = 10000, connect_timeout_s: int = 10,
                 migration_lock_timeout_s: int = 60):
        import psycopg
        self._pg = psycopg
        self.IntegrityError = psycopg.errors.IntegrityError
        self.dsn, self.schema, self.connect_timeout_s = dsn, schema, connect_timeout_s
        self._options = f"-c search_path={schema} -c statement_timeout={int(statement_timeout_ms)} -c lock_timeout={int(lock_timeout_ms)}"
        self.lock = threading.RLock()
        self._in_tx = False
        self._last_connect_try = 0.0
        # Serialise schema creation + migrations across processes: first start of several replicas must not race.
        boot = psycopg.connect(dsn, autocommit=True, connect_timeout=connect_timeout_s)
        try:
            # Bounded wait: a crashed holder releases the lock when its session ends; a HUNG holder must not block every replica forever.
            boot.execute(f"SET lock_timeout = {int(migration_lock_timeout_s) * 1000}")
            try:
                boot.execute("SELECT pg_advisory_lock(hashtext(%s))", (f"operator-migrate:{schema}",))
            except psycopg.errors.LockNotAvailable as e:
                raise RuntimeError(f"could not get the migration lock for schema {schema!r} within {migration_lock_timeout_s}s: another instance is migrating or stuck") from e
            boot.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
            self.conn = self._connect()
            self.conn.execute("CREATE TABLE IF NOT EXISTS op_schema_version (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
            for f in sorted(MIGRATIONS.glob("*.sql")):
                self._apply(f)
        finally:
            boot.close()          # closing the session releases the advisory lock

    def _connect(self):
        self._last_connect_try = time.monotonic()
        return self._pg.connect(self.dsn, autocommit=True, options=self._options, connect_timeout=self.connect_timeout_s)

    def _apply(self, f: Path) -> None:
        """One migration = one transaction (PostgreSQL DDL is transactional): a failure leaves no partial changes and no version row."""
        if self.conn.execute("SELECT 1 FROM op_schema_version WHERE name=%s", (f.name,)).fetchone():
            return
        with self.conn.transaction():
            for stmt in self._translate_ddl(f.read_text()):
                self.conn.execute(stmt)
            self.conn.execute("INSERT INTO op_schema_version VALUES (%s,%s)", (f.name, utcnow()))

    @staticmethod
    def _translate_ddl(text: str) -> list[str]:
        import re
        out = []
        for stmt in split_statements(text):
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

    # ---------- connection health ----------
    def _is_broken(self) -> bool:
        return self.conn.closed or self.conn.broken

    def _reconnect(self) -> None:
        wait = self.RECONNECT_BACKOFF_S - (time.monotonic() - self._last_connect_try)
        if wait > 0:
            time.sleep(wait)                       # no tight reconnect loop while the database is down
        try:
            self.conn.close()
        except Exception:
            pass
        self.conn = self._connect()

    def execute(self, sql: str, params=()):
        with self.lock:
            q, p = self._sql(sql), tuple(params)
            if self._is_broken() and not self._in_tx:
                self._reconnect()                  # nothing has been sent yet, so this is safe for reads and writes alike
            try:
                return self.conn.execute(q, p)
            except (self._pg.OperationalError, self._pg.InterfaceError):
                if self._in_tx or not self._is_broken():
                    raise                          # inside a transaction a reconnect would silently drop it
                self._reconnect()
                if q.lstrip().upper().startswith(("SELECT", "WITH")):
                    return self.conn.execute(q, p)  # a read is safe to repeat; a write's outcome is unknown, so it raises and the caller reconciles
                raise

    def one(self, sql, params=()): return self.execute(sql, params).fetchone()
    def all(self, sql, params=()): return self.execute(sql, params).fetchall()

    def has_table(self, name: str) -> bool:
        return bool(self.one("SELECT 1 FROM information_schema.tables WHERE table_schema=? AND table_name=?", (self.schema, name)))

    @staticmethod
    def is_unique_violation(exc: BaseException) -> bool:
        import psycopg
        return isinstance(exc, psycopg.errors.UniqueViolation)         # CheckViolation, NotNullViolation, ForeignKeyViolation are permanent

    def audit(self, kind, ref, detail) -> None:
        self.execute("INSERT INTO op_audit (kind,ref,detail,created_at) VALUES (?,?,?,?)", (kind, ref, detail, utcnow()))

    def transaction(self):
        return _PgTx(self)

    def drop_schema(self):
        self.conn.execute(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE')


class _PgTx:
    def __init__(self, db): self.db = db
    def __enter__(self):
        self.db.lock.acquire()
        try:
            if self.db._is_broken():
                self.db._reconnect()
            self._t = self.db.conn.transaction(); self._t.__enter__(); self.db._in_tx = True
        except BaseException:
            self.db.lock.release(); raise
        return self.db
    def __exit__(self, et, ev, tb):
        try:
            self.db._in_tx = False
            return self._t.__exit__(et, ev, tb)
        finally:
            self.db.lock.release()
