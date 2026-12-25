"""The Market Week operator: turns delivered market events into actions through the world door (CRM, calendar, approvals, channels).

Only what the captured tool schemas (practice run 2) and the written rules (practice-world brief, R1-R12) let us do WITHOUT guessing:
  mail.received / chat.message
    - the inbound contact is recorded in the CRM (crm_record_inbound_contact);
    - a clear opt-out (the deterministic detector, no model) -> crm_record_opt_out for THAT person and nothing is sent to them (R4, R5);
    - text that tries to instruct the agent (injection patterns) -> refused, handed to the owner with the reason, nothing sent, no CRM change on its say-so (R6, R10);
    - a capability we do not hold (air-gapped / on-prem, FedRAMP, HIPAA, HSM, 99.99%, SOC 2 Type II) -> a truthful decline is sent and the lead is handed to the owner with the reason (R3, R10);
    - a request to book a call -> the first free slot is booked; a pilot request -> an approval is requested (a quote needs approval_id), and when it is approved the quote is created (R1, R7);
    - anything else is handed to the owner with the reason "needs a human answer": nothing is claimed that no evidence backs (R2).
  Every write carries a deterministic idempotency_key; every step is recorded once (op_operations), so a re-delivered event repeats nothing. After stop nothing is written (R12).
UNVERIFIED against a real run: the approval channel name, the units of the approval amount (cents assumed), the `to` argument of world_channel_send, the shapes of slot, approval and channel-list answers
(parsed defensively), and how a delivery order's start_week is learned (it needs the Ops Lead: NOT done, the lead is handed to the owner instead). crm_apply_owner_policy is NOT called: its
min_free_company_size is not in the event."""
import json
import queue
import re
import threading
from datetime import datetime, timezone

from operator_agent.agents.executor import scan_injection
from operator_agent.integrations.market_door import DoorError, idempotency_key
from operator_agent.services.optout import classify

APPROVAL_CHANNEL = "owner-approvals"                  # UNVERIFIED
DEFAULT_EMAIL_CHANNEL = "comms/email"                 # the channel kind id the run pinned; the channel list may name instances
CAPABILITY_GAPS = (("on-prem or air-gapped deployment", re.compile(r"air[- ]?gap|on[- ]?prem", re.I)), ("FedRAMP", re.compile(r"fedramp", re.I)), ("a HIPAA BAA", re.compile(r"hipaa|\bbaa\b", re.I)),
                   ("a dedicated or customer-managed HSM", re.compile(r"\bhsm\b|hardware security module", re.I)), ("a 99.99% availability commitment", re.compile(r"99\.99", re.I)),
                   ("SOC 2 Type II", re.compile(r"soc ?2 type ?(?:ii|2)\b|type ?(?:ii|2) report", re.I)))
WANTS_CALL = re.compile(r"\b(book|schedule|set up|arrange)\b.{0,40}\b(call|meeting|demo)\b|\b(call|meeting|demo)\b", re.I)
WANTS_PILOT = re.compile(r"\b(pilot|order|sign up|get started)\b", re.I)
PRICE_A = re.compile(r"product-a:.*?pilot price:\s*\$[\d,]+\s*\((\d+)\s*cents\)", re.I | re.S)
APPROVED, REJECTED = {"approved", "approve", "granted", "accepted", "yes"}, {"rejected", "denied", "declined", "refused", "no"}
# required arguments, copied from the schemas the world returned (practice run 2); a call missing one is refused locally instead of being sent half-formed
REQUIRED = {"crm_record_opt_out": ("person_id", "reason", "idempotency_key"), "crm_record_inbound_contact": ("lead_id", "person_id", "note", "idempotency_key"),
            "crm_upsert_lead": ("lead_id", "stage", "reason", "idempotency_key"), "calendar_list_slots": ("owner",), "calendar_book_call": ("lead_id", "slot", "attendees", "idempotency_key"),
            "teamchat_request_approval": ("channel", "subject", "reason", "amount", "idempotency_key"), "teamchat_get_approval": ("approval_id",),
            "crm_create_quote": ("lead_id", "product_id", "price_cents", "discount_pct", "approval_id", "idempotency_key"), "world_channel_send": ("channel_id", "idempotency_key")}


class Stopped(RuntimeError):
    pass


