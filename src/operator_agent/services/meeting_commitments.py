"""A confirmed call booking is a promise to a customer, so it is recorded as a durable commitment in the prospect's memory (the pinned `commitments` item that no context
compaction drops), not only as a row in the calendar table.

One commitment per meeting, in the slot `meeting:<meeting_id>`: booking writes it (status `booked`); cancelling a booked meeting supersedes it (status `cancelled`, the earlier
version stays in the history); a reschedule is a cancellation plus a new meeting, so the old promise reads `cancelled` and the new one `booked`. A meeting that was only proposed,
refused or superseded before it was ever booked produces nothing. Writing the same state twice changes nothing (no new version, no duplicate). `reconcile` re-derives the commitments
from the calendar, so a crash between the booking and this write, or a restart, is repaired at the next heartbeat. A prospect whose memory was forgotten is not resurrected."""
from operator_agent.memory.manager import MemoryManager


def record(db, mem: MemoryManager, meeting_id: str) -> str | None:
    r = db.one("SELECT prospect_id, slot_start, status, cancelled_by FROM op_meetings WHERE meeting_id=?", (meeting_id,))
    if not r:
        return None
    pid, slot_start, status, by = r
    if status == "booked":
        content = {"type": "call", "status": "booked", "meeting_id": meeting_id, "slot_start": slot_start, "text": f"Call booked for {slot_start} (UTC)."}
    elif status == "cancelled" and by in ("owner", "customer"):          # cancel() only ever cancels a booked meeting; 'superseded' means a proposal that was never booked
        content = {"type": "call", "status": "cancelled", "meeting_id": meeting_id, "slot_start": slot_start, "cancelled_by": by,
                   "text": f"The call that was booked for {slot_start} (UTC) was cancelled by the {by}; no call is scheduled for that time."}
    else:
        return None
    slot = f"meeting:{meeting_id}"
    if db.one("SELECT 1 FROM op_memory WHERE scope='prospect' AND entity_id=? AND kind='commitment' AND slot=? AND validity='forgotten'", (pid, slot)):
        return None                                                      # the prospect asked to be forgotten: never write it back
    return mem.write("prospect", pid, "commitment", content, f"calendar:{meeting_id}", "verified_evidence", None, slot=slot)


def reconcile(db, mem: MemoryManager) -> int:
    """Bring the commitments in line with the calendar. Returns how many were created or changed (0 when everything is already recorded)."""
    n = 0
    for (mid,) in db.all("SELECT meeting_id FROM op_meetings WHERE status='booked' OR (status='cancelled' AND cancelled_by IN ('owner','customer'))"):
        before = db.one("SELECT memory_id FROM op_memory WHERE slot=? AND kind='commitment' AND validity='valid'", (f"meeting:{mid}",))
        after = record(db, mem, mid)
        n += int(after is not None and (before is None or before[0] != after))
    return n
