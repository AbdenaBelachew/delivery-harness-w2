"""Deterministic opt-out detection: runs on every inbound customer message BEFORE any agent (and any model) sees it.

A clear opt-out is recorded straight into persistent state (op_optouts, which policy rule R01 reads on every contact action), the pipeline is set to
opted_out, queued follow-ups/outreach/sales work for the prospect is cancelled, and the decision is traced. The Conversation agent is not invoked for a
confirmed opt-out, so the outcome does not depend on a model being available or classifying the message correctly.

Conservative by design: only unmistakable wording is `confirmed`. Negated ("don't stop contacting us"), questioned ("how do I unsubscribe?"), soft
("not interested right now", "maybe later") and QUALIFIED wording (a time limit "until next week", a condition "unless the price drops", a redirect "use my new address
instead", a narrower scope "stop sending the PDF", a channel switch "stop calling, email me") is `ambiguous`: nothing is recorded, the message goes to the agent as before with an `optout_signal`
hint, and the ambiguity is traced. Matching uses normalised text (case, spacing, punctuation and apostrophe variants removed)."""
import re
import unicodedata
from dataclasses import dataclass

from operator_agent.db import utcnow

SEND_OBJECTS = r"(?= (?:me|us|e ?mails?|messages?|mails?|anything|more|any|further|spam|marketing|newsletters?|offers?|promotional|notifications?|texts?|updates?|stuff)\b)"
CONTACT_VERB = rf"(?:contact(?:ing)?|e ?mail(?:ing)?|messag(?:e|ing)|writ(?:e|ing)(?: to)?|text(?:ing)?|call(?:ing)?|send(?:ing)?{SEND_OBJECTS}|bother(?:ing)?|spam(?:ming)?|communicat(?:e|ing)(?: with)?|reach(?:ing)? out(?: to)?|market(?:ing)?(?: to)?)"
PRON = r"(?:me|us|our (?:team|company|staff)|my (?:team|company))"
NEG = r"(?:do not|don't|dont|never|no more|no further|please do not|kindly do not|you must not|you may not)"

CONFIRMED = [
    ("stop_word", re.compile(r"^(?:(?:please|pls|kindly) )?(?:stop|unsubscribe|unsub|opt out|optout|remove me|remove us)(?: now| please| thanks| thank you)?$")),
    ("stop_contacting", re.compile(rf"\b(?:stop|quit|cease|halt|end)(?: all| any)?(?: further)? {CONTACT_VERB}\b(?: {PRON})?")),
    ("do_not_contact", re.compile(rf"\b{NEG}(?: ever)? {CONTACT_VERB}(?: {PRON}\b| again\b| anymore\b| any more\b| further\b)")),
    ("no_further_contact", re.compile(r"\bno (?:further|more) (?:contact|e ?mails?|messages?|communications?|calls?|outreach|follow ?ups?)\b")),
    ("never_again", re.compile(rf"\bnever {CONTACT_VERB} {PRON} again\b")),
    ("remove_from_list", re.compile(r"\b(?:remove|take|delete|drop|strike) (?:me|us|my|our)\b.{0,40}\b(?:list|lists|database|contacts|crm|distribution|records|off)\b")),
    ("leave_alone", re.compile(r"\bleave (?:me|us) alone\b")),
    ("unsubscribe", re.compile(r"\bunsubscribe(?: me| us)?\b")),
    ("opt_out", re.compile(r"\bopt(?:ing)?[ -]?(?:me |us )?out\b")),
    ("dont_want_contact", re.compile(r"\b(?:do not|don't|dont|no longer|never) (?:want|wish|need) (?:to receive |to hear |to get )?(?:any |more |further |any more )*(?:e ?mails?|messages?|calls?|contact|communications?|marketing|newsletters?|offers?|from you|to hear from you)\b")),
    ("spam_complaint", re.compile(r"\b(?:spam|junk|unsolicited|harass\w*)\b.*\b(?:stop|remove|unsubscribe)\b|\b(?:stop|remove|unsubscribe)\b.*\b(?:spam|junk|unsolicited|harass\w*)\b")),
    ("unsub_short", re.compile(r"\bunsub\b")),
    ("cease_all", re.compile(r"\bcease (?:all )?(?:contact|communications?|correspondence)\b")),
]
POLITE_REQUEST = re.compile(r"\b(?:please|pls|kindly|could you|can you|would you|will you|we want|i want|we would like|i would like|we ask|i ask)\b")     # a question mark on a polite request is still a request
QUESTION_WORDS = re.compile(r"\b(?:how (?:do|can|could|would|to)|where (?:do|can)|can (?:i|we)|could (?:i|we)|should (?:i|we)|is there|what if|if (?:i|we) (?:wanted|want)|link|button)\b")
NEGATED_STOP = re.compile(rf"\b(?:{NEG}|not|no need to|without|wouldn't|won't|please keep|keep) (?:ever )?(?:stop|cease|quit)\b")
AMBIGUOUS = [
    ("not_interested", re.compile(r"\bnot (?:really )?(?:interested|a fit|for us|right now|now)\b")),
    ("soft_decline", re.compile(r"\b(?:no thanks|no thank you|maybe later|not now|bad time|too busy|not a good time|some other time|another time)\b")),
    ("too_many_messages", re.compile(r"\b(?:too many|so many|lot of) (?:e ?mails?|messages?|calls?)\b")),
    ("stop_other_sense", re.compile(r"\bstop (?:by|in|over|there|here)\b")),
    ("scoped_stop", re.compile(r"\bstop (?:sending|e ?mailing|calling|messaging|texting|writing) (?:the|this|that|those|these|my|our|his|her|their)\b")),
]


