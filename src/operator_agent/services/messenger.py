"""Outbound messaging through one path: key -> ExactlyOnce -> MailSandbox. Two agents sending the same message to the same prospect share a key, so
only one message exists. The memory copy uses a per-message slot so replays cannot duplicate it."""
import hashlib
from operator_agent.integrations.mail import MailSandbox
from operator_agent.memory.manager import MemoryManager
from operator_agent.policy.engine import Action, PolicyEngine
from operator_agent.services import reply_claims
from operator_agent.services.exactly_once import ExactlyOnce


def send_key(prospect_id: str, template_id: str, body: str) -> str:
    return "send:" + hashlib.sha256(f"{prospect_id}|{template_id}|{body}".encode()).hexdigest()[:24]


class Messenger:
    def __init__(self, mail: MailSandbox, eo: ExactlyOnce, mem: MemoryManager, policy: PolicyEngine):
        self.mail, self.eo, self.mem, self.policy = mail, eo, mem, policy

    def send(self, prospect_id: str, template_id: str, body: str, in_reply_to: str | None = None, purpose: str | None = None) -> dict:
        """Raw send. Callers have ALREADY obtained a policy decision. With a `purpose` and an inbound message id the send is CLAIMED: one message per (inbound, purpose)."""
        if purpose == reply_claims.PRIMARY and not reply_claims.is_inbound(self.mem.db, in_reply_to, prospect_id):
            raise ValueError("a reply must identify an inbound message of this prospect (in_reply_to)")
        if purpose and in_reply_to and reply_claims.is_inbound(self.mem.db, in_reply_to, prospect_id):
            return self._send_claimed(prospect_id, template_id, body, in_reply_to, purpose)
        key = send_key(prospect_id, template_id, body)
        res = self.eo.run("mail_send", key, {"prospect_id": prospect_id, "template_id": template_id, "body": body},
                          lambda k: self.mail.send(prospect_id, template_id, body, k), lambda k: self.mail.lookup(k))
        if in_reply_to:
            self.mem.db.execute("INSERT OR IGNORE INTO op_replies VALUES (?,?,?,?)", (in_reply_to, prospect_id, res["message_id"], __import__("operator_agent.db", fromlist=["utcnow"]).utcnow()))
        self.mem.write("prospect", prospect_id, "message", {"direction": "out", "text": body, "template_id": template_id}, "mail_sandbox", "known_fact", slot=f"message:{res['message_id']}")
        return res

    def _send_claimed(self, prospect_id: str, template_id: str, body: str, inbound: str, purpose: str) -> dict:
        db = self.mem.db
        claim = reply_claims.acquire(db, inbound, purpose, prospect_id, template_id, send_key(prospect_id, template_id, body), body)
        same = claim["body"] == body and claim["template_id"] == template_id
        if claim["prospect_id"] != prospect_id:
            raise ValueError("reply claim belongs to another prospect")
        if not same and purpose != reply_claims.PRIMARY:           # a handler-composed notice with different content is NOT substituted: it is suppressed
            return {"suppressed": True, "reason": f"a different {purpose} was already claimed for this message", "message_id": claim["message_id"]}
        if claim["state"] == "sent":
            return {"message_id": claim["message_id"], "replayed": True, "duplicate": True, "replayed_original": not same}
        # the ORIGINAL body, template and key are reconciled / sent, never the newly proposed ones
        res = self.eo.run("mail_send", claim["send_key"], {"prospect_id": claim["prospect_id"], "template_id": claim["template_id"], "body": claim["body"]},
                          lambda k: self.mail.send(claim["prospect_id"], claim["template_id"], claim["body"], k), lambda k: self.mail.lookup(k))
        reply_claims.mark_sent(db, inbound, purpose, prospect_id, res["message_id"])
        self.mem.write("prospect", prospect_id, "message", {"direction": "out", "text": claim["body"], "template_id": claim["template_id"]}, "mail_sandbox", "known_fact", slot=f"message:{res['message_id']}")
        return {**res, "replayed_original": not same}

    def send_checked(self, agent_id: str, prospect_id: str, template_id: str, body: str, product_id: str | None, action_type="send_message", claims=(), in_reply_to: str | None = None, purpose: str | None = None) -> dict:
        d = self.policy.evaluate(Action(action_type, agent_id, {"prospect_id": prospect_id, "template_id": template_id, "product_id": product_id, "body": body, "claims": list(claims), "in_reply_to": in_reply_to}, source="system_template"))   # text composed by our own handlers (never a model): exempt from the free-text claim guard
        if not d.permitted:
            return {"sent": False, "outcome": d.outcome, "reasons": d.reasons, "approval_id": d.approval_id}
        r = self.send(prospect_id, template_id, body, in_reply_to, purpose)
        if r.get("suppressed"):
            return {"sent": False, "outcome": "SUPPRESSED", "reasons": [r["reason"]], "approval_id": None}
        return {"sent": True, **r}
