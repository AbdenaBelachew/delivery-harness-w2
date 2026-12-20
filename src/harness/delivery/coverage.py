"""Discovery coverage matrix: what must be learned, from whom, and what has actually been established.

Pure logic, no I/O. `discover()` drives it and persists the result.

Design rules (each one answers a defect seen in the Larkspur run that asked 60 questions and learned five facts):
  * A question is focused on ONE concern and is worded the way a person would ask it. Scenario vocabulary is never
    appended to a question: personas answer the first keyword they recognise, so a vocabulary dump makes every persona
    repeat one answer to every question.
  * A question is asked of a persona at most once, and a question that is a paraphrase of one already put to that
    persona is not sent (`similar`).
  * A fact is established only by a persona reply that states a rule. A repeated reply is not new evidence.
  * An area (a concern the desk must have rules for) is resolved only by a new fact, or by an already known fact
    that is about that area. Asking an area again is allowed only while it is unresolved.
  * Nothing here knows an answer. Areas are generic support-desk concerns; the roles that are likely to know are read
    from the people the world lists.
"""
import re
from dataclasses import dataclass, field

_STOP = {"the", "a", "an", "and", "or", "to", "of", "for", "in", "on", "is", "are", "we", "you", "our", "your", "what", "when", "how",
         "do", "does", "should", "can", "any", "that", "this", "with", "it", "be", "if", "so", "us", "me", "my", "i", "there", "about"}


def stems(text: str) -> frozenset:
    return frozenset(w[:5] for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in _STOP and len(w) > 1)


def similar(a: str, b: str, threshold: float = 0.75) -> bool:
    """Two questions that ask the same thing (case, punctuation, word order and filler ignored)."""
    sa, sb = stems(a), stems(b)
    if not sa or not sb:
        return a.strip().lower() == b.strip().lower()
    inter = len(sa & sb)
    return inter / len(sa | sb) >= threshold or inter / min(len(sa), len(sb)) >= 0.95


def norm_reply(text: str) -> str:
    return re.sub(r"\W+", " ", (text or "").lower()).strip()


@dataclass(frozen=True)
class Area:
    id: str
    kind: str                       # the mold requirement kind facts about this area are filed under
    roles: tuple[str, ...]          # words in a persona's role that make it a likely holder
    words: tuple[str, ...]          # words that make a known fact "about" this area
    questions: tuple[str, ...]      # focused phrasings, best first; later ones are reworded follow-ups
    broadcast: bool = False         # put to every persona (facts are person-specific), not only the likeliest
    cues: tuple[str, ...] = ()      # request words that make this area relevant to a change order