# A confirmed-looking phrase is downgraded to AMBIGUOUS when the message qualifies it: a time limit, a condition, a redirect to another address/channel, a narrower scope,
# or an explicit request to continue. Such a message is not a permanent opt-out (and recording one would be irreversible); the Conversation agent handles it.
BENIGN_HEDGES = re.compile(r"\bif (?:at all )?(?:possible|you can|you could|you would|you don't mind|you do not mind|that is ok|that's ok|that is okay|that's okay|it is ok|it's ok)\b")
QUALIFIERS = [
    ("hold", re.compile(r"\b(?:for now|for a while|for the time being|temporar\w*|freeze|on hold|pause)\b")),
    ("temporal", re.compile(r"\b(?:until|till|this week|next week|next month|next quarter|tomorrow|tonight|weekends?|weekdays?|evenings?|mornings?|afternoons?|nights?|holidays?|vacation|"
                            r"(?:before|after|between) (?:\d|noon|lunch|midday|work|business hours|the (?:holidays?|new year|release|freeze|quarter|end|summer|weekend))|\d{1,2} ?(?:am|pm)|\d{1,2} \d{2} ?(?:am|pm))\b")),
    ("conditional", re.compile(r"\b(?:unless|if|in case|provided|as long as|only if|except|otherwise|whenever)\b")),
    ("redirect", re.compile(r"\b(?:instead|rather than|rather|(?:old|new|different|another|other|wrong|correct) (?:address|e ?mail|number|contact|channel|person)|"
                            r"(?:at|on|via|through|by) (?:this|that|my|our|the) (?:address|number|e ?mail|phone|line|channel|account|site|office)|forward(?:ed)? (?:it|them|this|everything)|"
                            r"(?:send|direct|route) (?:it|them|everything|all|this|these) to)\b")),
    ("channel_switch", re.compile(r"\b(?:and|but|just|only|please|then)\s+(?:e ?mail|call|phone|text|message|write|ring|whatsapp|use)\b|\b(?:me|us)\s+(?:e ?mail|call|phone|text|message|write|ring)\s+(?:me|us)\b")),
    ("continue", re.compile(r"\b(?:keep|continue|carry on) (?:going|contacting|e ?mailing|messaging|sending|us|me|in touch|posted|informed|reaching|calling)\b|\bplease continue\b")),
]
SCOPED_TAIL = re.compile(r"^(?:my|our|his|her|their|the|this|that|these|those|him|them|everyone|anyone|other|another)\b")


DEFINITIVE = {"no_further_contact", "never_again", "cease_all", "leave_alone", "remove_from_list", "unsubscribe", "opt_out", "dont_want_contact", "spam_complaint", "unsub_short"}


def qualifier(t: str, name: str, m) -> tuple[str, str] | None:
    text = BENIGN_HEDGES.sub(" ", t)
    for kind, rx in QUALIFIERS:
        if kind == "hold" and name in DEFINITIVE:
            continue                                   # "we decided to pause this. No further contact." is final: only a stated time limit softens a definitive phrase
        q = rx.search(text)
        if q:
            return kind, q.group(0)
    if name == "stop_contacting":
        tail = t[m.end():].strip()
        if SCOPED_TAIL.match(tail):
            return "scoped_object", tail[:30]
    return None


@dataclass(frozen=True)
class Decision:
    kind: str                    # confirmed | ambiguous | none
    pattern: str | None = None
    matched: str | None = None


