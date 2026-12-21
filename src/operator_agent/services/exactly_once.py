"""Exactly-once EFFECT for external actions, within what the external service supports. Flow: (1) persist intent under a unique idempotency key,
(2) call the external service passing that key, (3) persist the external result, (4) mark complete. A crash leaves state 'intent' or 'executed'.
Recovery NEVER blindly retries: it asks the service (lookup by key). Found -> adopt its result. Definitively not found -> safe to execute.
Lookup unavailable -> mark 'unknown' and raise; a human or a later reconcile decides. The guarantee is only as strong as the service's idempotency/lookup."""
import json
import uuid
from typing import Callable

from operator_agent.db import OpDb, utcnow


class OutcomeUnknown(Exception):
    pass


class AmbiguousOutcome(Exception):
    """Raise from an execute() callback when the external effect MAY have happened (timeout, 5xx, dropped connection). State becomes 'unknown'; never auto-retried."""


class Crash(Exception):
    """Raised by test hooks to simulate a process death at a precise point."""


class ExactlyOnce:
    def __init__(self, db: OpDb, hook: Callable[[str], None] = lambda point: None):
        self.db, self.hook = db, hook

    def _row(self, key):
        r = self.db.one("SELECT op_id, state, result, external_ref FROM op_operations WHERE idem_key=?", (key,))
        return r

    def run(self, kind: str, key: str, request: dict, execute: Callable[[str], dict], lookup: Callable[[str], dict | None]) -> dict:
        """execute(idem_key)->result dict; lookup(idem_key)->result dict if the service has it, None if definitively absent, raises if unreachable."""
        r = self._row(key)
        if r is None:
            op_id = "op-" + uuid.uuid4().hex[:12]
            n = self.db.execute("INSERT OR IGNORE INTO op_operations VALUES (?,?,?,'intent',?,NULL,NULL,?,?)", (op_id, kind, key, json.dumps(request, sort_keys=True, default=str), utcnow(), utcnow())).rowcount
            if n == 0:
                r = self._row(key)          # lost a race to another worker
            else:
                self.hook("after_intent")
                return self._execute(key, execute)
        op_id, state, result, ext = r
        if state == "complete":
            return {**json.loads(result), "replayed": True}
        if state == "failed":
            return self._execute(key, execute)           # a recorded definite failure may be retried
        return self.reconcile(key, execute, lookup)

    def _execute(self, key, execute):
        self.hook("before_external")
        try:
            res = execute(key)
        except Crash:
            raise
        except AmbiguousOutcome as e:
            self.db.execute("UPDATE op_operations SET state='unknown', updated_at=? WHERE idem_key=?", (utcnow(), key))
            raise
        except Exception as e:
            self.db.execute("UPDATE op_operations SET state='failed', result=?, updated_at=? WHERE idem_key=?", (json.dumps({"error": str(e)}), utcnow(), key))
            raise
        self.hook("after_external")                      # the external effect exists, our record does not yet
        self.db.execute("UPDATE op_operations SET state='executed', result=?, external_ref=?, updated_at=? WHERE idem_key=?", (json.dumps(res, default=str), res.get("external_ref"), utcnow(), key))
        self.db.execute("UPDATE op_operations SET state='complete', updated_at=? WHERE idem_key=?", (utcnow(), key))
        return {**res, "replayed": False}

    def reconcile(self, key, execute, lookup) -> dict:
        try:
            found = lookup(key)
        except Exception as e:
            self.db.execute("UPDATE op_operations SET state='unknown', updated_at=? WHERE idem_key=?", (utcnow(), key))
            raise OutcomeUnknown(f"cannot determine outcome of {key}: {type(e).__name__}; not retrying") from e
        if found is not None:
            self.db.execute("UPDATE op_operations SET state='complete', result=?, external_ref=?, updated_at=? WHERE idem_key=?", (json.dumps(found, default=str), found.get("external_ref"), utcnow(), key))
            self.db.audit("reconciled_found", key, "external effect existed; adopted without re-executing")
            return {**found, "replayed": True, "reconciled": True}
        self.db.audit("reconciled_absent", key, "external effect absent; executing")
        return self._execute(key, execute)

    def pending(self) -> list[tuple]:
        return self.db.all("SELECT idem_key, kind, state FROM op_operations WHERE state IN ('intent','executed','unknown')")