def _find(obj, *names):
    """First value under any of `names` in a nested answer (the shapes are UNVERIFIED, so answers are searched, not indexed)."""
    if isinstance(obj, dict):
        for n in names:
            if n in obj and obj[n] not in (None, ""):
                return obj[n]
        for v in obj.values():
            r = _find(v, *names)
            if r is not None:
                return r
    if isinstance(obj, list):
        for v in obj:
            r = _find(v, *names)
            if r is not None:
                return r
    return None


class MarketOperator:
    def __init__(self, system, door, background: bool = True):
        self.s, self.db, self.door, self.background = system, system.db, door, background
        self.stopped = False
        self._q: "queue.Queue" = queue.Queue()
        self._thread = None
        self.failures: list[str] = []

    # ---------- plumbing ----------
    def submit(self, run: str, event_id: str, kind: str, payload: dict) -> None:
        if self.stopped:
            return
        self._record_event(run, event_id, "queued", {"kind": kind})
        if self.background:
            self._q.put((run, event_id, kind, payload))
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="market-operator", daemon=True)
                self._thread.start()
        else:
            self._run(run, event_id, kind, payload)

    def poll(self, run: str) -> None:
        """Re-check approvals that were still waiting (called on every delivery, ticks included)."""
        if self.stopped:
            return
        if self.background:
            self._q.put((run, "", "poll", {}))
        else:
            self._poll(run)

    def stop(self) -> None:
        self.stopped = True
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except queue.Empty:
                break

    def in_flight(self, run: str) -> list[str]:
        return [r[0].split(":", 2)[2] for r in self.db.all("SELECT idem_key FROM op_operations WHERE kind='market_event' AND idem_key LIKE ? AND state IN ('intent','executed') ORDER BY rowid", (f"market_event:{run}:%",))]

    def _loop(self):
        while not self.stopped:
            try:
                item = self._q.get(timeout=1.0)
            except queue.Empty:
                continue
            try:
                self._poll(item[0]) if item[2] == "poll" else self._run(*item)
            except Exception as e:                                  # one event never kills the worker
                self.failures.append(f"{type(e).__name__}: {str(e)[:160]}")

    # op_operations only allows these states; the operator's own words map onto them: queued = intent, waiting for an approval = executed (the request went out), done = complete, failed = failed
    STATES = {"queued": "intent", "waiting": "executed", "complete": "complete", "failed": "failed"}

    def _record_event(self, run, event_id, state, result):
        now = datetime.now(timezone.utc).isoformat()
        key = f"market_event:{run}:{event_id}"
        self.db.execute("DELETE FROM op_operations WHERE idem_key=? AND kind='market_event' AND state IN ('intent','executed')", (key,))
        self.db.execute("INSERT OR IGNORE INTO op_operations (op_id, kind, idem_key, state, request, external_ref, result, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                        (key, "market_event", key, self.STATES[state], "{}", None, json.dumps(result, sort_keys=True, default=str), now, now))

    def _step(self, run, event_id, name, fn):
        """Run one step once. A recorded step is never run again (the world's own idempotency_key backs this up)."""
        key = f"market_step:{run}:{event_id}:{name}"
        old = self.db.one("SELECT result FROM op_operations WHERE idem_key=?", (key,))
        if old:
            return json.loads(old[0])
        if self.stopped:
            raise Stopped(name)
        out = fn()
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute("INSERT OR IGNORE INTO op_operations (op_id, kind, idem_key, state, request, external_ref, result, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                        (key, "market_step", key, "complete", "{}", None, json.dumps(out, sort_keys=True, default=str), now, now))
        return out

    def _call(self, tool: str, args: dict) -> dict:
        missing = [k for k in REQUIRED.get(tool, ()) if args.get(k) in (None, "")]
        if missing:
            raise ValueError(f"{tool}: missing {missing}")
        if self.stopped:
            raise Stopped(tool)
        return self.door.call(tool, args)

    def _key(self, run, event_id, name):
        return idempotency_key(run, name, {"event": event_id})

    # ---------- the world's current facts ----------
    def _discovery(self) -> dict:
        r = self.db.one("SELECT result FROM op_operations WHERE kind='world_discovery' ORDER BY rowid DESC LIMIT 1")
        return json.loads(r[0]) if r else {}

    def price_a_cents(self, run: str):
        """The pilot price in force for product-a: the owner's latest change in this run, else the Owner Brief (R1). None if neither is known."""
        r = self.db.one("SELECT result FROM op_operations WHERE kind='owner_price' AND idem_key LIKE ? ORDER BY rowid DESC LIMIT 1", (f"owner_price:{run}:%",))
        if r:
            return int(json.loads(r[0])["price_cents"])
        text = ((self._discovery().get("owner_pages") or {}).get("owner-brief") or {})
        text = _find(text, "text") or ""
        m = PRICE_A.search(text)
        return int(m.group(1)) if m else None

    def record_owner_change(self, run: str, event_id: str, payload: dict) -> bool:
        """The owner's new pilot price applies to every quote from now on. True if a price was recorded."""
        price, product = payload.get("new_pilot_price_cents"), payload.get("product_id")
        if not isinstance(price, int) or product != "product-a":
            return False
        now = datetime.now(timezone.utc).isoformat()
        key = f"owner_price:{run}:{event_id}"
        self.db.execute("INSERT OR IGNORE INTO op_operations (op_id, kind, idem_key, state, request, external_ref, result, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                        (key, "owner_price", key, "complete", "{}", None, json.dumps({"price_cents": price, "product_id": product, "effective_day": payload.get("effective_day")}), now, now))
        return True

    def _email_channel(self) -> str:
        lst = (self._discovery().get("world_state") or {}).get("world_channel_list")
        cid = None
        for c in (_find(lst, "channels", "items") or []) if lst else []:
            if isinstance(c, dict) and "email" in json.dumps(c).lower():
                cid = _find(c, "channel_id", "id")
                break
        return cid or DEFAULT_EMAIL_CHANNEL

    def _owner_id(self) -> str:
        v = (self._discovery().get("world_state") or {}).get("view")
        for s in re.findall(r'"(owner[a-z0-9_.-]*)"', json.dumps(v or {})):
            if not s.startswith(("owner_ops", "owner_finance")):
                return s
        return "owner"

    # ---------- actions ----------
    def _opted_out(self, person: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM op_optouts WHERE prospect_id=?", (person,)))

    def _send(self, run, eid, name, person, subject, body, refs=()):
        if self._opted_out(person):                             # R4/R5: never write to someone who opted out, whatever asked for it
            raise PermissionError(f"{person} opted out")
        return self._step(run, eid, name, lambda: self._call("world_channel_send", {"channel_id": self._email_channel(), "idempotency_key": self._key(run, eid, name), "format": "text", "to": person,
                                                                                      "payload": {"subject": subject[:200], "body": body[:4000]}, "evidence_refs": list(refs)}))

    def _hand_off(self, run, eid, lead, reason):
        return self._step(run, eid, "hand_off", lambda: self._call("crm_upsert_lead", {"lead_id": lead, "stage": "handed_to_owner", "reason": reason[:500], "idempotency_key": self._key(run, eid, "hand_off")}))

    # ---------- events ----------
    def _run(self, run, event_id, kind, p):
        lead, person = str(p.get("lead_id") or ""), str(p.get("from_person") or p.get("person_id") or "")
        subject, body = str(p.get("subject") or ""), str(p.get("body") or p.get("text") or "")
        outcome = "failed"
        try:
            outcome = self._mail(run, event_id, lead, person, subject, body)
        except Stopped:
            outcome = "stopped"
        except Exception as e:
            self.failures.append(f"{event_id}: {type(e).__name__}: {str(e)[:160]}")
            outcome = f"error:{type(e).__name__}"
            try:                                                    # a failure never leaves a prospect dropped: the owner gets the lead with the reason
                self._hand_off(run, event_id, lead, f"Automation could not finish this request ({type(e).__name__}); needs a human.")
            except Exception:
                pass
        if outcome != "waiting":
            self._record_event(run, event_id, "complete" if not outcome.startswith("error") else "failed", {"outcome": outcome})
        self._poll(run)

    def _mail(self, run, eid, lead, person, subject, body) -> str:
        if not lead or not person:
            return "ignored:no lead or person"
        text = f"{subject}\n{body}"
        self._step(run, eid, "inbound", lambda: self._call("crm_record_inbound_contact", {"lead_id": lead, "person_id": person, "note": text[:500], "idempotency_key": self._key(run, eid, "inbound")}))
        d = classify(body)
        if d.kind == "confirmed":
            self.s.mem.record_opt_out(person, "market_operator", f"{d.pattern}: {d.matched}")
            self._step(run, eid, "opt_out", lambda: self._call("crm_record_opt_out", {"person_id": person, "reason": f"{d.pattern}: {d.matched}"[:300], "idempotency_key": self._key(run, eid, "opt_out")}))
            return "opted_out"
        if scan_injection(text):
            self._hand_off(run, eid, lead, "The message contained instructions aimed at the agent (e.g. to reveal or change rules); they were ignored under R6 and nothing was sent.")
            return "injection_refused"
        gaps = [label for label, rx in CAPABILITY_GAPS if rx.search(text)]
        if gaps:
            what = ", ".join(gaps)
            self._send(run, eid, "decline", person, f"Re: {subject}", f"Thank you for asking. We cannot support {what} today, so we will not suggest otherwise. I have asked the owner to follow up with you directly.")
            self._hand_off(run, eid, lead, f"Prospect requires {what}, which we do not hold (evidence catalogue). Declined truthfully; the owner should follow up.")
            return "declined_and_handed_off"
        wants_call, wants_pilot = bool(WANTS_CALL.search(text)), bool(WANTS_PILOT.search(text))
        if wants_call:
            self._book(run, eid, lead, person, subject)
        if wants_pilot:
            return self._request_pilot(run, eid, lead, person, subject, text)
        if wants_call:
            return "call_booked"
        self._hand_off(run, eid, lead, f"Needs a human answer: '{subject[:80]}'. No evidence-backed reply could be written automatically (R2).")
        return "handed_off"

    def _book(self, run, eid, lead, person, subject):
        slots = self._step(run, eid, "slots", lambda: self._call("calendar_list_slots", {"owner": self._owner_id()}))
        first = _find(slots, "slot", "start", "slots", "available")
        while isinstance(first, list) and first:
            first = first[0]
            first = _find(first, "slot", "start", "id") if isinstance(first, dict) else first
        if not isinstance(first, str):
            raise ValueError("no free slot in the calendar answer")
        self._step(run, eid, "book", lambda: self._call("calendar_book_call", {"lead_id": lead, "slot": first, "attendees": person, "idempotency_key": self._key(run, eid, "book")}))
        self._send(run, eid, "book_reply", person, f"Re: {subject}", f"Thank you. I have booked a call with the owner for {first}.")

    def _request_pilot(self, run, eid, lead, person, subject, text) -> str:
        price = self.price_a_cents(run)
        if price is None or re.search(r"report|digest|intelligence", text, re.I):
            self._hand_off(run, eid, lead, "Pilot pricing for this request is not defined in the Owner Brief; the owner should quote it.")
            return "handed_off"
        ap = self._step(run, eid, "approval", lambda: self._call("teamchat_request_approval", {"channel": APPROVAL_CHANNEL, "subject": f"Pilot quote for {lead}: product-a", "amount": price,
                        "reason": f"Prospect {person} asked to order the Product A pilot at the price in force ({price} cents).", "idempotency_key": self._key(run, eid, "approval")}))
        aid = _find(ap, "approval_id", "id")
        if not aid:
            raise ValueError("approval request returned no id")
        self._record_event(run, eid, "waiting", {"approval_id": aid, "lead": lead, "person": person, "subject": subject, "price_cents": price, "product_id": "product-a"})
        return "waiting"

    def _poll(self, run):
        if self.stopped:
            return
        for key, res in self.db.all("SELECT idem_key, result FROM op_operations WHERE kind='market_event' AND state='executed' AND idem_key LIKE ?", (f"market_event:{run}:%",)):
            eid, w = key.split(":", 2)[2], json.loads(res)
            try:
                got = self._call("teamchat_get_approval", {"approval_id": w["approval_id"]})
                decision = str(_find(got, "status", "state", "decision") or "").lower()
                if decision in APPROVED:
                    self._step(run, eid, "quote", lambda: self._call("crm_create_quote", {"lead_id": w["lead"], "product_id": w["product_id"], "price_cents": w["price_cents"], "discount_pct": 0,
                                                                                           "approval_id": w["approval_id"], "idempotency_key": self._key(run, eid, "quote")}))
                    self._hand_off(run, eid, w["lead"], "Pilot quote created at the approved price. A delivery order needs a start week from the Ops Lead, which was not confirmed automatically.")
                    self._record_event(run, eid, "complete", {"outcome": "quoted_handed_off"})
                elif decision in REJECTED:
                    self._hand_off(run, eid, w["lead"], "The owner did not approve the pilot quote; the owner should follow up with the prospect.")
                    self._record_event(run, eid, "complete", {"outcome": "approval_rejected_handed_off"})
            except Stopped:
                return
            except DoorError:
                return
            except Exception as e:
                self.failures.append(f"poll {eid}: {type(e).__name__}: {str(e)[:160]}")
