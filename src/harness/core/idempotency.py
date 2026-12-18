"""Durable exactly-once execution. A request_id's side effect runs once; replays return the stored result."""
import json
import threading

from harness.core.db import Db, utcnow


class IdempotencyStore:
    def __init__(self, db: "Db | str" = ":memory:"):
        self.db = db if isinstance(db, Db) else Db(db)
        self._running: set[str] = set()
        self._cv = threading.Condition(self.db.lock)

    def run_once(self, key: str, fn):
        """Returns (result, replayed). fn runs only if this call wins the unique-key insert.

        A concurrent caller waits for that winner. A row left in 'started' with nobody running it
        (a crash mid-flight) is NOT re-run: the caller raises and needs reconciliation.
        """
        c = self.db.conn
        with self._cv:
            won = c.execute("INSERT OR IGNORE INTO idem (key,state,result,ts) VALUES (?,?,?,?)", (key, "started", None, utcnow())).rowcount == 1
            if not won:
                while True:
                    state, res = c.execute("SELECT state, result FROM idem WHERE key=?", (key,)).fetchone()
                    if state == "done":
                        return json.loads(res), True
                    if key not in self._running:
                        raise RuntimeError(f"operation {key} in unknown state; reconcile before retry")
                    self._cv.wait()
            self._running.add(key)
        try:
            result = fn()  # outside the lock so slow operations don't block others
        except BaseException:
            with self._cv:
                self._running.discard(key)
                self._cv.notify_all()
            raise
        with self._cv:
            c.execute("UPDATE idem SET state='done', result=? WHERE key=?", (json.dumps(result), key))
            self._running.discard(key)
            self._cv.notify_all()
        return result, False