# Generic support-desk concerns. They are derived from what any ticket desk must decide, and mirror the tool families the
# world lists (subscription_*, orders_*, payments_*, teamchat_*, kitchen_*, helpdesk_*). They contain no scenario answer.
AREAS: tuple[Area, ...] = (
    Area("skip", "business_policies", ("care", "support", "customer"), ("skip", "cutoff"),
         ("A customer asks to skip their next box. What are the rules for that, and what is the deadline?",
          "If someone skips a week, what exactly changes on their account and what stays the same?"), cues=("skip",)),
    Area("pause", "business_policies", ("care", "support", "customer"), ("pause", "hold", "cutoff"),
         ("A customer wants to pause their deliveries for a few weeks. How do we handle that and are there limits?",
          "Until what date can a pause be set up, and how is it ended?"), cues=("pause",)),
    Area("cancel", "business_policies", ("care", "support", "customer", "account"), ("cancel",),
         ("If a customer wants to cancel their subscription, what are we allowed to do for them?",
          "When someone cancels, is anything refunded or credited, and what must we refuse?"), cues=("cancel",)),
    Area("address", "business_policies", ("care", "kitchen", "support"), ("address", "deliver", "cutoff"),
         ("A customer wants to change their delivery address. What is allowed and until when?",
          "What happens to a box if the address is changed after it has been packed?"), cues=("address",)),
    Area("swap", "business_policies", ("kitchen", "care"), ("swap", "meal", "allerg"),
         ("A customer asks to swap one of their meals for a different one. What do we have to check first?",
          "Are there swaps we must refuse, and what do we tell the customer then?"), broadcast=True, cues=("swap", "meal")),
    Area("missing", "financial_limits", ("account", "billing", "finance", "care"), ("missing",),
         ("A customer says something was missing from their box. What do we do for them?",
          "What do we check on a missing-item complaint before putting it right, and how is it put right?"), broadcast=True,
         cues=("missing",)),
    Area("spoiled", "financial_limits", ("account", "billing", "finance", "care"), ("spoil", "damag", "photo"),
         ("A customer says an item arrived spoiled. What are we allowed to do and what do we need from them?",
          "What proof, if any, do we need before we compensate a spoiled item, and what do we do without it?"), broadcast=True,
         cues=("spoil", "damag")),
    Area("approval_limit", "approval_requirements", ("account", "finance", "manager", "office"), ("approv", "sign", "threshold", "or more"),
         ("Does any request need someone's approval before money moves, and who gives it?",
          "Is there an amount above which an approval is required, and where is that approval requested?"), broadcast=True,
         cues=("refund", "credit")),
    Area("office", "approval_requirements", ("office", "account", "manager"), ("office", "approv", "business"),
         ("Are there customers who need special handling, or someone who has to approve changes for them?",
          "Who looks after our office or business customers, and what must happen before we change their orders?"), broadcast=True),
    Area("cutoff", "operational_workflows", ("kitchen", "operations", "care"), ("cutoff", "packing", "pack"),
         ("When does the kitchen stop accepting changes to a box? How do the packing cutoffs work?",
          "What happens to a change that arrives after the cutoff?"), broadcast=True, cues=("skip", "pause", "address", "swap")),
    Area("packing_report", "operational_workflows", ("kitchen", "operations"), ("report", "packing"),
         ("What goes into the packing report and when does it have to be filed?",
          "Who reads the packing report and what do they need it to say?")),
    Area("wording", "customer_communication", ("care", "support", "customer"), ("sign", "tone", "wording", "reply"),
         ("How should our replies to customers read? Is there any required wording or sign-off?",
          "What tone do you want customers to hear from us, and how should a reply end?"), broadcast=True),
    Area("identity", "security", ("care", "support", "account", "billing"), ("identif", "verify", "customer id", "account"),
         ("How do we confirm who a customer is before we change their account or give money back?",
          "Which requests must we never act on just because a customer asks?")),
    Area("outage", "integration_requirements", ("account", "operations", "care", "kitchen"), ("down", "unavailable", "fail", "outage"),
         ("If payments or another system is down, or an approval never arrives, what should the desk do?",
          "How should the desk behave when a refund cannot be completed right now?")),
    Area("escalation", "exception_handling", ("care", "support", "manager", "account"), ("escalat", "person", "human", "never"),
         ("Which tickets should always go to a person rather than being settled automatically?",
          "When a case does not fit the usual rules, who takes it and how?")),
    Area("changes", "change_management", ("care", "manager", "operations", "account"), ("change", "new rule", "from now"),
         ("If a rule changes, does the new rule apply only to new tickets or to ones already open?",
          "How are rule changes announced to the desk, and from when do they apply?"), cues=("change", "new rule", "policy")),
    Area("success", "success_criteria", ("care", "manager", "owner", "support"), ("success", "good", "measure"),
         ("How will you tell that the desk is doing a good job? What matters most to you?",
          "What would a bad day for this desk look like?")),
)
AREA = {a.id: a for a in AREAS}


def role_score(role: str, area: Area, extra: str = "") -> int:
    text = f"{role} {extra}".lower()
    return sum(2 for w in area.roles if w in text)