def normalise(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "").lower()
    t = t.replace("\u2019", "'").replace("\u2018", "'").replace("`", "'")
    t = re.sub(r"[^a-z0-9' ]+", " ", t)                 # punctuation, emoji and symbols become spaces
    return re.sub(r"\s+", " ", t).strip()


def classify(text: str) -> Decision:
    raw_has_question = "?" in (text or "")
    t = normalise(text)
    if not t:
        return Decision("none")
    if NEGATED_STOP.search(t):
        return Decision("ambiguous", "negated_stop", NEGATED_STOP.search(t).group(0))
    for name, rx in CONFIRMED:
        m = rx.search(t)
        if not m:
            continue
        if name in ("unsubscribe", "opt_out", "remove_from_list") and (QUESTION_WORDS.search(t) or (raw_has_question and not POLITE_REQUEST.search(t))):
            return Decision("ambiguous", name + "_question", m.group(0))      # "how do I unsubscribe?" is a question, not an instruction
        if name != "stop_word":
            q = qualifier(t, name, m)
            if q:
                return Decision("ambiguous", f"qualified_{q[0]}", q[1])
        return Decision("confirmed", name, m.group(0)[:60])
    for name, rx in AMBIGUOUS:
        m = rx.search(t)
        if m:
            return Decision("ambiguous", name, m.group(0))
    return Decision("none")


class OptOutService:
    def __init__(self, db, mem, traces):
        self.db, self.mem, self.traces = db, mem, traces

    def screen(self, prospect_id: str, external_id: str | None, text: str) -> Decision:
        """Idempotent: screening the same message twice leaves one opt-out record, one audit row and one trace."""
        d = classify(text)
        if d.kind == "none":
            return d
        run_id = f"optout-{external_id or prospect_id}"
        event = "optout_detected" if d.kind == "confirmed" else "optout_ambiguous"
        if self.db.one("SELECT 1 FROM op_traces WHERE run_id=? AND event=?", (run_id, event)):
            return d                                    # this message was already screened
        if d.kind == "confirmed":
            new = self.mem.record_opt_out(prospect_id, "deterministic_detector", f"{d.pattern}: {d.matched}")
            if external_id:
                self.mem.write("prospect", prospect_id, "message", {"direction": "in", "text": text, "intent": "opt_out"}, "mail_sandbox", "customer_provided", None, slot=f"message:{external_id}")
            cancelled = self._suppress(prospect_id)
            self.traces.record(run_id, trigger_name="inbound_mail", agent_id="optout-detector", event=event, reason="clear opt-out wording; recorded without any model",
                               policy_evaluation={"rules": ["R01"], "effect": "every further contact action to this prospect is denied"},      # not a policy-engine evaluation: no "outcome"
                               execution_result={"source": "deterministic_detector", "decision": "confirmed", "pattern": d.pattern, "matched": d.matched, "external_id": external_id,
                                                 "already_recorded": not new, "agent_invoked": False, "cancelled": cancelled})
        else:
            self.traces.record(run_id, trigger_name="inbound_mail", agent_id="optout-detector", event=event, reason="possible but not unmistakable opt-out wording: nothing recorded",
                               execution_result={"source": "deterministic_detector", "decision": "ambiguous", "pattern": d.pattern, "matched": d.matched, "external_id": external_id, "agent_invoked": True})
        return d

    def _suppress(self, pid: str) -> dict:
        now = utcnow()
        self.db.execute("INSERT INTO op_pipeline VALUES (?,'opted_out',NULL,?,'optout-detector') ON CONFLICT(prospect_id) DO UPDATE SET stage='opted_out', updated_at=excluded.updated_at, updated_by=excluded.updated_by", (pid, now))
        ev = 0
        for eid, kind, payload in self.db.all("SELECT event_id, kind, payload FROM op_events WHERE status IN ('queued','processing') AND kind IN ('follow_up_due','outreach_due','sales_review')"):
            import json
            if json.loads(payload).get("prospect_id") == pid:
                ev += self.db.execute("UPDATE op_events SET status='failed', processed_at=? WHERE event_id=? AND status IN ('queued','processing')", (now, eid)).rowcount
        tasks = 0
        for tid, payload in self.db.all("SELECT task_id, payload FROM op_tasks WHERE status='queued' AND to_agent IN ('agent-outreach','agent-sales')"):
            import json
            if json.loads(payload).get("prospect_id") == pid:
                tasks += self.db.execute("UPDATE op_tasks SET status='rejected', result=?, updated_at=? WHERE task_id=? AND status='queued'", (json.dumps({"cancelled": "prospect opted out"}), now, tid)).rowcount
        return {"events": ev, "tasks": tasks}
