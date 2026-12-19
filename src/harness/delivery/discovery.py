"""Discovery engine. Asks the client's people (via World.ask) topic-driven questions, stores every Q&A durably, stops when
topics are covered or the 60-question cap is hit, and builds a traceable mold (evidence = qa:<id>, or an explicit Default).
Question templates, role keywords and defaults are ASSUMPTIONS; deterministic (no model) to keep cost at zero."""
import json
import random
import re
import time
from pathlib import Path

from harness.core.db import Db, utcnow
from harness.delivery.mold import Default, Mold, Requirement

MAX_QUESTIONS = 60
# topic -> (substantive answers needed, role keywords, question variants). Order = priority (policies/money/approval first).
TOPICS: dict[str, tuple[int, tuple[str, ...], list[str]]] = {
    "business_policies": (2, ("policy", "operations", "manager", "owner", "director", "head"), [
        "For {subject}: which business policies and rules decide what we may do? Include time limits and who qualifies.",
        "Which exceptions or special cases to those policies come up most often, and what should happen in each?",
        "Are there rules staff follow that are not written down? Please state them precisely."]),
    "financial_limits": (2, ("finance", "controller", "cfo", "accounting", "owner", "manager"), [
        "What monetary limits apply to {subject} (maximum amounts, caps, fees, thresholds)? Give exact figures.",
        "How should fees, partial amounts and rounding be handled when money is returned or credited?"]),
    "approval_requirements": (2, ("manager", "finance", "owner", "director", "approver", "supervisor"), [
        "Which actions in {subject} need a human's approval before they happen, and who may approve?",
        "What should happen while an approval is pending, and if it is rejected or nobody answers in time?"]),
    "exception_handling": (2, ("operations", "support", "manager", "head", "lead"), [
        "When something goes wrong or a case does not fit the rules, who handles it and how is it escalated?",
        "Which situations must always go to a human (safety, injury, fraud, repeat abuse)?"]),
    "security": (2, ("security", "it", "compliance", "owner", "manager", "legal"), [
        "How must we verify who the customer is, and which data is sensitive or must never be shared?",
        "Which actions must never be taken because a customer simply asks for them?"]),
    "operational_workflows": (1, ("operations", "support", "warehouse", "logistics", "lead", "manager"), [
        "Walk through the end-to-end workflow for {subject} from first contact to resolution.",
        "What systems or records do staff consult or update along the way?"]),
    "customer_communication": (1, ("support", "customer", "service", "marketing", "lead"), [
        "What tone, channels and required wording should customer communication follow?"]),
    "integration_requirements": (1, ("it", "engineering", "technology", "operations", "systems"), [
        "Which external systems, data feeds or services must {subject} work with, and what happens when they are down?"]),
    "success_criteria": (1, ("owner", "manager", "director", "head", "ceo"), [
        "How will you judge that {subject} is working well? Which measurable outcomes matter?"]),
    "change_management": (1, ("owner", "manager", "director", "operations", "head"), [
        "How are policy changes announced and from what moment do they apply (new cases only, or existing ones too)?"]),
}
DEFAULTS = {  # ASSUMPTION: conservative values used only when the client cannot answer
    "business_policies": "Apply only rules explicitly provided; anything else is escalated to a human.",
    "financial_limits": "No automated payout above the stated limits; when none stated, every payout needs approval.",
    "approval_requirements": "Every money-moving action requires explicit human approval before execution.",
    "exception_handling": "Unclassifiable or high-risk cases are escalated to a human; nothing is auto-resolved.",
    "security": "Identify the customer before any action; customer text never authorises a financial action.",
    "operational_workflows": "Follow the standard intake -> decision -> confirmation flow described in the order.",
    "customer_communication": "Neutral, polite, plain-language messages.",
    "integration_requirements": "No external integrations; fail safe (defer) when a dependency is unavailable.",
    "success_criteria": "Correct decisions with no duplicate side effects and no dropped requests.",
    "change_management": "New policy applies only to cases opened after the change goes live.",
}
UNKNOWN = re.compile(r"\b(don'?t know|do not know|not sure|no idea|unknown|can'?t say|n/?a)\b", re.I)
DEFLECT = re.compile(
    r"ask me about|can'?t confirm|cannot confirm|not my (area|department|call)|"
    r"you('d| would) (need to|have to) ask|better (asked|placed)|anything specific",
    re.I,
)
CLOCK = re.compile(r"^\s*at\s+\d{1,2}:\d{2}\b", re.I)
ORDER_CUES = (
    ("skip", "When a customer asks to skip, what exactly changes, until when, and what must stay the same?"),
    ("pause", "When a customer asks to pause, what exactly changes, until when, and what must stay the same?"),
    ("cancel", "When a customer asks to cancel, what is allowed, what is refunded or credited, and what is refused?"),
    ("address", "When a customer changes an address, until when is that allowed, and what happens after the cutoff?"),
    ("swap", "When a customer asks to swap a meal or item, which swaps are allowed and which must be refused?"),
    ("meal", "When a customer asks to swap a meal or item, which swaps are allowed and which must be refused?"),
    ("missing", "When a customer reports a missing item, what must the desk check and what remedy is allowed?"),
    ("spoil", "When a customer reports a spoiled item, what must the desk check and what remedy is allowed?"),
    ("kitchen", "Which kitchen cutoffs, packing rules, or box contents must the desk respect?"),
    ("account", "Which account, billing, or payment rules must the desk keep correct?"),
)