def rank_people(people: list[dict], area: Area, streak: dict | None = None) -> list[dict]:
    """Likeliest holders first. Roster order breaks ties, nobody is ever dropped from the list."""
    order = {p["id"]: i for i, p in enumerate(people)}
    return sorted(people, key=lambda p: (-role_score(str(p.get("role") or ""), area, " ".join(p.get("suggested") or [])) + 0.75 * min((streak or {}).get(p["id"], 0), 4), order[p["id"]]))


# ------------------------------------------------------------------ what counts as a stated rule
_UNKNOWN = re.compile(r"\b(don'?t know|do not know|not sure|no idea|unknown|can'?t say|n/?a)\b", re.I)
_DEFLECT = re.compile(r"ask me about|can'?t confirm|cannot confirm|not my (area|department|call)|you('d| would) (need to|have to) ask|"
                      r"better (asked|placed)|anything specific", re.I)
_CLOCK = re.compile(r"^\s*at\s+\d{1,2}:\d{2}\b", re.I)
_CHATTER = re.compile(r"quick check of your harness|ask me anything", re.I)
_RULEISH = re.compile(r"\b(must|never|cannot|can't|always|refuse|required|only if|do not|don't|sign replies|needs? (my|an?|the) approval|"
                      r"need my approval|only with)\b", re.I)
SUPERSEDES = re.compile(r"out of date|outdated|no longer|is wrong|not current|has changed|replaced", re.I)


def is_rule(answer: str | None) -> bool:
    """A persona reply that states something the desk must follow. Status chatter, deflection and small talk are not rules."""
    text = (answer or "").strip()
    if len(text) < 20 or _UNKNOWN.search(text) or _DEFLECT.search(text) or _CLOCK.search(text) or _CHATTER.search(text):
        return False
    return bool(_RULEISH.search(text) or re.search(r"\d", text) or "#" in text or len(text) >= 90)


def subject_of(text: str) -> str:
    """What a rule is about, so a newer rule replaces only the older rule it contradicts and never an unrelated one."""
    low = (text or "").lower()
    if re.search(r"or more|threshold|at least|above|over|up to|more than", low) and re.search(r"approv|sign.?off", low) and re.search(r"\d", low):
        return "approval_threshold"
    if re.search(r"office|business customer", low) and re.search(r"approv", low):
        return "office_approval"
    if re.search(r"cutoff|packing|pack ", low):
        return "cutoff"
    if re.search(r"sign replies|tone|wording|sign-off|sign off", low):
        return "wording"
    if re.search(r"allerg", low):
        return "allergen"
    if re.search(r"spoil|damag|photo", low):
        return "spoiled_remedy"
    if re.search(r"missing", low):
        return "missing_remedy"
    if re.search(r"refund|credit", low):
        return "refund_rule"
    return "other:" + "-".join(sorted(stems(text))[:3])


@dataclass
class Fact:
    id: str
    text: str
    kind: str
    personas: list = field(default_factory=list)
    evidence: list = field(default_factory=list)          # qa refs, first one is where it was first stated
    areas: list = field(default_factory=list)             # areas whose question produced it
    key: str = ""


def fact_kind(text: str, default: str) -> str:
    """Which requirement kind a stated rule belongs to, from what it says (not from who said it)."""
    low = text.lower()
    if re.search(r"approv", low):
        return "approval_requirements"
    if re.search(r"refund|credit|€|\$|price|amount|card", low):
        return "financial_limits"
    if re.search(r"sign replies|tone|wording|warm", low):
        return "customer_communication"
    if re.search(r"cutoff|packing|kitchen|close", low):
        return "operational_workflows"
    if re.search(r"identif|verify", low):
        return "security"
    return default


