"""Durable acceptance of world webhooks delivered over the relay (Sim Hours factory contract v1, sections 4a and 9: "Reply `{}` once your app has taken it; act once per `webhook_id`").

Accepting a webhook means one row in op_operations (kind 'webhook'), unique on `webhook_id`: the insert is the deduplication, so it holds across threads, processes and restarts, with no new table.
The Operator takes no business action on a webhook, so there is nothing else to run and nothing that depends on the order they arrive in. The payload is kept as received, for audit."""
import json
from datetime import datetime, timezone


def accept_webhook(db, webhook_id: str, record: dict) -> bool:
    """True if this webhook_id is new and is now stored, False if it was already taken. Raises when it could not be stored: the caller must then not acknowledge it."""
    now = datetime.now(timezone.utc).isoformat()
    key = f"webhook:{webhook_id}"
    n = db.execute("INSERT OR IGNORE INTO op_operations (op_id, kind, idem_key, state, request, external_ref, result, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                   (key, "webhook", key, "complete", json.dumps(record, sort_keys=True, default=str), None, "{}", now, now)).rowcount
    return n == 1
