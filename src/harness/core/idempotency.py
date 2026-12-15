"""Durable exactly-once execution. A request_id's side effect runs once; replays return the stored result."""
import json

from harness.core.db import Db, utcnow


class IdempotencyStore:
    def __init__(self, db: "Db | str" = ":memory:"):
        self.db = db if isinstance(db, Db) else Db(db)

    def run_once(self, key: str, fn):
        """Returns (result, replayed). fn runs only if this call wins the unique-key insert.
        A prior attempt stuck in 'started' (crash mid-flight) is NOT re-run: raises, needing reconciliation."""
        c = self.db.conn
        with self.db.lock:
            # INSERT OR IGNORE + rowcount: robust to the driver mis-classifying errors on a shared connection
            won = c.execute("INSERT OR IGNORE INTO idem (key,state,result,ts) VALUES (?,?,?,?)", (key, "started", None, utcnow())).rowcount == 1
            if not won:
                state, res = c.execute("SELECT state, result FROM idem WHERE key=?", (key,)).fetchone()
                if state == "done":
                    return json.loads(res), True
                raise RuntimeError(f"operation {key} in unknown state; reconcile before retry")
        result = fn()  # outside the lock so slow operations don't block others
        with self.db.lock:
            c.execute("UPDATE idem SET state='done', result=? WHERE key=?", (json.dumps(result), key))
        return result, False