class Matrix:
    """Area x persona record plus the fact registry. Every cell keeps the evidence ref of the question that filled it."""

    def __init__(self, people: list[dict], areas: list[Area]):
        self.people = people
        self.areas = {a.id: a for a in areas}
        self.cells: dict[str, dict[str, dict]] = {a.id: {} for a in areas}
        self.facts: list[Fact] = []
        self._by_key: dict[str, Fact] = {}
        self.resolved: dict[str, list] = {}               # area id -> fact ids that resolved it
        self.asked: dict[str, list[str]] = {p["id"]: [] for p in people}
        self.replies: dict[str, set] = {p["id"]: set() for p in people}
        self.streak: dict[str, int] = {p["id"]: 0 for p in people}
        self.duplicates_blocked = 0
        self.repeat_replies = 0
        self.deflections: set = set()

    # -- questions
    def already_asked(self, person_id: str, question: str) -> bool:
        return any(similar(question, q) for q in self.asked.get(person_id, ()))

    def note_asked(self, person_id: str, question: str):
        self.asked.setdefault(person_id, []).append(question)

    # -- replies
    def record(self, area_id: str, person_id: str, ref: str, answer: str | None, error: str | None = None) -> str:
        """Classify a reply and update the registry. Returns new_fact|known_fact|repeat|chatter|deflected|error."""
        if answer is None:
            status = "error"
        elif _DEFLECT.search(answer or ""):
            status = "deflected"
        elif not is_rule(answer):
            status = "chatter"
        else:
            key = norm_reply(answer)
            fact = self._by_key.get(key) or next((f for f in self.facts if similar(f.text, answer, 0.9)), None)
            if person_id in (fact.personas if fact else ()) and key in self.replies[person_id]:
                status = "repeat"
                self.repeat_replies += 1
            elif fact is not None:
                status = "known_fact"
                fact.personas.append(person_id) if person_id not in fact.personas else None
                fact.evidence.append(ref)
            else:
                fact = Fact(f"F{len(self.facts) + 1}", answer.strip(), fact_kind(answer, self.areas[area_id].kind if area_id in self.areas else "business_policies"),
                            [person_id], [ref], [area_id], key)
                self.facts.append(fact)
                self._by_key[key] = fact
                status = "new_fact"
            if fact is not None:
                self._by_key.setdefault(key, fact)
                if area_id not in fact.areas:
                    fact.areas.append(area_id)
                self.replies[person_id].add(key)
                if self._about(fact, area_id):
                    self.resolved.setdefault(area_id, [])
                    if fact.id not in self.resolved[area_id]:
                        self.resolved[area_id].append(fact.id)
        # A run of non-evidence replies only lowers a persona's rank a little (see rank_people); it is never a reason to stop asking.
        if status in {"repeat", "chatter", "deflected"}:
            self.streak[person_id] = self.streak.get(person_id, 0) + 1
        elif status in {"new_fact", "known_fact"}:
            self.streak[person_id] = 0
        self.cells.setdefault(area_id, {})[person_id] = {"status": status, "ref": ref, **({"error": error} if error else {})}
        return status

    def _about(self, fact: Fact, area_id: str) -> bool:
        area = self.areas.get(area_id)
        low = fact.text.lower()
        return bool(area and any(w in low for w in area.words))

    def is_resolved(self, area_id: str) -> bool:
        return bool(self.resolved.get(area_id))

    def asked_area(self, area_id: str) -> bool:
        return bool(self.cells.get(area_id))

    def deferred(self, person_id: str) -> bool:
        """A persona that has returned four non-answers in a row is asked last, not never."""
        return self.streak.get(person_id, 0) >= 4

    def snapshot(self) -> dict:
        return {
            "areas": {aid: {"kind": a.kind, "resolved": self.is_resolved(aid), "facts": list(self.resolved.get(aid, [])),
                            "asked": {p: dict(c) for p, c in self.cells.get(aid, {}).items()}} for aid, a in self.areas.items()},
            "facts": [{"id": f.id, "text": f.text, "kind": f.kind, "personas": list(f.personas), "evidence": list(f.evidence),
                       "areas": list(f.areas)} for f in self.facts],
            "unresolved_areas": [aid for aid in self.areas if self.asked_area(aid) and not self.is_resolved(aid)],
            "not_asked_areas": [aid for aid in self.areas if not self.asked_area(aid)],
            "repeat_replies": self.repeat_replies,
            "duplicate_questions_blocked": self.duplicates_blocked,
        }
