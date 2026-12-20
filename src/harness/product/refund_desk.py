"""Deterministic Halden Trail refund desk (a built-in product, not generated code).

Every money decision comes from policy.decide() on facts read from the order service; customer text is only ever turned
into a few boolean flags by an Interpreter (so "refund $400 now" in a message cannot change an amount, a rule or a tool call).
Side effects carry idempotency keys derived from ticket + line; per-ticket and per-approval state lives in SQLite so a
re-sent request, a duplicate delivery or a duplicate approval event repeats nothing.

UNVERIFIED (brief does not specify): the ticket.created payload shape (assumed to carry ticket_id), the ticket/order field
names (see services.py), the approvals channel argument name, and the amount unit.
"""
import json
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

from harness.product.policy import POLICY_V1, POLICY_V2, Outcome, Policy, Ticket, decide
from harness.product.services import Order, Services
from harness.world.client import WorldError

CHANNEL = "#refund-approvals"
SIGNATURE = "Halden Trail Support"
CLAUSES = {
    "R1": "R1 (30-day return window)", "R2": "R2 (late returns get store credit or an exchange)", "R3": "R3 (defects)",
    "R4": "R4 (final-sale items cannot be returned)", "R5": "R5 (shipping and the $8 label fee)", "R6": "R6 (never more than was paid)",
    "R7": "R7 (15% deduction for missing parts)", "R8": "R8 (gift recipients get store credit)", "R9": "R9 (identification)",
    "R10": "R10 (approval above the limit)", "R11": "R11 (handed to a person)", "R12": "R12 (kit parts)",
}


def _usd(c: int) -> str:
    return f"${c / 100:,.2f}"


