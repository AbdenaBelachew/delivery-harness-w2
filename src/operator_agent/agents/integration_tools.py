"""Handlers for actions with external effects. They run only after the policy engine permitted the action (executor), and add their own validation."""
import json
import re
from operator_agent.db import utcnow
from operator_agent.integrations.calendar import BookingRefused, CalendarSandbox
from operator_agent.integrations.mail import MailSandbox
from operator_agent.memory.manager import MemoryManager
from operator_agent.scheduler.events import EventBus
from operator_agent.services.messenger import Messenger
from operator_agent.services.pilots import PilotRefused, PilotService


SALES_INTENTS = {"meeting_request", "meeting_confirmation", "discount_request", "acceptance"}


def integration_tools(db, mem: MemoryManager, products, bus: EventBus, mail: MailSandbox, cal: CalendarSandbox, messenger: Messenger, pilots: PilotService, base: dict) -> dict:
    base_record = base["record_incoming_message"]

    def send_message(agent, p, run):
        irt = p.get("in_reply_to")      # the purpose is fixed here, in code: a model cannot choose "discount_note" or "meeting_proposal"
        r = messenger.send(p["prospect_id"], p["template_id"], p["body"], irt, purpose="reply" if irt else None, agent_id=agent.agent_id, product_id=p.get("product_id"))
        if r.get("suppressed"):      # an earlier claim holds a body that current policy no longer permits (D1): nothing was sent, and the audit row and the open claim say so
            return {"message_id": None, "suppressed": True, "reason": r["reason"]}
        return {"message_id": r["message_id"], "replayed": r.get("replayed", False), "duplicate": r.get("duplicate", False), "replayed_original": r.get("replayed_original", False)}

    def notify_customer(agent, p, run):
        return send_message(agent, p, run)

    def record_incoming_message(agent, p, run):
        pid = p["prospect_id"]
        slot = f"message:{p['external_id']}" if p.get("external_id") else None
        if slot:
            mid = mem.write("prospect", pid, "message", {"direction": "in", "text": p["text"], "intent": p.get("intent")}, "mail_sandbox", "customer_provided", agent, slot=slot)
        else:
            mid = mem.append("prospect", pid, "message", {"direction": "in", "text": p["text"], "intent": p.get("intent")}, "mail_sandbox", "customer_provided", agent)
        intent = p.get("intent")
        if intent == "opt_out":
            mem.record_opt_out(pid, "customer_reply", p["text"][:80]); db.execute("INSERT INTO op_pipeline VALUES (?,'opted_out',NULL,?,?) ON CONFLICT(prospect_id) DO UPDATE SET stage='opted_out', updated_at=excluded.updated_at", (pid, utcnow(), agent.agent_id))
        elif intent == "authority_required":
            mem.write("prospect", pid, "authority", p["authority"], "customer_reply", "customer_provided", agent, slot="buying_authority")
        elif intent == "authority_confirmed":
            mem.write("prospect", pid, "authority", {"status": "confirmed", "detail": p["text"][:160], "verified": False}, "customer_reply", "customer_provided", agent, slot="buying_authority")
        if intent in SALES_INTENTS:      # hand-off: the Conversation agent only records; the Sales agent decides (event -> Lead -> Sales)
            bus.publish("sales_review", {"prospect_id": pid, "product_id": p.get("product_id"), "text": p["text"], "external_id": p.get("external_id"), "intent": intent},
                        f"sales_review:{pid}:{p.get('external_id') or mid}:{intent}")
        return {"recorded": True, "intent": intent}

    def record_decision(agent, p, run):
        """Sales decisions. `readiness` is a recorded evaluation; `commitment` records a customer's acceptance (only after readiness passed) and starts the pilot workflow."""
        pid = p["prospect_id"]
        if p["kind"] == "readiness":
            mem.write("prospect", pid, "decision", {"state": p["state"], "reasons": p.get("reasons", [])}, "sales_agent", "inference", agent, slot="readiness")
            return {"recorded": True, "state": p["state"]}
        prod = products[p["product_id"]]
        need = next((r["content"] for r in mem.read("prospect", pid, ["need"])), {})
        req = "; ".join(need.get("items", [])) or ""
        mid = mem.append("prospect", pid, "commitment", p["commitment"], "customer_reply", "customer_provided", agent)
        mem.write("prospect", pid, "agreement", {"acceptance_ref": mid, "request_text": req, "price_id": prod.approved_prices[0].price_id, "product_id": prod.product_id}, "customer_reply", "customer_provided", agent, slot="agreement")
        bus.publish("pilot_accepted", {"prospect_id": pid, "product_id": prod.product_id, "customer_acceptance_ref": mid, "terms_price_id": prod.approved_prices[0].price_id,
                                       "pilot_ref": f"{pid}-{prod.product_id}"}, f"pilot_accepted:{pid}:{prod.product_id}")
        return {"recorded": True, "commitment": mid}

    def book_meeting(agent, p, run):
        pid = p["prospect_id"]
        if p.get("slot_start"):
            try:
                return cal.book(pid, p["slot_start"])
            except BookingRefused as e:
                return {"booked": False, "refused": str(e)}
        ok, why = cal.qualified(pid)
        if not ok:
            return {"booked": False, "refused": why}
        slots = cal.propose(pid)
        s = messenger.send_checked(agent.agent_id, pid, "tpl-reply-v1", "Happy to talk. Proposed times: " + ", ".join(s[:16] for s in slots) + ". Reply with the exact time that suits you.", p.get("product_id"), in_reply_to=p.get("in_reply_to"), purpose="meeting_proposal")
        return {"proposed": slots, "message": s}

    def offer_discount(agent, p, run):
        """Runs only with a valid owner approval. Records the term as a commitment and tells the customer; the Factory contract carries no price, so the discount is a commercial note, not an order field."""
        pid = p["prospect_id"]
        mem.append("prospect", pid, "commitment", {"type": "discount", "pct": p["discount_pct"], "product_id": p["product_id"], "approved_by": "owner"}, "owner_approval", "known_fact", agent)
        return {"recorded": True, "message": messenger.send_checked(agent.agent_id, pid, "tpl-reply-v1", f"Good news: the owner approved a {p['discount_pct']}% discount on the pilot.", p["product_id"], in_reply_to=p.get("in_reply_to"), purpose="discount_note")}

    def submit_pilot_order(agent, p, run):
        try:
            return pilots.submit(p)
        except PilotRefused as e:
            return {"submitted": False, "refused": str(e)}

    def quote_price(agent, p, run):
        return {"quoted": True, "price_id": p["price_id"], "amount_cents": p["amount_cents"]}

    return {**base, "quote_price": quote_price, "send_message": send_message, "notify_customer": notify_customer, "record_incoming_message": record_incoming_message,
            "book_meeting": book_meeting, "record_decision": record_decision, "offer_discount": offer_discount, "submit_pilot_order": submit_pilot_order}