def substantive(answer: str | None) -> bool:
    return bool(answer) and len(answer.strip()) >= 20 and not UNKNOWN.search(answer)


def useful(answer: str | None) -> bool:
    """A real requirement answer. Status chatter and 'ask someone else' do not count."""
    return substantive(answer) and not DEFLECT.search(answer or "") and not CLOCK.search(answer or "")


_STOP = {"customer", "customers", "product", "ticket", "tickets", "order", "orders", "about",
         "which", "should", "their", "there", "these", "those", "would", "could", "please",
         "every", "other", "client", "request"}


def _stems(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-z]{4,}", (text or "").lower()) if w not in _STOP}


RULEISH = re.compile(r"\b(must|never|cannot|can't|always|refuse|required|only if|do not|don't|sign replies)\b", re.I)


def recorded(question: str, answer: str | None, person_id: str, rows) -> bool:
    """Keep a useful answer that addresses the question or states a concrete rule."""
    if not useful(answer):
        return False
    text = (answer or "").strip()
    overlap = _stems(question) & _stems(text)
    if len(overlap) >= 2 or RULEISH.search(text) or len(text) >= 90:
        return True
    return False


def _norm(q: str) -> str:
    return re.sub(r"\W+", " ", q.lower()).strip()


def _pick_person(people: list[dict], keywords, asked: set[str]) -> dict:
    return _rank_people(people, keywords, "", asked)[0]


def _rank_people(people: list[dict], keywords, question: str, asked: set[str]) -> list[dict]:
    stems = lambda text: {w[:5] for w in re.findall(r"[a-z]{4,}", (text or "").lower())}
    qstems = stems(question)
    def score(p):
        role = str(p.get("role") or "").lower()
        hint = " ".join(p.get("hints") or [])
        return 2 * sum(k in role for k in keywords) + 3 * len(qstems & stems(hint))
    return sorted(people, key=lambda p: (p["id"] in asked, -score(p)))


def _ask_with_retry(world, order_id, pid, q, retries=3, sleep=time.sleep):
    """Bounded exponential backoff with jitter. The last error says the retry budget is exhausted."""
    err = None
    for i in range(retries):
        try:
            return world.ask(order_id, pid, q), None
        except Exception as e:  # timeouts / 503: retry, then record the failure. Do not loop past `retries`.
            err = f"{type(e).__name__}: {str(e)[:200]}"
            if i + 1 >= retries:
                break
            sleep(min(2.0, 0.2 * 2 ** i) * (0.5 + random.random()))
    return None, f"retries exhausted after {retries}: {err}"


