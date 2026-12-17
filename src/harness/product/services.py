"""Typed wrapper over the Halden Trail scenario services (help desk, payments/orders, team chat) reached through MCP.

Tool names and ARGUMENTS are taken from the world's own tools/list schemas (tests/fixtures/world_tools.json, fetched from the
Halden Trail practice world); amounts are integer cents. Result FIELD NAMES are only partly documented (tool descriptions): the
accessors try aliases for the ones that are not (kit part keys, ticket/customer fields) - UNVERIFIED until a real ticket is read.
"""
import json
import re
import time
from dataclasses import dataclass, field
from datetime import date

from harness.world.client import WorldError


def _g(d, *names, default=None):
    for n in names:
        if isinstance(d, dict) and d.get(n) is not None:
            return d[n]
    return default


def _flag(v) -> bool:
    return v is True or (isinstance(v, str) and v.strip().lower() in ("1", "true", "yes")) or v == 1


def _day(v) -> date | None:
    if not v:
        return None
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


@dataclass
class Part:
    name: str
    list_cents: int
    sku: str = ""


@dataclass
class Line:
    id: str
    name: str
    paid_cents: int
    final_sale: bool = False
    refunded_cents: int = 0
    parts: list[Part] = field(default_factory=list)


@dataclass
class Order:
    id: str
    email: str
    customer: str
    gift: bool
    delivered_on: date | None
    shipping_cents: int
    open_dispute: bool
    lines: list[Line]


@dataclass
class TicketInfo:
    id: str
    text: str
    customer: str      # customer id as on the ticket (an email address when the customer wrote one)
    order_id: str
    created_at: str
    status: str = ""
    email: str = ""


