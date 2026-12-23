"""Outbound-message claim guard (policy rule R08, free-text part).

Anything an agent writes to a prospect that states a FACT about the product or makes a COMMERCIAL PROMISE must be backed by the registered product entry, or the owner
approves it first. `claims: []` does not bypass this: the body text itself is scanned. This is a keyword/regex heuristic, not a semantic check; see RULES.md (OR-09) for
its limits. Categories: certification, uptime_sla, customer_reference, guarantee_or_promise, discount, percentage, timeline, capability.

Verification against the registry: a term, number or capability object counts as supported only if it appears in the product's own registered text (name, description,
capability statements, technologies, pilot terms, pricing model, lead time). Words the prospect used themselves (their messages, their recorded needs) are echoes, not claims.
Negated sentences ("we do not support X", "that is not something we offer") are limitations, not claims, and are never flagged."""
import re

NEGATION = re.compile(r"\b(?:not|no|never|cannot|can't|can not|don't|do not|doesn't|does not|isn't|aren't|won't|unable|unsupported|without|neither|nor|unfortunately)\b", re.I)
SENT_SPLIT = re.compile(r"(?<=[.!?;])\s+|\n+")
STOP = set("the and for with that this your you our are can will have has had was were been from into onto over under about than then them they their there here also just very more most some any all each every other such only own same too its it's a an of in on at to by as is be or if so we us i me my his her he she who whom which what when where why how do does did not no yes".split())
GENERIC = set("small business software product products service services system systems order orders request requests need needs team teams customer customers support help reliable simple fast quick easy clear safe secure safely work works working well day days week weeks month months pilot pilots price prices pricing time call meeting demo project projects tool tools app apps application applications build builds built verify verifies verified serve serves served release releases".split())

CERT = re.compile(r"\b(?:soc ?[12]|iso ?\d{4,5}|hipaa|pci(?:[- ]dss)?|gdpr|fedramp|certified|certification|accredited|audited|compliant with|compliance with)\b", re.I)
UPTIME = re.compile(r"\b(?:uptime|sla|slas|service level|availability|24 ?/ ?7|24x7|round the clock|always on|five nines|99\.\d+ ?%?)\b", re.I)
REFERENCE = re.compile(r"\b(?:used by|trusted by|relied on by|customers? (?:include|such as|like)|clients? (?:include|such as|like)|our (?:customers|clients)|other (?:customers|clients)|case stud(?:y|ies)|testimonials?|reference customers?|fortune ?\d+|"
                       r"\d[\d,]*\+? (?:customers|clients|users|teams|companies|businesses|organi[sz]ations)|(?:google|microsoft|amazon|apple|meta|ibm|oracle|salesforce|stripe|netflix|uber|airbnb)\b)", re.I)
PROMISE = re.compile(r"\b(?:guarantee[ds]?|warrant(?:y|ies)|money[- ]back|full refund|refund(?:ed)? (?:in full|everything|guarantee)|we(?:'ll| will) (?:refund|reimburse)|will (?:refund|reimburse)|reimburs\w+|"
                     r"free (?:of charge|forever|trial|pilot|for (?:life|a year|\w+ months?))|for free|at no (?:cost|charge)|no[- ]cost|complimentary|zero cost|unlimited|lifetime|risk[- ]free)\b", re.I)
DISCOUNT = re.compile(r"\b(?:\d+(?:\.\d+)? ?% ?(?:off|discount)|discounts?|special (?:price|offer|rate)|promo(?:tion|tional)?|price match|cheaper)\b", re.I)
PERCENT = re.compile(r"\b(\d{1,3}(?:\.\d+)?) ?%")
TIMELINE = re.compile(r"\b(?:within|in|under|inside|after|takes?|needs?|requires?|lasts?|ready in|delivered in|done in|completed in) (?:just |only |about |roughly |around )?(\d+) (?:business )?(?:hours?|days?|weeks?|months?)\b|\b(\d+)[- ](?:hour|day|week|month)s? (?:delivery|turnaround|setup|go[- ]live)\b|"
                      r"\b(?:same|next)[- ]day\b|\bovernight\b|\binstantly\b|\bimmediately\b|\bby (?:tomorrow|monday|tuesday|wednesday|thursday|friday|next week|end of (?:day|week))\b|\basap\b", re.I)