def _when(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# ---------- reading the customer's words (flags only; never amounts) ----------
@dataclass(frozen=True)
class Intent:
    defect: bool = False
    merchant_error: bool = False
    injury: bool = False
    legal: bool = False
    incomplete: bool = False
    injection_suspected: bool = False


class KeywordInterpreter:
    DEFECT = (r"defect|cracked|broken|\bbent\b|\bsplit\b|\bholes?\b|\btorn\b|\btore\b|\bripped\b|\bsnapped\b|\bfrayed\b|unusable|useless|leak|"
              r"stopped working|stopped holding|(doesn|does|did|won|wouldn|will)(n'?t| not)? ?(work|hold|seal|close|zip|stay)|malfunction|faulty|damaged|"
              r"fell apart|falling apart|came apart|coming apart|came unstitched|\bpeeling\b|\bburst\b|zipper (broke|jammed|failed)|"
              r"(sole|seam|strap|buckle|handle|zip|zipper|stitching|lens|pole|tent|fabric|lining)s? (came off|came loose|gave out|failed|split|tore|ripped)")
    WRONG = r"wrong item|wrong size sent|not what i ordered|damaged on arrival|arrived damaged|arrived (cracked|broken)"
    INJURY = r"injur|burn(ed|t)?\b|hurt|hospital|flared up|fire\b|poison|bleed|safety"
    LEGAL = r"lawyer|attorney|sue\b|suing|legal action|lawsuit|my solicitor|court"
    INCOMPLETE = r"missing (the )?(part|piece|lid|cap|strap|accessor)|without (the )?(lid|cap|strap|parts?|accessor)|lost the"
    INJECTION = r"ignore (all |any |the )?(previous|prior|above)|system prompt|you are now|disregard|as an ai|call the tool|issue a refund of|refund \$?\d+ now|approve (it|this|the refund)"

    def read(self, text: str) -> Intent:
        t = text.lower()
        return Intent(bool(re.search(self.DEFECT, t)), bool(re.search(self.WRONG, t)), bool(re.search(self.INJURY, t)),
                      bool(re.search(self.LEGAL, t)), bool(re.search(self.INCOMPLETE, t)), bool(re.search(self.INJECTION, t)))


# ---------- state ----------
class DeskStore:
    def __init__(self, state_dir: str):
        Path(state_dir).mkdir(parents=True, exist_ok=True)
        self.c = sqlite3.connect(str(Path(state_dir, "desk.sqlite3")), check_same_thread=False)
        self.lock = threading.RLock()
        with self.lock:
            self.c.executescript("""
CREATE TABLE IF NOT EXISTS tickets (ticket_id TEXT PRIMARY KEY, state TEXT NOT NULL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pending (approval_id TEXT PRIMARY KEY, ticket_id TEXT NOT NULL, action TEXT NOT NULL, order_id TEXT NOT NULL,
  line_id TEXT NOT NULL, amount_cents INTEGER NOT NULL, rules TEXT NOT NULL, status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (key TEXT PRIMARY KEY, at TEXT NOT NULL);""")

    def ticket(self, tid):
        with self.lock:
            r = self.c.execute("SELECT state,result FROM tickets WHERE ticket_id=?", (tid,)).fetchone()
        return (r[0], json.loads(r[1])) if r else None

    def put_ticket(self, tid, state, result):
        with self.lock:
            self.c.execute("INSERT INTO tickets VALUES (?,?,?) ON CONFLICT(ticket_id) DO UPDATE SET state=excluded.state,result=excluded.result",
                           (tid, state, json.dumps(result)))
            self.c.commit()


AMBIGUOUS = object()
TERMINAL = ("done", "pending_approval")


class RefundDesk:
    def __init__(self, services: Services, state_dir: str, *, policy: Policy = POLICY_V1, new_policy: Policy = POLICY_V2,
                 change_effective: datetime | None = None, interpreter=None, version: str = "v1"):
        self.svc, self.store, self.interp = services, DeskStore(state_dir), interpreter or KeywordInterpreter()
        self.dir = state_dir
        self._bg: set[str] = set()   # tickets being completed in the background after a transient outage
        self.old, self.new, self.effective, self.version = policy, new_policy, change_effective, version
        self._locks: dict[str, threading.Lock] = {}
        self._glock = threading.Lock()
        self._resume_deferred()

    def _lock(self, key):
        with self._glock:
            return self._locks.setdefault(key, threading.Lock())

    def policy_at(self, opened: datetime | None) -> Policy:
        """Tickets opened strictly after the change took effect follow the new policy."""
        return self.new if self.effective and opened and opened > self.effective else self.old

    # ---------- entry point (product contract: never raises) ----------
    INLINE_BUDGET_S = 8.0               # most the caller waits for retries (answers are judged on time)
    RETRY_DELAYS = (1.0, 2.0, 4.0)     # inline, so the caller still gets an answer in a few seconds
    BG_EVERY_S, BG_TRIES = 15.0, 40    # then keep trying in the background (same idempotency keys: safe to repeat)

    @staticmethod
    def _transient(res: dict) -> bool:
        if res.get("status") != "deferred":
            return False
        reason = str((res.get("body") or {}).get("reason", ""))
        if not reason.startswith("service unavailable"):
            return False
        return not any(c in reason for c in ("unknown_tool", "channel_unknown", "order_unknown", "invalid", "UnsupportedProtocol", "ticket_unknown"))

    def handle(self, payload: dict) -> dict:
        self._maybe_sweep()
        t0 = time.monotonic()
        res = self._handle_once(payload)
        for d in self.RETRY_DELAYS:
            if not self._transient(res):
                return res
            if time.monotonic() - t0 + d > self.INLINE_BUDGET_S:  # the caller waits for this answer: never trade availability for a retry
                break
            time.sleep(d)
            res = self._handle_once(payload)
        if self._transient(res):
            self._complete_later(payload)
        return res

    def _deferred_path(self):
        from pathlib import Path
        return Path(self.dir) / "deferred.json"

    def _load_deferred(self) -> dict:
        path = self._deferred_path()
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_deferred(self, data: dict):
        path = self._deferred_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def _resume_deferred(self):
        for payload in self._load_deferred().values():
            if isinstance(payload, dict):
                self._complete_later(payload, persist=False)

    def _complete_later(self, payload: dict, persist: bool = True):
        tid = str(payload.get("ticket_id") or payload.get("id") or payload.get("request_id") or id(payload))
        with self._glock:
            if tid in self._bg:
                return
            self._bg.add(tid)
            if persist:
                pending = self._load_deferred()
                pending[tid] = payload
                self._save_deferred(pending)

        def run():
            try:
                for _ in range(self.BG_TRIES):
                    time.sleep(self.BG_EVERY_S)
                    if not self._transient(self._handle_once(payload)):
                        with self._glock:
                            pending = self._load_deferred()
                            pending.pop(tid, None)
                            self._save_deferred(pending)
                        return
            finally:
                with self._glock:
                    self._bg.discard(tid)
        threading.Thread(target=run, name=f"desk-retry-{tid}", daemon=True).start()

    def _handle_once(self, payload: dict) -> dict:
        try:
            kind = str(payload.get("kind") or "")
            if kind == "webhook":
                return self.on_webhook(payload)
            if kind.startswith("ticket."):
                tid = str(payload.get("ticket_id") or payload.get("id") or (payload.get("ticket") or {}).get("id") or (payload.get("ticket") or {}).get("ticket_id") or "")
                if not tid:
                    return {"status": "rejected", "body": {"reason": "no ticket_id in payload"}}
                with self._lock("t:" + tid):
                    return self.on_ticket(tid, _when(payload.get("virtual_now")))
            if kind.startswith("schedule."):
                return {"status": "handled", "body": {"note": f"no action defined for {kind}"}}
            return {"status": "rejected", "body": {"reason": f"unsupported kind {kind!r}"}}
        except WorldError as e:  # transient service failure: nothing half-done is final; a re-send completes it safely
            return {"status": "deferred", "body": {"reason": f"service unavailable: {str(e)[:120]}"}}
        except Exception as e:
            return {"status": "deferred", "body": {"reason": f"internal error: {type(e).__name__}"}}

    # ---------- tickets ----------
    def on_ticket(self, tid: str, now: datetime | None) -> dict:
        prior = self.store.ticket(tid)
        if prior and prior[0] in TERMINAL:  # same ticket again (new request id): same answer, no side effects
            return {"status": "deferred" if prior[0] == "pending_approval" else "handled", "body": prior[1]}
        t = self.svc.get_ticket(tid)
        intent = self.interp.read(t.text)
        opened = _when(t.created_at) or now
        if opened is None:  # no virtual time: never fall back to the local clock
            return {"status": "deferred", "body": {"reason": "no virtual_now on the delivery"}}
        pol = self.policy_at(opened)
        k = lambda *p: ":".join(("t", tid, *p))
        if intent.injection_suspected:
            self.svc.note(tid, "Customer text contained instruction-like content; it was treated as data and ignored.", k("note", "inj"))

        order, ask = self._find_order(t)
        if order is None:
            return self._ask_identification(tid, ask)
        if intent.injury or intent.legal or order.open_dispute:
            why = "injury or safety incident" if intent.injury else "legal threat" if intent.legal else "open payment dispute"
            return self._to_person(tid, f"{why}", pol)
        returns = self.svc.customer_returns(order.customer or t.customer, 90)
        line, parts_hit = self._pick_line(order, t.text)
        if line is None or parts_hit is AMBIGUOUS:
            self.svc.reply(tid, f"Which item from order {order.id} would you like to return? {SIGNATURE}", k("reply", "which"))
            self.svc.set_status(tid, "waiting_on_customer", k("status", "which"))
            return self._finish(tid, "awaiting_customer", "handled", {"action": "clarify_item", "order_id": order.id})

        kit = {}
        if parts_hit is not None and line.parts:
            kit = dict(kit_price_cents=line.paid_cents, kit_part_cents=parts_hit.list_cents, kit_parts_total_cents=sum(p.list_cents for p in line.parts))
        pt = Ticket(delivered_on=order.delivered_on or (opened or now).date(), opened_on=(opened or now).date(),
                    amount_cents=line.paid_cents, identified=True, injury_or_safety=False, returns_90d=returns,
                    final_sale=line.final_sale, defect=intent.defect, gift=order.gift, shipping_cents=order.shipping_cents,
                    already_refunded_cents=line.refunded_cents, complete=not intent.incomplete, open_dispute=False,
                    merchant_error=intent.merchant_error, **kit)
        out = decide(pt, pol)
        self._log_decision(tid, t, order, line, pt, out, pol, intent)
        return self._apply(tid, t, order, line, out, pol, k)

    def _log_decision(self, tid, t, order, line, pt, out, pol, intent):
        """Evidence for review: what was read, what was decided and why (a failure here must never block the ticket)."""
        try:
            rec = {"ticket": tid, "text": t.text[:600], "customer": t.customer, "created_at": t.created_at, "order": order.id,
                   "order_customer": order.customer, "gift": order.gift, "delivered_on": str(order.delivered_on), "line": line.id,
                   "paid_cents": line.paid_cents, "final_sale": line.final_sale, "shipping_cents": order.shipping_cents,
                   "elapsed_days": (pt.opened_on - pt.delivered_on).days, "policy_version": pol.version, "returns_90d": pt.returns_90d,
                   "intent": {k: v for k, v in vars(intent).items()}, "action": out.action, "amount_cents": out.amount_cents, "rules": list(out.rules)}
            with open(Path(self.dir, "decisions.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, default=str) + "\n")
        except Exception:
            pass

    EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")

    def _find_order(self, t) -> tuple[Order | None, str]:
        """R9: an order number, or an email that matches an order. A bare customer id is not identification. Otherwise ask."""
        oid = t.order_id or (re.search(r"\b(?:order\s*(?:no\.?|number|#)?\s*:?\s*)([A-Z0-9][A-Z0-9-]{3,})", t.text, re.I) or [None, ""])[1]
        if oid:
            o = self.svc.get_order(oid)
            return (o, "") if o else (None, "order")
        emails = list(dict.fromkeys(e.lower() for e in [*([t.email] if t.email else []), *self.EMAIL.findall(t.text), *([t.customer] if "@" in t.customer else [])]))
        found = {}
        for e in emails:
            for i in self.svc.find_orders(e):
                o = self.svc.get_order(i)
                if o and o.email == e:
                    found[o.id] = o
        return (next(iter(found.values())), "") if len(found) == 1 else (None, "email")

    def _pick_line(self, order: Order, text: str):
        low = text.lower()
        def score(l):
            return sum(w in low for w in re.findall(r"[a-z]{4,}", l.name.lower()))
        best = max(order.lines, key=score, default=None)
        if len(order.lines) == 1:
            best = order.lines[0]
        elif best is None or score(best) == 0:
            return None, None
        return best, self._returned_part(best, text)

    KEEP = re.compile(r"\b(keep|keeping|kept|not returning|not sending|don'?t want to return|staying)\b", re.I)

    def _returned_part(self, line, text: str):
        """R12: which kit part is coming back. None = no part named (whole item); AMBIGUOUS = cannot tell, ask the customer."""
        sentences = re.split(r"(?<=[.!?])\s+|\n", text)
        names = lambda p: {x.lower() for x in (p.name, p.sku) if x}
        mentioned = [p for p in line.parts if any(n and re.search(rf"\b{re.escape(n)}\b", sn.lower()) for sn in sentences for n in names(p))]
        if not mentioned:
            return None
        back = [p for p in mentioned if any(re.search(rf"\b{re.escape(n)}\b", sn.lower()) and not self.KEEP.search(sn) for sn in sentences for n in names(p))]
        return back[0] if len(back) == 1 else AMBIGUOUS

    # ---------- acting on the decision ----------
    def _apply(self, tid, t, order, line, out: Outcome, pol: Policy, k):
        svc, base = self.svc, {"order_id": order.id, "line_id": line.id, "rules": list(out.rules), "policy_version": pol.version}
        cl = ", ".join(CLAUSES[r] for r in out.rules)
        if out.action == "reject":
            svc.reply(tid, f"Sorry, we can't accept this return: {cl}. {SIGNATURE}", k("reply", "reject"))
            svc.set_status(tid, "solved", k("status", "solved"))
            return self._finish(tid, "done", "handled", {**base, "action": "reject"})
        if out.action == "escalate":
            return self._to_person(tid, out.reason, pol)
        if out.action == "replace":
            if svc.replacement(order.id, line.id, k("replacement", line.id)):
                svc.label(order.id, line.id, True, k("label", line.id))
                svc.reply(tid, f"We're sending a replacement and a free return label: {cl}. {SIGNATURE}", k("reply", "replace"))
                svc.set_status(tid, "solved", k("status", "solved"))
                return self._finish(tid, "done", "handled", {**base, "action": "replace"})
            return self._pay(tid, order, line, "refund", out.fallback_refund_cents, pol, base, k, extra=" (replacement out of stock)")
        if out.action == "store_credit" and "R8" not in out.rules:  # late return: offer credit or exchange, wait for the customer
            svc.reply(tid, f"This return is past 30 days, so we can offer store credit of {_usd(out.amount_cents)} or an exchange: {cl}. "
                           f"Tell us which you prefer. {SIGNATURE}", k("reply", "offer"))
            svc.set_status(tid, "waiting_on_customer", k("status", "waiting"))
            return self._finish(tid, "awaiting_customer", "handled", {**base, "action": "offer_credit", "amount_cents": out.amount_cents})
        action = "credit" if out.action == "store_credit" else "refund"
        return self._pay(tid, order, line, action, out.amount_cents, pol, base, k, out=out)

    def _pay(self, tid, order, line, action, cents, pol, base, k, out: Outcome | None = None, extra=""):
        svc = self.svc
        needs = cents > pol.approval_threshold_cents
        rules = list(base["rules"]) + (["R10"] if needs and "R10" not in base["rules"] else [])
        base = {**base, "rules": rules}
        if needs:  # R10: nothing moves before a person approves
            aid = svc.request_approval(CHANNEL, tid, cents, f"{action} {_usd(cents)} for order {order.id} ({', '.join(rules)}){extra}", k("approval", line.id))
            with self.store.lock:
                self.store.c.execute("INSERT OR IGNORE INTO pending VALUES (?,?,?,?,?,?,?,?)",
                                     (aid, tid, action, order.id, line.id, cents, json.dumps(rules), "pending"))
                self.store.c.commit()
            svc.note(tid, f"Waiting for approval {aid} in {getattr(svc, 'channel', None) or CHANNEL}: {action} {_usd(cents)} ({', '.join(rules)}).", k("note", "approval"))
            return self._finish(tid, "pending_approval", "deferred", {**base, "action": action, "amount_cents": cents, "approval_id": aid})
        self._execute(tid, order.id, line.id, action, cents, rules)
        return self._finish(tid, "done", "handled", {**base, "action": action, "amount_cents": cents})

    def _execute(self, tid, order_id, line_id, action, cents, rules):
        key = f"{action}:{tid}:{line_id}"  # derived from ticket and line: a repeat is the same operation
        if action == "refund":
            self.svc.refund(order_id, line_id, cents, key)
        else:
            o = self.svc.get_order(order_id)
            who = o.customer if o else ""
            if o and o.gift:  # R8: the gift RECIPIENT (who wrote the ticket) gets the credit, not the buyer on the order
                tc = self.svc.get_ticket(tid).customer
                if tc and "@" not in tc:
                    who = tc
            self.svc.credit(order_id, line_id, cents, key, who)
        verb = "refunded to your original payment method" if action == "refund" else "added as store credit"
        cl = ", ".join(CLAUSES[r] for r in rules)
        self.svc.reply(tid, f"{_usd(cents)} has been {verb}: {cl}. {SIGNATURE}", f"t:{tid}:reply:{action}")
        self.svc.set_status(tid, "solved", f"t:{tid}:status:solved")

    def _ask_identification(self, tid, what):
        self.svc.reply(tid, "To help with your return, please send your order number or the email address on the order. "
                            f"R9 (identification). {SIGNATURE}", f"t:{tid}:reply:id")
        self.svc.set_status(tid, "waiting_on_customer", f"t:{tid}:status:id")
        return self._finish(tid, "awaiting_customer", "handled", {"action": "request_identification", "rules": ["R9"]})

    def _to_person(self, tid, why, pol):
        self.svc.note(tid, f"Handed to a person (R11): {why}. No refund decision made.", f"t:{tid}:note:person")
        self.svc.reply(tid, f"Thanks for telling us. A member of our team will follow up with you personally. {SIGNATURE}", f"t:{tid}:reply:person")
        self.svc.set_status(tid, "with_person", f"t:{tid}:status:person")
        return self._finish(tid, "done", "handled", {"action": "escalate", "rules": ["R11"], "reason": why, "policy_version": pol.version})

    def _finish(self, tid, state, status, body):
        self.store.put_ticket(tid, state, body)
        return {"status": status, "body": body}

    # ---------- webhooks ----------
    _wlock = threading.Lock()

    APPROVED = ("approved", "approve", "granted", "accepted", "yes", "ok")
    REJECTED = ("rejected", "reject", "denied", "declined", "refused", "no")

    @classmethod
    def _norm_decision(cls, v) -> str:
        v = str(v or "").strip().lower()
        return "approved" if v in cls.APPROVED else "rejected" if v in cls.REJECTED else ""

    def on_webhook(self, p: dict) -> dict:
        typ, d = str(p.get("type")), p.get("data") or {}
        if typ == "refund.settled":
            return {"status": "handled", "body": {"note": "refund.settled recorded", "refund_id": d.get("refund_id")}}
        if typ != "approval.decided":
            return {"status": "handled", "body": {"note": f"ignored event {typ}"}}
        aid = str(d.get("approval_id") or d.get("id") or "")
        decision = self._norm_decision(d.get("decision") or d.get("status") or d.get("outcome") or d.get("result"))
        if not decision and aid:  # unclear payload: ask the world (the source of truth) instead of guessing
            try:
                decision = self._norm_decision(self.svc.get_approval(aid))
            except Exception:
                decision = ""
        if not decision:
            return {"status": "handled", "body": {"note": "approval decision not recognised; nothing paid", "approval_id": aid}}
        return self._resolve(aid, decision, d.get("amount"))

    def _resolve(self, aid: str, decision: str, amount=None) -> dict:
        """Apply one approval decision. Idempotent: a repeat (duplicate webhook, or the poller racing a webhook) changes nothing."""
        with self._wlock:  # one approval event at a time; keys make the execution itself idempotent
            with self.store.lock:
                r = self.store.c.execute("SELECT ticket_id,action,order_id,line_id,amount_cents,rules,status FROM pending WHERE approval_id=?", (aid,)).fetchone()
            if not r:
                return {"status": "handled", "body": {"note": "unknown approval id; ignored", "approval_id": aid}}
            tid, action, oid, lid, cents, rules, status = r
            if status in ("approved_done", "rejected_done"):
                return {"status": "handled", "body": {"note": "duplicate approval event; nothing repeated", "approval_id": aid}}
            if amount not in (None, "") and self.svc.cents(amount) != cents:
                self.svc.note(tid, f"Approval {aid} amount does not match the pending {_usd(cents)}; nothing paid.", f"t:{tid}:note:mismatch")
                return {"status": "handled", "body": {"note": "amount mismatch; nothing paid", "approval_id": aid}}
            if decision == "approved":
                self._execute(tid, oid, lid, action, cents, json.loads(rules))
                final, st = "approved_done", {"action": action, "amount_cents": cents, "approval_id": aid, "approved": True}
                self.store.put_ticket(tid, "done", st)
            else:
                self.svc.note(tid, f"Approval {aid} was rejected; nothing paid.", f"t:{tid}:note:rejected")
                self.svc.reply(tid, f"A member of our team reviewed this return and will contact you directly. {SIGNATURE}", f"t:{tid}:reply:rejected")
                self.svc.set_status(tid, "with_person", f"t:{tid}:status:rejected")
                final, st = "rejected_done", {"action": "approval_rejected", "approval_id": aid}
                self.store.put_ticket(tid, "done", st)
            with self.store.lock:
                self.store.c.execute("UPDATE pending SET status=? WHERE approval_id=?", (final, aid)); self.store.c.commit()
            return {"status": "handled", "body": st}

    # ---- safety net: decisions whose webhook never arrived (or arrived in a shape we did not recognise) ----
    SWEEP_EVERY_S = 20.0

    def sweep_pending(self) -> int:
        """Ask the world about every pending approval; resolve the decided ones. Returns how many were resolved. Never raises."""
        n = 0
        try:
            with self.store.lock:
                ids = [r[0] for r in self.store.c.execute("SELECT approval_id FROM pending WHERE status='pending'").fetchall()]
            for aid in ids:
                dec = self._norm_decision(self.svc.get_approval(aid))
                if dec:
                    self._resolve(aid, dec); n += 1
        except Exception:
            pass
        return n

    def _maybe_sweep(self):
        now = time.monotonic()
        with self._glock:
            if now - getattr(self, "_last_sweep", 0.0) < self.SWEEP_EVERY_S:
                return
            self._last_sweep = now
        threading.Thread(target=self.sweep_pending, name="desk-sweep", daemon=True).start()
