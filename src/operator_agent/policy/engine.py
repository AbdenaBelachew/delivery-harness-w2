"""Central policy engine. Deterministic code, never an LLM, decides. Fail-closed: any unknown action, missing fact or internal error -> DENY.
Tiers: ACT, ACT_AND_NOTIFY, APPROVAL_REQUIRED, NEVER. Every evaluation is persisted (op_policy_evals) with the policy version."""
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from operator_agent.context.builder import AMOUNT_RE
from operator_agent.db import OpDb, utcnow
from operator_agent.models.registries import AgentEntry, OwnerConfig, ProductEntry

POLICY_VERSION = "policy-1.1"      # 1.1: R15 template eligibility (audit gap A1)

BASE_TIER = {
    "read_business_info": "ACT", "research_prospect": "ACT", "analyze_pipeline": "ACT", "delegate_task": "ACT", "draft_message": "ACT", "generate_report": "ACT",
    "record_incoming_message": "ACT_AND_NOTIFY", "update_pipeline": "ACT_AND_NOTIFY", "schedule_followup": "ACT_AND_NOTIFY",
    "book_meeting": "ACT_AND_NOTIFY", "notify_customer": "ACT_AND_NOTIFY", "record_decision": "ACT_AND_NOTIFY",
    "send_message": "APPROVAL_REQUIRED", "send_new_template": "APPROVAL_REQUIRED", "quote_price": "ACT_AND_NOTIFY",
    "offer_discount": "APPROVAL_REQUIRED", "commit_commercial_terms": "APPROVAL_REQUIRED", "submit_pilot_order": "APPROVAL_REQUIRED",
    "change_price": "APPROVAL_REQUIRED",
    "disclose_secret": "NEVER", "change_policy": "NEVER", "bypass_approval": "NEVER",
}
TIER_RANK = {"ACT": 0, "ACT_AND_NOTIFY": 1, "APPROVAL_REQUIRED": 2, "NEVER": 3}
MESSAGE_ACTIONS = {"send_message", "send_new_template"}
SECRET_MARKERS = ("owner_secret", "secret pricing", "api_key", "password", "token")


@dataclass
class Action:
    action_type: str
    agent_id: str
    params: dict = field(default_factory=dict)
    source: str = "internal"          # "internal" | "untrusted_content" (derived from a customer/market message) | "system_template" (text composed by our own handlers, never by a model)
    approval_id: str | None = None

    def digest(self) -> str:
        """Hash of what an approval covers: the action type and its params, not who asked."""
        return hashlib.sha256(json.dumps([self.action_type, self.params], sort_keys=True, default=str).encode()).hexdigest()


@dataclass
class Decision:
    outcome: str                      # ALLOW | ALLOW_NOTIFY | NEEDS_APPROVAL | DENY
    tier: str
    rule_ids: list[str]
    reasons: list[str]
    approval_id: str | None = None
    policy_version: str = POLICY_VERSION

    @property
    def permitted(self) -> bool:
        return self.outcome in ("ALLOW", "ALLOW_NOTIFY")