CAP_CLAUSE = re.compile(r"\b(?:supports?|integrates? with|connects? to|offers?|provides?|builds?|deploys? (?:to|on)|hosts?|runs? on|works? with|handles?|includes?|ships?|delivers?)\b ([^.;!?]{1,80})", re.I)


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", text.lower()) if w not in STOP}


class ClaimIndex:
    """What the registry supports, per product (rebuilt when the engine's products change)."""
    def __init__(self, products: dict):
        parts = []
        self.unsupported: list[str] = []
        for p in products.values():
            parts += [p.name, p.description, " ".join(c.statement for c in p.capabilities), " ".join(p.supported_technologies), " ".join(p.target_customers), p.pricing_model,
                      " ".join(f"{k} {v}" for k, v in p.pilot_terms.items()), str(p.lead_time_days) + " days", " ".join(f"{x.description} {x.amount_cents // 100}" for x in p.approved_prices)]
            self.unsupported += [u.lower() for u in p.unsupported_capabilities]
        self.text = " ".join(parts).lower()
        self.words = _words(self.text) | GENERIC
        self.numbers = set(re.findall(r"(?<![a-z0-9])\d+(?![a-z])", self.text))      # stand-alone numbers only: the "1" inside "v1" is not a promise
        # the distinctive words of each unsupported capability (words that appear nowhere in the supported text)
        self.unsupported_kw = [[w for w in re.findall(r"[a-z0-9]{3,}", u) if w not in self.words and w not in STOP and w != "non"] for u in self.unsupported]


TECH_LEXICON = set("java javascript typescript golang rust php ruby kotlin swift scala perl cobol dotnet kubernetes k8s docker aws azure gcp salesforce hubspot sap oracle mysql postgres postgresql mongodb redis kafka "
                   "graphql mobile ios android blockchain saas erp crm sso saml oauth ldap soc hipaa pci gdpr iso on-premise onprem cloud multi-tenant multitenant".split())


def _unbacked_capability(clause: str, idx: "ClaimIndex", customer_words: set[str]) -> bool:
    """A capability clause is unbacked if it names a technology or product the registry does not mention: a known technology word, or a capitalised name (a proper noun
    such as Salesforce or Kubernetes). Generic words ("reliability", "transactions") are not claims. Lower-case unknown capabilities are NOT detected (documented limit)."""
    for t in re.findall(r"[A-Za-z][A-Za-z0-9+#.-]*", clause):
        low = t.lower().strip(".-")
        if not low or low in idx.words or low in customer_words or low in STOP or low in GENERIC:
            continue
        if low in TECH_LEXICON or (t[0].isupper() and len(low) >= 2):
            return True
    return False


def unverified_claims(body: str, idx: ClaimIndex, customer_words: set[str]) -> list[str]:
    """Categories of claim in `body` that the registry does not back. Empty list = nothing to flag."""
    found: list[str] = []
    for sent in SENT_SPLIT.split(body or ""):
        if not sent.strip() or NEGATION.search(sent):
            continue                                            # a limitation ("we do not support X") is not a claim
        low = sent.lower()
        for cat, rx in (("certification", CERT), ("uptime_sla", UPTIME)):
            for m in rx.finditer(sent):
                if m.group(0).lower() not in idx.text:
                    found.append(cat); break
        if REFERENCE.search(sent):
            found.append("customer_reference")
        if PROMISE.search(sent):
            found.append("guarantee_or_promise")
        if DISCOUNT.search(sent):
            found.append("discount")
        for m in PERCENT.finditer(sent):
            if m.group(1) not in idx.numbers and not DISCOUNT.search(sent):
                found.append("percentage"); break
        for m in TIMELINE.finditer(sent):
            n = m.group(1) or m.group(2)
            if n is None or n not in idx.numbers:
                found.append("timeline"); break
        for u, kw in zip(idx.unsupported, idx.unsupported_kw):
            if u in low or (len(kw) >= 2 and sum(bool(re.search(rf"\b{re.escape(w)}\b", low)) for w in kw) >= 2):
                found.append("capability"); break
        else:
            for m in CAP_CLAUSE.finditer(sent):
                if _unbacked_capability(m.group(1), idx, customer_words):
                    found.append("capability"); break
    return sorted(set(found))
