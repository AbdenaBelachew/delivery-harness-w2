"""Read-only capture of what the Market Week world actually offers: tools/list (names and input schemas) and the Owner Brief as policy_list returns it, and each of its pages as policy_read returns it.

Why: the world tools' argument schemas and the brief's shape are UNVERIFIED (no contract JSON, no world documentation reachable). The first run records them here, durably and
redacted, so the adapters that WRITE to the world (quotes, bookings, approvals, opt-outs) can be written against evidence, not guesses.
Only reads are made. Tool input schemas are stored as returned (they hold argument NAMES such as idempotency_key, not secrets); the brief has credential-looking keys removed. Nothing is written to the world. The snapshot is stored in op_operations (kind world_discovery, no migration).
"""
import json
from datetime import datetime, timezone

from operator_agent.integrations.market_door import DoorError, MarketDoor

MAX_BYTES = 200_000
MAX_PAGES = 12
STATE_READS = ("view", "world_channel_list", "crm_list_leads", "calendar_list_bookings")     # who is in the world, which channels exist, the leads and bookings as they stand: reads only


def _redact(v):
    from operator_agent.services.market_session import redact
    return redact(v)


def _cap(v):
    raw = json.dumps(v, sort_keys=True, default=str)
    return (v, False) if len(raw) <= MAX_BYTES else ({"truncated_json_prefix": raw[:MAX_BYTES]}, True)


def capture(door: MarketDoor, db, run_id: str, reason: str) -> dict:
    """Record one snapshot (idempotent on run_id+reason; a failed one may be retried). Never raises: a failure is recorded as such."""
    key = f"world_discovery:{run_id}:{reason}"
    old = db.one("SELECT result FROM op_operations WHERE idem_key=?", (key,))
    if old and json.loads(old[0]).get("state") == "captured":
        return json.loads(old[0])
    errors, tools, brief, truncated = [], [], None, False
    try:
        tools = [{"name": x.get("name"), "description": str(x.get("description") or "")[:500], "input_schema": x.get("inputSchema") or x.get("input_schema")} for x in door.list_tools()]
    except Exception as e:
        errors.append(f"tools/list: {type(e).__name__}: {str(e)[:160]}")
    try:
        brief, truncated = _cap(_redact(door.call("policy_list", {})))
    except Exception as e:
        errors.append(f"policy_list: {type(e).__name__}: {str(e)[:160]}")
    pages = {}
    ids = [x.get("id") for x in (brief.get("pages") if isinstance(brief, dict) else None) or [] if isinstance(x, dict) and isinstance(x.get("id"), str)][:MAX_PAGES]
    for pid in ids:                                           # the brief's pages are read one by one (policy_read {page_id}); reads only
        try:
            pages[pid], cut = _cap(_redact(door.call("policy_read", {"page_id": pid})))
            truncated = truncated or cut
        except Exception as e:
            errors.append(f"policy_read {pid}: {type(e).__name__}: {str(e)[:160]}")
    world_state = {}
    for name in STATE_READS:
        try:
            world_state[name], cut = _cap(_redact(door.call(name, {})))
            truncated = truncated or cut
        except Exception as e:
            errors.append(f"{name}: {type(e).__name__}: {str(e)[:160]}")
    state = "captured" if (tools or brief is not None) else "failed"
    result = {"state": state, "reason": reason, "run_id": run_id, "tools": tools, "tool_names": sorted(t["name"] for t in tools if t.get("name")), "owner_brief": brief, "owner_pages": pages, "world_state": world_state, "owner_brief_truncated": truncated, "errors": errors}
    now = datetime.now(timezone.utc).isoformat()
    if old:
        db.execute("DELETE FROM op_operations WHERE idem_key=?", (key,))
    db.execute("INSERT INTO op_operations (op_id, kind, idem_key, state, request, external_ref, result, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
               (f"world_discovery:{key}", "world_discovery", key, "complete" if state == "captured" else "failed", json.dumps({"reason": reason, "run_id": run_id}), None, json.dumps(result, sort_keys=True, default=str), now, now))
    db.audit("world_discovery", None, f"run_id={run_id} reason={reason[:60]} state={state} tools={len(tools)} brief={'yes' if brief is not None else 'no'} errors={len(errors)}")
    return result


def latest(db) -> dict | None:
    r = db.one("SELECT result FROM op_operations WHERE kind='world_discovery' ORDER BY rowid DESC LIMIT 1")
    return json.loads(r[0]) if r else None


def summary(db) -> dict:
    x = latest(db)
    return {"state": "none"} if x is None else {"state": x["state"], "reason": x["reason"], "tools": len(x["tool_names"]), "owner_brief": x["owner_brief"] is not None, "pages": len(x.get("owner_pages") or {}), "errors": len(x["errors"])}
