"""Translate the four Market Week delivery kinds (mail.received, chat.message, owner.changed, tick) into Operator event kinds.

The kind names come from the Week 3 brief. The PAYLOAD FIELDS are UNVERIFIED (the brief does not list them), so extraction is defensive: an event that lacks what an
Operator event needs is not dropped and not guessed at; it is reported as untranslated with a reason, and the delivery record keeps it.

LIMITATIONS (nothing here is verified against Sim Hours): the key that carries the operator token, the world tools' argument schemas, the idempotency argument name, and the event payload fields are
UNVERIFIED; the owner-change policy refresh (policy_list / policy_read) is NOT implemented; virtual-time tick handling is NOT implemented (follow-up timing still uses real time); and the Operator's own
outbound mail and calendar still use the sandbox services, not these world tools.
"""
from dataclasses import dataclass, field

ID_KEYS = ("prospect_id", "lead_id", "contact_id", "person_id")
TEXT_KEYS = ("text", "body", "message", "content")
MARKET_KINDS = ("mail.received", "chat.message", "owner.changed", "tick")


@dataclass
class Translation:
    operator_kind: str | None
    payload: dict = field(default_factory=dict)
    reason: str = ""
    needs_owner_refresh: bool = False


def _first(d: dict, keys) -> str | None:
    return next((d[k] for k in keys if isinstance(d.get(k), str) and d[k].strip()), None)


def _reply(kind: str, p: dict, event_id: str) -> Translation:
    pid, text = _first(p, ID_KEYS), _first(p, TEXT_KEYS)
    if not pid or not text:
        return Translation(None, reason=f"{kind}: needs a prospect id ({'/'.join(ID_KEYS)}) and a text ({'/'.join(TEXT_KEYS)})")
    return Translation("customer_reply", {"prospect_id": pid, "text": text, "external_id": f"market:{event_id}", "channel": kind})


def translate(kind: str, payload: dict | None, event_id: str) -> Translation:
    p = payload if isinstance(payload, dict) else {}
    if kind in ("mail.received", "chat.message"):
        return _reply(kind, p, event_id)
    if kind == "owner.changed":                           # the changed rules are read from the world (policy_list / policy_read) by the refresh step, not from this payload
        return Translation("policy_change", {"source": "market", "event_id": event_id}, needs_owner_refresh=True)
    if kind == "tick":
        return Translation("heartbeat", {"source": "market", "event_id": event_id})
    return Translation(None, reason=f"{kind}: not a Market Week kind")
