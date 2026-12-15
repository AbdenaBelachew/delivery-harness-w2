"""Single SQLite database (in $SIMHOURS_WORKDIR) with schema applied from migrations/*.sql. UTC timestamps."""
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[3] / "migrations"


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class Db:
    def __init__(self, path: str = ":memory:"):
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.lock = threading.RLock()  # one writer at a time inside this process; UNIQUE constraints guard across processes
        self.conn.execute("PRAGMA foreign_keys=ON")
        if path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA busy_timeout=5000")
        for f in sorted(MIGRATIONS.glob("*.sql")):
            self.conn.executescript(f.read_text())