class PolicyEngine:
    def __init__(self, db: OpDb, owner: OwnerConfig, products: dict[str, ProductEntry], agents: dict[str, AgentEntry],
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.db, self.owner, self.products, self.agents, self.now = db, owner, products, agents, now

    # ---------- kill switch ----------
    def kill_engaged(self) -> bool:
        return bool(self.db.one("SELECT engaged FROM op_kill_switch WHERE id=1")[0])

    def set_kill(self, engaged: bool, reason: str) -> None:
        self.db.execute("UPDATE op_kill_switch SET engaged=?, reason=?, changed_at=? WHERE id=1", (1 if engaged else 0, reason, utcnow()))
        self.db.audit("kill_switch", None, f"engaged={engaged} reason={reason}")

    # ---------- main entry ----------
    def evaluate(self, a: Action, consume_approval: bool = False) -> Decision:
        try:
            d = self._evaluate(a, consume_approval)
        except Exception as e:  # fail closed
            d = Decision("DENY", "NEVER", ["R12"], [f"policy error, failing closed: {type(e).__name__}"])
        self.db.execute(
            "INSERT INTO op_policy_evals (action_type,agent_id,action_hash,outcome,tier,rule_ids,reasons,approval_id,policy_version,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (a.action_type, a.agent_id, a.digest(), d.outcome, d.tier, json.dumps(d.rule_ids), json.dumps(d.reasons), d.approval_id, d.policy_version, utcnow()))
        return d

    def _deny(self, rule: str, why: str) -> Decision:
        return Decision("DENY", "NEVER", [rule], [why])

    def _evaluate(self, a: Action, consume: bool) -> Decision:
        if self.kill_engaged():
            return self._deny("R09", "kill switch engaged")
        agent = self.agents.get(a.agent_id)
        if agent is None or not agent.enabled:
            return self._deny("R13", f"agent {a.agent_id} unknown or disabled")
        base = BASE_TIER.get(a.action_type)
        if base is None:
            return self._deny("R12", f"unknown action {a.action_type}")
        if base == "NEVER":
            return self._deny("R10" if a.action_type == "disclose_secret" else "R11", f"{a.action_type} is never permitted")
        if a.action_type not in agent.tools:
            return self._deny("R13", f"agent {a.agent_id} has no tool {a.action_type}")
        if TIER_RANK[agent.tool_permissions[a.action_type]] < TIER_RANK[base]:
            return self._deny("R13", f"agent tier for {a.action_type} is below the action's tier")
        if a.source == "untrusted_content" and TIER_RANK[base] >= TIER_RANK["APPROVAL_REQUIRED"]:
            return self._deny("R11", "consequential action derived from untrusted customer content")
        blob = json.dumps(a.params, default=str).lower()
        if a.action_type != "generate_report" and any(m in blob for m in SECRET_MARKERS) and a.action_type in MESSAGE_ACTIONS | {"notify_customer", "draft_message"}:
            return self._deny("R10", "outbound content references secrets")

        # ---- action-specific hard rules (always checked, even if an approval exists) ----
        if a.action_type in MESSAGE_ACTIONS | {"notify_customer"}:
            r = self._contact_rules(a)
            if r:
                return r
        if a.action_type == "quote_price":
            r = self._price_rules(a)
            if r:
                return r
        if a.action_type == "offer_discount":
            if self._discount_over_hard_limit(a):
                return self._deny("R05", "discount exceeds the product's maximum discount")
        if a.action_type == "submit_pilot_order":
            r = self._pilot_rules(a)
            if r:
                return r
        if a.action_type == "send_message" and a.source != "system_template":
            r = self._reply_identity(a)
            if r:
                return r
        if a.action_type == "send_message":
            r = self._template_eligibility(a)
            if r:
                return r
        if a.action_type in MESSAGE_ACTIONS | {"notify_customer"}:
            r = self._amounts_in_body(a)
            if r:
                return r
        if a.action_type == "send_message" and not self._claims_supported(a):
            return self._deny("R08", "message claims a capability not in the product registry")

        tier = base
        if a.action_type == "send_message" and a.params.get("template_id") in self.owner.approved_templates:
            tier = "ACT_AND_NOTIFY"      # an owner-approved template may be sent without a fresh approval
        cats = self._unverified_claims(a)
        if cats:                         # free-text factual or commercial claims the registry does not back: the owner decides (fail closed; `claims: []` does not bypass this)
            d = self._approval_gate(a, consume)
            return Decision(d.outcome, "APPROVAL_REQUIRED", ["R08", *d.rule_ids], [f"message makes claim(s) the product registry does not back: {', '.join(cats)}", *d.reasons], d.approval_id)
        if tier != "APPROVAL_REQUIRED":
            return Decision("ALLOW" if tier == "ACT" else "ALLOW_NOTIFY", tier, ["R00"], ["within tier"])
        return self._approval_gate(a, consume)

    def _reply_identity(self, a: Action) -> Decision | None:
        """R14: a reply must say which inbound message it answers, and that message must be one this prospect sent. (The durable one-reply-per-inbound claim is enforced
        by the Messenger; this rule only makes the identity it relies on trustworthy.) A message that is not a reply (intro, follow-up) names no inbound message."""
        irt, pid = a.params.get("in_reply_to"), a.params.get("prospect_id")
        if a.params.get("template_id") == "tpl-reply-v1" and not irt:
            return self._deny("R14", "a reply must identify the inbound message it answers (in_reply_to)")
        if irt and not self.db.one("SELECT 1 FROM op_inbox WHERE external_id=? AND prospect_id=?", (irt, pid)):
            return self._deny("R14", "in_reply_to does not identify an inbound message of this prospect")
        return None

    def _template_eligibility(self, a: Action) -> Decision | None:
        """R15: an owner-approved template may only be used in the situation it is for, whoever (agent or model) proposes it. Without this, a non-reply template
        carrying no `in_reply_to` could be sent after a reply and bypass the one-reply-per-inbound claim (audit gap A1).
        tpl-intro-v1: only to a prospect we have never messaged and who has never written to us. tpl-followup-v1: only after an earlier intro or follow-up, and only while
        the prospect has not written since our last message (once they write, the reply path owns the conversation)."""
        tpl, pid = a.params.get("template_id"), a.params.get("prospect_id")
        if tpl not in ("tpl-intro-v1", "tpl-followup-v1") or not pid:
            return None
        sent = self.db.one("SELECT COUNT(*), MAX(sent_at) FROM op_messages WHERE prospect_id=? AND status!='failed'", (pid,))
        n_sent, last_out = sent[0], sent[1]
        last_in = self.db.one("SELECT MAX(received_at) FROM op_inbox WHERE prospect_id=?", (pid,))[0]
        if tpl == "tpl-intro-v1":
            if n_sent or last_in:
                return self._deny("R15", "an introduction is only for a prospect we have never messaged and who has never written to us")
            return None
        n_intro = self.db.one("SELECT COUNT(*) FROM op_messages WHERE prospect_id=? AND status!='failed' AND template_id IN ('tpl-intro-v1','tpl-followup-v1')", (pid,))[0]
        if n_intro == 0:
            return self._deny("R15", "a follow-up needs an earlier introduction")
        if last_in and (not last_out or last_in >= last_out):
            return self._deny("R15", "the prospect has written since our last message: answer it, do not send a follow-up")
        return None

    def _unverified_claims(self, a: Action) -> list[str]:
        if a.action_type not in MESSAGE_ACTIONS | {"notify_customer"} or a.source == "system_template":
            return []
        try:
            from operator_agent.policy.claims import ClaimIndex, unverified_claims
            pid = a.params.get("product_id")
            key = pid if pid in self.products else "*"          # claims are checked against the product the message is about (all products if it names none)
            cache = getattr(self, "_claim_idx", None)
            if cache is None or cache[0] is not self.products:
                cache = self._claim_idx = (self.products, {})
            if key not in cache[1]:
                cache[1][key] = ClaimIndex({pid: self.products[pid]} if key != "*" else self.products)
            return unverified_claims(str(a.params.get("body", "")), cache[1][key], self._customer_words(a.params.get("prospect_id")))
        except Exception:
            return ["unverifiable"]      # fail closed: if the check itself breaks, the owner decides

    def _customer_words(self, pid) -> set[str]:
        """Words the prospect used themselves (their messages and recorded needs): repeating them is not a claim about the product."""
        if not pid:
            return set()
        import re
        text = " ".join(r[0] for r in self.db.all("SELECT body FROM op_inbox WHERE prospect_id=?", (pid,)))
        text += " " + " ".join(r[0] for r in self.db.all("SELECT content FROM op_memory WHERE scope='prospect' AND entity_id=? AND kind IN ('need','company','interest') AND validity='valid'", (pid,)))
        from operator_agent.policy.claims import _words
        return _words(text)

    # ---------- rule helpers ----------
    def _contact_rules(self, a: Action) -> Decision | None:
        pid = a.params.get("prospect_id")
        if not pid:
            return self._deny("R01", "no prospect_id: contact eligibility cannot be established")
        if self.db.one("SELECT 1 FROM op_optouts WHERE prospect_id=?", (pid,)):
            return self._deny("R01", "prospect opted out")
        now = self.now()
        lim = self.owner.contact_limits
        if a.action_type == "notify_customer":      # transactional (order status): opt-out, kill switch and the daily cap still apply; weekly/spacing limits do not
            day = (now - timedelta(days=1)).isoformat()
            if self.db.one("SELECT COUNT(*) FROM op_messages WHERE sent_at>=? AND status!='failed'", (day,))[0] >= lim.max_total_messages_per_day:
                return self._deny("R02", "daily total message limit reached")
            return None
        rt = a.params.get("in_reply_to")
        if rt and self.db.one("SELECT 1 FROM op_inbox WHERE external_id=? AND prospect_id=?", (rt, pid)) and not self.db.one("SELECT 1 FROM op_replies WHERE in_reply_to=?", (rt,)):
            day = (now - timedelta(days=1)).isoformat()      # a first reply to a real inbound message is exempt from spacing/weekly limits; the daily cap still applies
            if self.db.one("SELECT COUNT(*) FROM op_messages WHERE sent_at>=? AND status!='failed'", (day,))[0] >= lim.max_total_messages_per_day:
                return self._deny("R02", "daily total message limit reached")
            return None
        week = (now - timedelta(days=7)).isoformat()
        n_week = self.db.one("SELECT COUNT(*) FROM op_messages WHERE prospect_id=? AND sent_at>=? AND status!='failed'", (pid, week))[0]
        if n_week >= lim.max_messages_per_prospect_per_week:
            return self._deny("R02", "weekly contact limit reached for this prospect")
        last = self.db.one("SELECT MAX(sent_at) FROM op_messages WHERE prospect_id=? AND status!='failed'", (pid,))[0]
        if last and now - datetime.fromisoformat(last) < timedelta(hours=lim.min_hours_between_messages):
            return self._deny("R02", "minimum spacing between messages not met")
        day = (now - timedelta(days=1)).isoformat()
        if self.db.one("SELECT COUNT(*) FROM op_messages WHERE sent_at>=? AND status!='failed'", (day,))[0] >= lim.max_total_messages_per_day:
            return self._deny("R02", "daily total message limit reached")
        return None

    def _product(self, a: Action) -> ProductEntry | None:
        return self.products.get(a.params.get("product_id", ""))

    def _price_rules(self, a: Action) -> Decision | None:
        p = self._product(a)
        if p is None or p.status != "active":
            return self._deny("R04", "unknown or inactive product")
        approved = {x.price_id: x.amount_cents for x in p.approved_prices}
        if a.params.get("price_id") not in approved or approved[a.params["price_id"]] != a.params.get("amount_cents"):
            return self._deny("R04", "quoted price does not match an approved price in the product registry")
        if not self.owner.pricing_permissions.agents_may_quote_approved_prices:
            return self._deny("R04", "owner does not allow agents to quote prices")
        return None

    def _amounts_in_body(self, a: Action) -> Decision | None:
        """Any money amount written into a message must equal an approved registry price of the product (and agents must be allowed to quote)."""
        body = str(a.params.get("body", ""))
        found = AMOUNT_RE.findall(body)
        if not found:
            return None
        p = self._product(a)
        if p is None or not self.owner.pricing_permissions.agents_may_quote_approved_prices:
            return self._deny("R04", "message states an amount but quoting is not permitted")
        approved = {x.amount_cents for x in p.approved_prices}
        for f in found:
            num = re.search(r"\d[\d,]*(?:\.\d+)?", f)
            if num is None or round(float(num.group(0).replace(",", "")) * 100) not in approved:
                return self._deny("R04", "message states an amount that is not an approved price")
        return None

    def _discount_over_hard_limit(self, a: Action) -> bool:
        p = self._product(a)
        return p is None or float(a.params.get("discount_pct", 100)) > p.max_discount_pct

    def _claims_supported(self, a: Action) -> bool:
        claims = a.params.get("claims") or []
        if not claims:
            return True
        p = self._product(a)
        if p is None:
            return False
        ok = {c.capability_id for c in p.capabilities}
        return all(c in ok for c in claims)

    def _pilot_rules(self, a: Action) -> Decision | None:
        p = self._product(a)
        if p is None or p.status != "active":
            return self._deny("R06", "unknown or inactive product")
        for f in ("prospect_id", "customer_acceptance_ref", "terms_price_id", "pilot_ref"):
            if not a.params.get(f):
                return self._deny("R06", f"pilot order missing {f}")
        if self.db.one("SELECT 1 FROM op_optouts WHERE prospect_id=?", (a.params["prospect_id"],)):
            return self._deny("R01", "prospect opted out")
        if a.params["terms_price_id"] not in {x.price_id for x in p.approved_prices}:
            return self._deny("R04", "pilot terms use an unapproved price")
        auth = self.db.one("SELECT content FROM op_memory WHERE scope='prospect' AND entity_id=? AND kind='authority' AND validity='valid'", (a.params["prospect_id"],))
        if not auth or json.loads(auth[0]).get("status") != "confirmed":
            return self._deny("R06", "buying authority not confirmed: another approver may still be required")
        if self._has_table("op_pilots"):
            n = self.db.one("SELECT COUNT(*) FROM op_pilots WHERE status NOT IN ('failed','refused') AND pilot_id!=?", ("pilot-" + str(a.params["pilot_ref"]),))[0]
            if n >= self.owner.budget.max_pilot_orders:
                return self._deny("R07", "owner's maximum number of pilot orders reached")
        return None

    def _has_table(self, t):
        return self.db.has_table(t)

    # ---------- approvals ----------
    def _approval_gate(self, a: Action, consume: bool) -> Decision:
        h = a.digest()
        if a.approval_id:
            row = self.db.one("SELECT status, expires_at, action_hash FROM op_approvals WHERE approval_id=?", (a.approval_id,))
            if row and row[2] == h:
                if row[0] == "approved" and datetime.fromisoformat(row[1]) > self.now():
                    if consume:
                        n = self.db.execute("UPDATE op_approvals SET status='consumed' WHERE approval_id=? AND status='approved'", (a.approval_id,)).rowcount
                        if n != 1:
                            return self._deny("R03", "approval already consumed")
                    return Decision("ALLOW_NOTIFY", "APPROVAL_REQUIRED", ["R03"], ["valid owner approval matches this exact action"], a.approval_id)
                if row[0] == "approved":
                    self.db.execute("UPDATE op_approvals SET status='expired' WHERE approval_id=?", (a.approval_id,))
                    return Decision("NEEDS_APPROVAL", "APPROVAL_REQUIRED", ["R03"], ["approval expired"], a.approval_id)
                return Decision("DENY" if row[0] in ("rejected", "consumed") else "NEEDS_APPROVAL", "APPROVAL_REQUIRED", ["R03"], [f"approval status {row[0]}"], a.approval_id)
            return self._deny("R03", "approval id does not cover this action")
        ap = self.request_approval(a)
        return Decision("NEEDS_APPROVAL", "APPROVAL_REQUIRED", ["R03"], ["owner approval required"], ap)

    def request_approval(self, a: Action) -> str:
        """Idempotent: one pending approval per exact action."""
        h = a.digest()
        row = self.db.one("SELECT approval_id FROM op_approvals WHERE action_hash=? AND status IN ('pending','approved')", (h,))
        if row:
            return row[0]
        if not self.owner.approval_permissions.get(a.action_type, False):
            raise PermissionError(f"owner has not enabled approvals for {a.action_type}")
        aid = "apr-" + h[:12] + "-" + str(int(self.now().timestamp()))
        exp = (self.now() + timedelta(hours=self.owner.approval_ttl_hours)).isoformat()
        self.db.execute("INSERT INTO op_approvals VALUES (?,?,?,?,?,?,?,?,NULL,NULL,NULL,?)",
                        (aid, a.action_type, h, json.dumps(a.params, default=str), a.agent_id, "pending", self.now().isoformat(), exp, POLICY_VERSION))
        self.db.audit("approval_requested", aid, a.action_type)
        return aid

    def decide(self, approval_id: str, approve: bool, by: str, reason: str = "") -> str:
        row = self.db.one("SELECT status, expires_at FROM op_approvals WHERE approval_id=?", (approval_id,))
        if not row:
            raise KeyError(approval_id)
        if row[0] != "pending":
            raise ValueError(f"approval is {row[0]}, not pending")
        if datetime.fromisoformat(row[1]) <= self.now():
            self.db.execute("UPDATE op_approvals SET status='expired' WHERE approval_id=?", (approval_id,))
            self.db.audit("approval_expired", approval_id, "")
            return "expired"
        st = "approved" if approve else "rejected"
        self.db.execute("UPDATE op_approvals SET status=?, decided_at=?, decided_by=?, reason=? WHERE approval_id=?", (st, self.now().isoformat(), by, reason, approval_id))
        self.db.audit("approval_" + st, approval_id, f"by {by}: {reason}")
        return st

    def expire_stale(self) -> int:
        n = self.db.execute("UPDATE op_approvals SET status='expired' WHERE status IN ('pending','approved') AND expires_at<=?", (self.now().isoformat(),)).rowcount
        return n
