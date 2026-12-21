"""Local mail sandbox. No real email. Outbound messages live in op_messages (the table the policy engine counts), keyed by a UNIQUE idempotency key;
inbound in op_inbox keyed by external_id (duplicate deliveries are ignored). Failure simulation: fail_next(n) raises TemporaryFailure before anything is stored."""
import uuid
from datetime import datetime, timezone
from typing import Callable

from operator_agent.db import OpDb


class TemporaryFailure(Exception):
    pass


class MailSandbox:
    def __init__(self, db: OpDb, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.db, self.now, self._fail = db, now, 0

    def fail_next(self, n: int = 1): self._fail = n

    def thread_id(self, prospect_id: str) -> str: return f"thr-{prospect_id}"

    def send(self, prospect_id: str, template_id: str, body: str, idempotency_key: str) -> dict:
        if self._fail > 0:
            self._fail -= 1
            raise TemporaryFailure("simulated mail outage")
        existing = self.lookup(idempotency_key)
        if existing:
            return {**existing, "duplicate": True}
        mid = "msg-" + uuid.uuid4().hex[:10]
        n = self.db.execute("INSERT OR IGNORE INTO op_messages VALUES (?,?,?,?,?,?,?,?)",
                            (mid, prospect_id, self.thread_id(prospect_id), template_id, body, "sent", idempotency_key, self.now().isoformat())).rowcount
        if n == 0:
            return {**self.lookup(idempotency_key), "duplicate": True}
        return {"message_id": mid, "external_ref": mid, "status": "sent", "duplicate": False}

    def lookup(self, idempotency_key: str) -> dict | None:
        r = self.db.one("SELECT message_id, status FROM op_messages WHERE idempotency_key=?", (idempotency_key,))
        return {"message_id": r[0], "external_ref": r[0], "status": r[1]} if r else None

    def deliver_pending(self) -> int:
        return self.db.execute("UPDATE op_messages SET status='delivered' WHERE status='sent'").rowcount

    def receive(self, prospect_id: str, body: str, external_id: str) -> bool:
        """True if new; False if this external_id was already received (duplicate event)."""
        return self.db.execute("INSERT OR IGNORE INTO op_inbox VALUES (?,?,?,?,?,0)", (external_id, prospect_id, self.thread_id(prospect_id), body, self.now().isoformat())).rowcount == 1

    def unprocessed(self) -> list[dict]:
        return [dict(external_id=r[0], prospect_id=r[1], body=r[2]) for r in self.db.all("SELECT external_id, prospect_id, body FROM op_inbox WHERE processed=0 ORDER BY received_at, rowid")]

    def mark_processed(self, external_id: str): self.db.execute("UPDATE op_inbox SET processed=1 WHERE external_id=?", (external_id,))

    def history(self, prospect_id: str) -> list[dict]:
        out = [dict(direction="out", at=r[0], template=r[1], body=r[2], status=r[3]) for r in self.db.all("SELECT sent_at, template_id, body, status FROM op_messages WHERE prospect_id=?", (prospect_id,))]
        out += [dict(direction="in", at=r[0], body=r[1]) for r in self.db.all("SELECT received_at, body FROM op_inbox WHERE prospect_id=?", (prospect_id,))]
        return sorted(out, key=lambda x: x["at"])
