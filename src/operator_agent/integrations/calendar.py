"""Local calendar sandbox. Owner availability = weekdays at fixed hours (config, not code constants of business meaning). A booking is recorded only if:
the prospect is qualified, not opted out, the slot was proposed to them, the customer confirmed that exact slot in an inbound message after the proposal,
and the slot is free (partial UNIQUE index guarantees one booking per slot even under races)."""
import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable

from operator_agent.db import OpDb, utcnow

HOURS = (10, 14)
MIN_SCORE = 60


class BookingRefused(Exception):
    pass


class CalendarSandbox:
    def __init__(self, db: OpDb, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc), hours=HOURS, horizon_days: int = 14):
        self.db, self.now, self.hours, self.horizon = db, now, hours, horizon_days
        self.on_change = None            # callable(meeting_id), set by assemble: records the booking or cancellation as a commitment in the prospect's memory

    def _changed(self, meeting_id: str) -> None:
        if self.on_change is None:
            return
        try:
            self.on_change(meeting_id)
        except Exception as e:      # the booking itself is already stored: never undo or hide it; the heartbeat re-derives the commitment from the calendar
            self.db.audit("meeting_commitment_failed", meeting_id, f"{type(e).__name__}: {str(e)[:150]}")

    def _slots(self):
        d = self.now().replace(minute=0, second=0, microsecond=0)
        for i in range(1, self.horizon + 1):
            day = d + timedelta(days=i)
            if day.weekday() < 5:
                for h in self.hours:
                    yield day.replace(hour=h).isoformat()

    def availability(self) -> list[str]:
        busy = {r[0] for r in self.db.all("SELECT slot_start FROM op_meetings WHERE status='booked'")}
        return [s for s in self._slots() if s not in busy]

    def propose(self, prospect_id: str, n: int = 3) -> list[str]:
        slots = self.availability()[:n]
        for s in slots:
            self.db.execute("INSERT INTO op_meetings VALUES (?,?,?,'proposed',?,?,NULL)", (f"mtg-{uuid.uuid4().hex[:8]}", prospect_id, s, utcnow(), utcnow()))
        return slots

    def qualified(self, prospect_id: str) -> tuple[bool, str]:
        if self.db.one("SELECT 1 FROM op_optouts WHERE prospect_id=?", (prospect_id,)):
            return False, "opted out"
        p = self.db.one("SELECT score FROM op_pipeline WHERE prospect_id=?", (prospect_id,))
        if not p or (p[0] or 0) < MIN_SCORE:
            return False, "score below qualification threshold"
        a = self.db.one("SELECT content FROM op_memory WHERE scope='prospect' AND entity_id=? AND kind='authority' AND validity='valid'", (prospect_id,))
        if not a or json.loads(a[0]).get("status") == "unknown":
            return False, "buying authority not yet discovered"
        return True, ""

    def book(self, prospect_id: str, slot_start: str) -> dict:
        ok, why = self.qualified(prospect_id)
        if not ok:
            raise BookingRefused(why)
        prop = self.db.one("SELECT meeting_id, created_at FROM op_meetings WHERE prospect_id=? AND slot_start=? AND status='proposed'", (prospect_id, slot_start))
        if not prop:
            raise BookingRefused("slot was never proposed to this prospect")
        confirm = [r[0] for r in self.db.all("SELECT body FROM op_inbox WHERE prospect_id=? AND received_at>=?", (prospect_id, prop[1]))]
        if not any(slot_start[:16] in b for b in confirm):
            raise BookingRefused("customer has not confirmed this slot")
        try:
            self.db.execute("UPDATE op_meetings SET status='booked', updated_at=? WHERE meeting_id=?", (utcnow(), prop[0]))
        except self.db.IntegrityError:
            raise BookingRefused("slot already booked (conflict)")
        self.db.execute("UPDATE op_meetings SET status='cancelled', cancelled_by='superseded', updated_at=? WHERE prospect_id=? AND status='proposed'", (utcnow(), prospect_id))
        self.db.audit("meeting_booked", prospect_id, slot_start)
        self._changed(prop[0])
        return {"meeting_id": prop[0], "slot_start": slot_start, "status": "booked"}

    def cancel(self, meeting_id: str, by: str) -> bool:
        if by not in ("owner", "customer"):
            raise BookingRefused("only owner or customer may cancel")
        done = self.db.execute("UPDATE op_meetings SET status='cancelled', cancelled_by=?, updated_at=? WHERE meeting_id=? AND status='booked'", (by, utcnow(), meeting_id)).rowcount == 1
        if done:
            self._changed(meeting_id)
        return done

    def booked(self) -> list[dict]:
        return [dict(meeting_id=r[0], prospect_id=r[1], slot_start=r[2]) for r in self.db.all("SELECT meeting_id, prospect_id, slot_start FROM op_meetings WHERE status='booked' ORDER BY slot_start")]