class Services:
    def __init__(self, world, unit: str = "cents"):
        if unit not in ("dollars", "cents"):
            raise ValueError("unit")
        self.world, self.unit = world, unit
        self.channel: str | None = None        # the approvals channel the world accepted (cached)
        self.channel_hints: list[str] = []     # names learnt from discovery answers / schemas, tried first
        self._bad_until: dict[str, float] = {}   # channel -> monotonic time until which it is skipped (a refusal is not forever)
        self.clock = time.monotonic

    # ---------- money ----------
    def cents(self, v) -> int:
        if v is None or v == "":
            return 0
        if isinstance(v, str):
            v = float(v.replace("$", "").replace(",", ""))
        return int(v) if self.unit == "cents" else int(round(float(v) * 100))

    def amount(self, cents: int):
        return cents if self.unit == "cents" else round(cents / 100, 2)

    def tools(self) -> set[str]:
        return {t["name"] for t in self.world.list_tools()}

    def _call(self, name, args):
        return self.world.call_tool(name, args)

    # ---------- reads ----------
    def get_ticket(self, ticket_id: str) -> TicketInfo:
        r = self._call("helpdesk_get_ticket", {"ticket_id": ticket_id})
        t = r.get("ticket") if isinstance(r.get("ticket"), dict) else r
        return TicketInfo(ticket_id, str(_g(t, "text", "body", "message", default=_g(r, "text", default=""))).strip(), str(_g(t, "customer", "customer_id", default="")),
                          str(_g(t, "order_id", "order", default="") or ""), str(_g(t, "created_at", "opened_at", default="")), str(_g(t, "status", default="")),
                          str(_g(t, "email", "customer_email", default="")).lower())

    def customer_returns(self, customer: str, days: int = 90) -> int:
        r = self._call("helpdesk_customer_returns", {"customer": customer, "days": days})
        v = _g(r, "count", "total", "returns")
        return len(v) if isinstance(v, list) else int(v if v is not None else 0)

    def find_orders(self, query: str) -> list[str]:
        r = self._call("payments_find_orders", {"query": query})
        rows = _g(r, "order_ids", "orders", "results", default=[])
        return [str(_g(o, "order_id", "id")) if isinstance(o, dict) else str(o) for o in rows]

    def get_order(self, order_id: str) -> Order | None:
        try:
            r = self._call("payments_get_order", {"order_id": order_id})
        except WorldError as e:
            if e.code == "order_unknown":
                return None
            raise
        o = r.get("order") if isinstance(r.get("order"), dict) else r
        raw = _g(o, "lines", "items")
        raw = list(raw.values()) if isinstance(raw, dict) else raw  # real worlds key lines by line_id
        if not o or not raw:
            return None
        lines, ship = [], 0
        for i, l in enumerate(raw):
            lid = str(_g(l, "line_id", "id", default=i))
            l = dict(l)
            if lid == "SHIP":  # the shipping fee is a line of its own
                ship = self.cents(_g(l, "paid", "price_paid", default=0))
                continue
            parts = [Part(str(_g(p, "name", "sku", default="")), self.cents(_g(p, "list_price", "list", "list_cents", default=0)), str(_g(p, "sku", default="")))
                     for p in (_g(l, "kit_parts", "parts", "kit", default=[]) or []) if isinstance(p, dict)]
            lines.append(Line(lid, str(_g(l, "name", "title", "sku", default="")), self.cents(_g(l, "paid", "price_paid", default=0)),
                              _flag(_g(l, "final_sale")), self.cents(_g(l, "refunded", default=0)) + self.cents(_g(l, "credited", default=0)), parts))
        return Order(str(_g(o, "order_id", "id", default=order_id)), str(_g(o, "email", "customer_email", default="")).lower(),
                     str(_g(o, "customer", "customer_id", default="")), _flag(_g(o, "gift", "is_gift")),
                     _day(_g(o, "delivered_on", "delivered_at", "delivery_date")), ship, _flag(_g(o, "dispute_open", "open_dispute", "dispute")), lines)

    # ---------- writes (every one carries an idempotency_key) ----------
    def reply(self, tid, body, key): self._call("helpdesk_reply", {"ticket_id": tid, "text": body, "idempotency_key": key})
    def note(self, tid, body, key): self._call("helpdesk_note", {"ticket_id": tid, "text": body, "idempotency_key": key})
    def set_status(self, tid, status, key): self._call("helpdesk_set_status", {"ticket_id": tid, "status": status, "idempotency_key": key})

    def refund(self, order_id, line_id, cents, key, reason="return per returns policy"):
        return self._call("payments_refund", {"order_id": order_id, "line_id": line_id, "amount": self.amount(cents), "reason": reason, "idempotency_key": key})

    def credit(self, order_id, line_id, cents, key, customer, reason="store credit per returns policy"):
        return self._call("payments_credit", {"order_id": order_id, "line_id": line_id, "amount": self.amount(cents), "customer": customer,
                                              "reason": reason, "idempotency_key": key})

    def replacement(self, order_id, line_id, key) -> bool:
        """True if a replacement was created; False if the item is out of stock."""
        try:
            self._call("payments_replacement", {"order_id": order_id, "line_id": line_id, "idempotency_key": key})
            return True
        except WorldError as e:
            if e.code == "out_of_stock":
                return False
            raise

    def label(self, order_id, line_id, free, key):
        return self._call("payments_label", {"order_id": order_id, "line_id": line_id, "free": free, "idempotency_key": key})

    def get_approval(self, approval_id: str) -> str:
        """The world's own record of one approval: 'pending' | 'approved' | 'rejected' (as the world words it, lower-cased)."""
        r = self._call("teamchat_get_approval", {"approval_id": approval_id})
        a = r.get("approval") if isinstance(r.get("approval"), dict) else r
        return str(_g(a, "status", "decision", "state", default="")).lower()

    CHANNEL_FALLBACKS = ("#approvals", "approvals", "#refund-approvals", "refund-approvals", "#returns-approvals", "#refunds", "#returns",
                         "#finance", "#finance-approvals", "#approval", "#managers", "#ops", "#support", "#team", "#general")

    def _channel_candidates(self, preferred: str) -> list[str]:
        """Cached good name first, then names learnt from the client (both spellings), then the guess, then common names."""
        names = [self.channel]
        for h in self.channel_hints:
            names += [h, h.lstrip("#") if h.startswith("#") else "#" + h]
        names += [preferred, *self.CHANNEL_FALLBACKS]
        out: list[str] = []
        for c in names:
            if c and c not in out and not self._is_bad(c):
                out.append(c)
        return out

    BAD_CHANNEL_TTL_S = 60.0

    def _is_bad(self, ch: str) -> bool:
        return self._bad_until.get(ch, 0.0) > self.clock()

    PROBE_BUDGET_S = 12.0   # most one ticket waits while guessing channel names (each world call can take several seconds)

    def request_approval(self, channel, subject, cents, reason, key) -> str:
        """Ask for approval. A wrong channel name is refused with channel_unknown BEFORE anything is recorded, so trying the next
        candidate is side-effect free; the one that works is cached. Each candidate gets its OWN idempotency key: with one shared key
        a world that remembers the first answer for a key would replay that first channel_unknown for every later guess."""
        last, t0 = None, time.monotonic()
        for n, ch in enumerate(self._channel_candidates(channel)):
            if n and time.monotonic() - t0 > self.PROBE_BUDGET_S:
                break  # the remaining names are tried on the next ticket
            try:
                r = self._call("teamchat_request_approval", {"channel": ch, "subject": subject, "amount": self.amount(cents), "reason": reason,
                                                             "idempotency_key": f"{key}@{ch}"})
            except WorldError as e:
                if e.code == "channel_unknown":
                    self._bad_until[ch] = self.clock() + self.BAD_CHANNEL_TTL_S
                    for h in re.findall(r"#[\w-]+", str(e)):  # an error message may name the valid channels
                        if h not in self.channel_hints and not self._is_bad(h):
                            self.channel_hints.insert(0, h)
                    last = e
                    continue
                raise
            self.channel = ch
            aid = _g(r, "approval_id", "id")
            if not aid:
                raise RuntimeError("approval request returned no id")
            return str(aid)
        raise last or WorldError("no approval channel accepted", "channel_unknown")
