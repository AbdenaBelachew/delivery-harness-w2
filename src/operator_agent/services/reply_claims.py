"""Durable reply claims: at most ONE outbound message per (inbound message, purpose).

The first claim owns the prospect, template, body and send key and is never overwritten (PRIMARY KEY (inbound_id, purpose); INSERT OR IGNORE is atomic on SQLite and
PostgreSQL). Every later attempt for the same inbound message is reconciled against the ORIGINAL body and key through ExactlyOnce, so a different model-written body,
a different delegation key, a second worker or a retry after a crash can never produce a second message. A claim is only written after policy has permitted the action:
a claim never authorises anything, and every attempt is still evaluated by the policy engine first.

Purposes: "reply" (model send_message answering an inbound message) and the handler-composed "discount_note" and "meeting_proposal" (chosen by handler code, never by a model)."""
import json

from operator_agent.db import OpDb, utcnow

PRIMARY = "reply"
SYSTEM_PURPOSES = ("discount_note", "meeting_proposal")
COLS = "inbound_id, purpose, prospect_id, template_id, send_key, body, state, message_id, created_at"


def is_inbound(db: OpDb, inbound_id: str | None, prospect_id: str) -> bool:
    return bool(inbound_id) and db.one("SELECT 1 FROM op_inbox WHERE external_id=? AND prospect_id=?", (inbound_id, prospect_id)) is not None


def get(db: OpDb, inbound_id: str, purpose: str = PRIMARY) -> dict | None:
    r = db.one(f"SELECT {COLS} FROM op_reply_claims WHERE inbound_id=? AND purpose=?", (inbound_id, purpose))
    return dict(zip(COLS.replace(" ", "").split(","), r)) if r else None


def acquire(db: OpDb, inbound_id: str, purpose: str, prospect_id: str, template_id: str, send_key: str, body: str) -> dict:
    """Insert the claim if there is none; return the OWNING claim (this attempt's or an earlier one's). Never overwrites."""
    db.execute("INSERT OR IGNORE INTO op_reply_claims (inbound_id, purpose, prospect_id, template_id, send_key, body, state, message_id, created_at) VALUES (?,?,?,?,?,?,'claimed',NULL,?)",
               (inbound_id, purpose, prospect_id, template_id, send_key, body, utcnow()))
    return get(db, inbound_id, purpose)


def mark_sent(db: OpDb, inbound_id: str, purpose: str, prospect_id: str, message_id: str) -> None:
    with db.transaction():
        db.execute("UPDATE op_reply_claims SET state='sent', message_id=? WHERE inbound_id=? AND purpose=? AND state='claimed'", (message_id, inbound_id, purpose))
        db.execute("INSERT OR IGNORE INTO op_replies VALUES (?,?,?,?)", (inbound_id, prospect_id, message_id, utcnow()))


def repair(db: OpDb, inbound_id: str, purpose: str = PRIMARY) -> str:
    """Bring a claim up to date from the operation record, WITHOUT sending anything: 'none' (no claim), 'sent', 'repaired' (the external send was complete but the claim
    was not yet marked: the crash window), or 'open' (the send is not known to be complete: intent / unknown / failed / never started)."""
    c = get(db, inbound_id, purpose)
    if c is None:
        return "none"
    if c["state"] == "sent":
        return "sent"
    op = db.one("SELECT state, result FROM op_operations WHERE idem_key=?", (c["send_key"],))
    if op and op[0] == "complete":
        try:
            mid = json.loads(op[1] or "{}").get("message_id")
        except ValueError:
            mid = None
        if mid:
            mark_sent(db, inbound_id, purpose, c["prospect_id"], mid)
            return "repaired"
    return "open"


def repair_all(db: OpDb) -> int:
    return sum(1 for (i, p) in db.all("SELECT inbound_id, purpose FROM op_reply_claims WHERE state='claimed'") if repair(db, i, p) == "repaired")


def open_claims(db: OpDb, older_than_iso: str) -> int:
    return db.one("SELECT COUNT(*) FROM op_reply_claims WHERE state='claimed' AND created_at<?", (older_than_iso,))[0]
