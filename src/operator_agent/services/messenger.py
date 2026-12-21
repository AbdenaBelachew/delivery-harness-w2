"""Outbound messaging through one path: key -> ExactlyOnce -> MailSandbox. Two agents sending the same message to the same prospect share a key, so
only one message exists. The memory copy uses a per-message slot so replays cannot duplicate it."""
import hashlib
from operator_agent.integrations.mail import MailSandbox
from operator_agent.memory.manager import MemoryManager
from operator_agent.policy.engine import Action, PolicyEngine
from operator_agent.services.exactly_once import ExactlyOnce


def send_key(prospect_id: str, template_id: str, body: str) -> str:
    return "send:" + hashlib.sha256(f"{prospect_id}|{template_id}|{body}".encode()).hexdigest()[:24]


class Messenger:
    def __init__(self, mail: MailSandbox, eo: ExactlyOnce, mem: MemoryManager, policy: PolicyEngine):
        self.mail, self.eo, self.mem, self.policy = mail, eo, mem, policy

    def send(self, prospect_id: str, template_id: str, body: str, in_reply_to: str | None = None) -> dict:
        """Raw send. Callers have ALREADY obtained a policy decision."""
        key = send_key(prospect_id, template_id, body)
        res = self.eo.run("mail_send", key, {"prospect_id": prospect_id, "template_id": template_id, "body": body},
                          lambda k: self.mail.send(prospect_id, template_id, body, k), lambda k: self.mail.lookup(k))
        if in_reply_to:
            self.mem.db.execute("INSERT OR IGNORE INTO op_replies VALUES (?,?,?,?)", (in_reply_to, prospect_id, res["message_id"], __import__("operator_agent.db", fromlist=["utcnow"]).utcnow()))
        self.mem.write("prospect", prospect_id, "message", {"direction": "out", "text": body, "template_id": template_id}, "mail_sandbox", "known_fact", slot=f"message:{res['message_id']}")
        return res

    def send_checked(self, agent_id: str, prospect_id: str, template_id: str, body: str, product_id: str | None, action_type="send_message", claims=(), in_reply_to: str | None = None) -> dict:
        d = self.policy.evaluate(Action(action_type, agent_id, {"prospect_id": prospect_id, "template_id": template_id, "product_id": product_id, "body": body, "claims": list(claims), "in_reply_to": in_reply_to}))
        if not d.permitted:
            return {"sent": False, "outcome": d.outcome, "reasons": d.reasons, "approval_id": d.approval_id}
        return {"sent": True, **self.send(prospect_id, template_id, body, in_reply_to)}
