"""Approval flow persisted in SQLite. A request never moves money; only a first valid approval event triggers the
operation, exactly once (event-level dedupe via PK, operation-level via IdempotencyStore)."""
import json
from datetime import datetime

from harness.core.db import Db, utcnow
from harness.core.idempotency import IdempotencyStore


class Approvals:
    def __init__(self, db: Db, store: IdempotencyStore | None = None):
        self.db, self.store = db, store or IdempotencyStore(db)

    def request(self, approval_id: str, operation: dict, request_id: str | None = None, expires_at: str | None = None) -> dict:
        """Idempotent: re-requesting an existing approval_id returns its current status unchanged."""
        with self.db.lock:
            self.db.conn.execute(
                "INSERT OR IGNORE INTO approvals (approval_id,request_id,operation,status,created_at,expires_at) VALUES (?,?,?,?,?,?)",
                (approval_id, request_id, json.dumps(operation), "pending", utcnow(), expires_at))
        return {"approval_id": approval_id, "status": self.status(approval_id)}  # no side effect here

    def status(self, approval_id: str) -> str | None:
        r = self.db.conn.execute("SELECT status FROM approvals WHERE approval_id=?", (approval_id,)).fetchone()
        return r[0] if r else None

    def _set(self, approval_id: str, status: str):
        self.db.conn.execute("UPDATE approvals SET status=? WHERE approval_id=?", (status, approval_id))

    def handle_event(self, event_id: str, approval_id: str, approved: bool, execute, now: str | None = None) -> dict:
        c = self.db.conn
        with self.db.lock:
            row = c.execute("SELECT operation,status,expires_at FROM approvals WHERE approval_id=?", (approval_id,)).fetchone()
            if row is None:
                return {"status": "unknown_approval"}
            if c.execute("INSERT OR IGNORE INTO approval_events (event_id,approval_id,approved,received_at) VALUES (?,?,?,?)",
                         (event_id, approval_id, int(approved), utcnow())).rowcount != 1:
                return {"status": "duplicate_event_ignored"}
            op, status, expires = row
            if status == "pending" and expires and datetime.fromisoformat(now or utcnow()) > datetime.fromisoformat(expires):
                self._set(approval_id, "expired"); return {"status": "expired"}
            if status not in ("pending", "executed"):
                return {"status": f"already_{status}"}
            if status == "pending" and not approved:
                self._set(approval_id, "rejected"); return {"status": "rejected"}
            if status == "executed":
                return {"status": "already_executed"}
        res, _ = self.store.run_once(f"approval-op:{approval_id}", lambda: execute(json.loads(op)))
        with self.db.lock:
            self._set(approval_id, "executed")
        return {"status": "executed", "result": res}
