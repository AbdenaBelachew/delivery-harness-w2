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


def substantive(answer: str | None) -> bool:
    return bool(answer) and len(answer.strip()) >= 20 and not UNKNOWN.search(answer)


def _norm(q: str) -> str:
    return re.sub(r"\W+", " ", q.lower()).strip()


def _pick_person(people: list[dict], keywords, asked: set[str]) -> dict:
    def score(p):
        return sum(k in p["role"].lower() for k in keywords)
    ranked = sorted(people, key=lambda p: -score(p))  # stable: ties keep brief order
    fresh = [p for p in ranked if p["id"] not in asked]
    return (fresh or ranked)[0]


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
    subject = (brief.get("summary") or request_text or "this product")[:200]
    topics = topics or (["change_management", "business_policies", "financial_limits", "approval_requirements"] if prior else list(TOPICS))
    c = db.conn
    with db.lock:  # resume-safe: reuse already stored answers, never re-ask
        rows = c.execute("SELECT id,topic,person_id,question,answer FROM discovery_log WHERE order_id=? ORDER BY id", (order_id,)).fetchall()
    seen_q = {_norm(r[3]) for r in rows}
    asked_by_topic: dict[str, set[str]] = {}
    for r in rows:
        asked_by_topic.setdefault(r[1], set()).add(r[2])
    total = len(rows)

    for topic in topics:
        need, keywords, variants = TOPICS[topic]
        for tmpl in variants:
            have = sum(substantive(r[4]) for r in rows if r[1] == topic)
            if have >= need or total >= max_questions:
                break
            q = tmpl.format(subject=subject)
            if _norm(q) in seen_q:
                continue
            person = _pick_person(people, keywords, asked_by_topic.get(topic, set()))
            ans, err = _ask_with_retry(world, order_id, person["id"], q, sleep=sleep)
            with db.lock:
                cur = c.execute("INSERT OR IGNORE INTO discovery_log (order_id,topic,person_id,question,answer,error,asked_at) VALUES (?,?,?,?,?,?,?)",
                                (order_id, topic, person["id"], q, ans, err, utcnow()))
                rid = cur.lastrowid
            rows.append((rid, topic, person["id"], q, ans))
            seen_q.add(_norm(q)); asked_by_topic.setdefault(topic, set()).add(person["id"]); total += 1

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
    for topic in topics:
        good = [r for r in rows if r[1] == topic and substantive(r[4])]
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