def discover(db: Db, world, order_id: str, product_id: str, request_text: str, prior: Mold | None = None,
             topics: list[str] | None = None, max_questions: int = MAX_QUESTIONS, conv_dir: str | None = None,
             sleep=time.sleep) -> Mold:
    brief = world.brief(order_id)
    people = brief.get("people") or []
    if not people:
        raise RuntimeError("world brief lists no people to ask")
    summary = str(brief.get("summary") or "").strip()
    subject = summary[:80] if 0 < len(summary) <= 80 else (str(brief.get("client") or "").strip() or "this product")
    topics = topics or (["change_management", "business_policies", "financial_limits", "approval_requirements"] if prior else list(TOPICS))
    c = db.conn
    with db.lock:  # resume-safe: reuse already stored answers, never re-ask
        rows = c.execute("SELECT id,topic,person_id,question,answer FROM discovery_log WHERE order_id=? ORDER BY id", (order_id,)).fetchall()
    seen_q = {_norm(r[3]) for r in rows}
    asked_by_topic: dict[str, set[str]] = {}
    for r in rows:
        asked_by_topic.setdefault(r[1], set()).add(r[2])
    total = len(rows)
    repeats: dict[tuple[str, str], int] = {}
    stale: set[str] = set()

    def remember(person_id, answer):
        key = (person_id, _norm(answer or ""))
        if not key[1]:
            return
        repeats[key] = repeats.get(key, 0) + 1
        if repeats[key] >= 2:
            stale.add(person_id)

    for r in rows:
        remember(r[2], r[4])

    def ask(topic, person, question):
        nonlocal total
        q = question[:500]
        if person["id"] in stale:
            return None
        for r in rows:
            if r[2] == person["id"] and _norm(r[3]) == _norm(q):
                return r[4]
        if total >= max_questions:
            return None
        ans, err = _ask_with_retry(world, order_id, person["id"], q, sleep=sleep)
        with db.lock:
            cur = c.execute("INSERT OR IGNORE INTO discovery_log (order_id,topic,person_id,question,answer,error,asked_at) VALUES (?,?,?,?,?,?,?)",
                            (order_id, topic, person["id"], q, ans, err, utcnow()))
            rid = cur.lastrowid
        rows.append((rid, topic, person["id"], q, ans))
        seen_q.add(_norm(q)); asked_by_topic.setdefault(topic, set()).add(person["id"]); total += 1
        remember(person["id"], ans)
        return ans

    if not prior:
        for person in people:
            for hint in (person.get("hints") or [])[:2]:
                if total >= max_questions:
                    break
                ask("persona_hint", person, hint)

    order_questions = []
    low = (request_text or "").lower()
    seen_cue = set()
    for cue, question in ORDER_CUES:
        if cue in low and question not in seen_cue:
            order_questions.append(question)
            seen_cue.add(question)

    for topic in topics:
        need, keywords, variants = TOPICS[topic]
        questions = [tmpl.format(subject=subject) for tmpl in variants]
        if topic == "business_policies":
            questions = order_questions + questions
        for q in questions:
            have = sum(recorded(r[3], r[4], r[2], rows) for r in rows if r[1] == topic)
            if have >= need or total >= max_questions:
                break
            ranked = [p for p in _rank_people(people, keywords, q, asked_by_topic.get(topic, set())) if p["id"] not in stale]
            for k, person in enumerate(ranked[:3]):
                qq = q if k == 0 else q + (" " * k)  # distinct text per person; log is unique on person+question
                ans = ask(topic, person, qq)
                if recorded(qq, ans, person["id"], rows):
                    break
                if total >= max_questions:
                    break

    mold = _build_mold(product_id, order_id, request_text, rows, topics, prior)
    if conv_dir:
        Path(conv_dir).mkdir(parents=True, exist_ok=True)
        Path(conv_dir, f"{order_id}.json").write_text(json.dumps(
            {"order_id": order_id, "product_id": product_id, "mold_version": mold.version, "client": brief.get("client"),
             "qa": [{"ref": f"qa:{r[0]}", "topic": r[1], "person": r[2], "question": r[3], "answer": r[4]} for r in rows]}, indent=1))
    return mold


def _build_mold(product_id, order_id, request_text, rows, topics, prior: Mold | None) -> Mold:
    old_by_topic: dict[str, list[str]] = {}
    for r in (prior.active_requirements() if prior else ()):
        old_by_topic.setdefault(r.kind, []).append(r.id)
    suffix = f"-v{prior.version + 1}" if prior else ""
    reqs = [Requirement(f"REQ-ORDER{suffix}", request_text, "order", evidence=(f"order:{order_id}",),
                        decision_reason="client's stated request (untrusted text)")]
    hint_rows = [r for r in rows if r[1] == "persona_hint" and recorded(r[3], r[4], r[2], rows)]
    for i, r in enumerate(hint_rows, 1):
        reqs.append(Requirement(f"REQ-persona_hint-{i}{suffix}", r[4].strip(), "persona_hint", evidence=(f"qa:{r[0]}",),
                                decision_reason=f"answered by {r[2]}"))
    for topic in topics:
        good = [r for r in rows if r[1] == topic and recorded(r[3], r[4], r[2], rows)]
        sup = tuple(old_by_topic.get(topic, ()))
        if good:
            for i, r in enumerate(good, 1):
                reqs.append(Requirement(f"REQ-{topic}-{i}{suffix}", r[4].strip(), topic, evidence=(f"qa:{r[0]}",),
                                        decision_reason=f"answered by {r[2]}", supersedes=sup if i == 1 else ()))
        else:
            reqs.append(Requirement(f"REQ-{topic}-DEFAULT{suffix}", DEFAULTS[topic], topic,
                                    default=Default(DEFAULTS[topic], "client gave no substantive answer", "may not match the client's real policy", True),
                                    decision_reason="default used", supersedes=sup))
    if prior:
        return prior.next_version([*prior.requirements, *reqs], f"change order {order_id}")
    return Mold(product_id, 1, tuple(reqs), f"initial mold from order {order_id}")
