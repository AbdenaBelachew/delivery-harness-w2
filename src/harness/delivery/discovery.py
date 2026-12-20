"""Discovery engine. Asks the client's people (via World.ask) topic-driven questions, stores every Q&A durably, stops when
topics are covered or the 60-question cap is hit, and builds a traceable mold (evidence = qa:<id>, or an explicit Default).
Question templates, role keywords and defaults are ASSUMPTIONS; deterministic (no model) to keep cost at zero."""
import json
import random
import re
import time
from pathlib import Path

from harness.core.db import Db, utcnow
from harness.delivery.coverage import AREA, AREAS, Area, Matrix, is_rule, rank_people, stems, subject_of, SUPERSEDES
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
CHATTER = re.compile(r"quick check of your harness|ask me anything", re.I)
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
    ("refund", "When a customer reports a missing or damaged item, what refund or credit is allowed, and until when?"),
    ("credit", "When a customer reports a missing or damaged item, what refund or credit is allowed, and until when?"),
)
ASK_ABOUT = re.compile(r"ask me about ([^.?!]+)", re.I)
LOOK_AFTER = re.compile(r"\bI (?:look after|handle|manage|run|cover|am responsible for) (?:our |the |all )?([^.?!]{3,60})", re.I)
AREA_QUESTIONS = (
    (("kitchen",), "Please state the exact kitchen cutoffs, packing-report rules, allergens and what goes in a box, with numbers and exceptions."),
    (("care", "support", "customer"), "Please state the exact rules for skips, pauses, cancellations and address changes, including cutoffs and exceptions."),
    (("refund", "credit", "invoice", "billing"), "Please state the exact rules for refunds, credits and invoices, including time limits and amounts."),
    (("account", "office", "finance"), "Please state the exact account, billing and payment rules the desk must keep correct."),
)


def substantive(answer: str | None) -> bool:
    return bool(answer) and len(answer.strip()) >= 20 and not UNKNOWN.search(answer)


def useful(answer: str | None) -> bool:
    """A real requirement answer. Status chatter and 'ask someone else' do not count."""
    text = answer or ""
    return substantive(answer) and not DEFLECT.search(text) and not CLOCK.search(text) and not CHATTER.search(text)


_STOP = {"customer", "customers", "product", "ticket", "tickets", "order", "orders", "about",
         "which", "should", "their", "there", "these", "those", "would", "could", "please",
         "every", "other", "client", "request"}


def _stems(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-z]{4,}", (text or "").lower()) if w not in _STOP}


RULEISH = re.compile(r"\b(must|never|cannot|can't|always|refuse|required|only if|do not|don't|sign replies)\b", re.I)


def recorded(question: str, answer: str | None, person_id: str, rows) -> bool:
    """Keep a useful answer that states a concrete rule, figure, or a long on-topic reply.

    Shared words alone are not enough: a status line can mention skips and pauses
    without stating the cutoff, refund, or exception the question asked for.
    """
    if not useful(answer):
        return False
    text = (answer or "").strip()
    overlap = _stems(question) & _stems(text)
    concrete = bool(RULEISH.search(text) or re.search(r"\d", text) or len(text) >= 90)
    if concrete and (len(overlap) >= 2 or RULEISH.search(text) or len(text) >= 90):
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
        keys = tuple(keywords) + ("kitchen", "care", "support", "customer", "account", "office", "refund", "billing")
        return 2 * sum(k in role for k in keys) + 3 * len(qstems & stems(hint + " " + role))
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


def _ask_detailed(world, order_id, pid, q, retries=3, sleep=time.sleep):
    """Like _ask_with_retry, but also returns the structured reply when the world exposes it: (text, raw, error)."""
    detail = getattr(world, "ask_detail", None)
    err = None
    for i in range(retries):
        try:
            if callable(detail):
                text, raw = detail(order_id, pid, q)
                return text, raw, None
            return world.ask(order_id, pid, q), None, None
        except Exception as e:  # timeouts / 503: retry, then record the failure. Do not loop past `retries`.
            err = f"{type(e).__name__}: {str(e)[:200]}"
            if i + 1 >= retries:
                break
            sleep(min(2.0, 0.2 * 2 ** i) * (0.5 + random.random()))
    return None, None, f"retries exhausted after {retries}: {err}"


# ---------------------------------------------------------------- evidence persistence and redaction
EVIDENCE_TOPICS = {"policy_page", "kitchen_cutoff", "view", "tool_schemas", "raw_reply", "practice_read", "coverage"}  # reads and raw evidence, never questions
_SECRET_KEY = re.compile(r"token|secret|passw|authoriz|api[_-]?key|credential|webhook|cookie|bearer|private", re.I)
_SECRET_VALUE = re.compile(
    r"sk-[A-Za-z0-9_\-]{8,}|Bearer\s+[A-Za-z0-9._~+/\-]{8,}|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}|[A-Fa-f0-9]{40,}")
_EVIDENCE_CHARS = 30000


def redact_evidence(value):
    """Copy of `value` that is safe to persist: secret-looking keys and token-shaped strings become <redacted>."""
    if isinstance(value, dict):
        return {k: ("<redacted>" if _SECRET_KEY.search(str(k)) else redact_evidence(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_evidence(v) for v in value]
    if isinstance(value, str):
        return _SECRET_VALUE.sub("<redacted>", value)
    return value


def _store(db: Db, order_id: str, rows: list, topic: str, person: str, question: str, payload, err: str | None = None,
           text: str | None = None) -> int | None:
    body = text if text is not None else (None if payload is None else json.dumps(redact_evidence(payload), default=str)[:_EVIDENCE_CHARS])
    with db.lock:
        cur = db.conn.execute(
            "INSERT OR IGNORE INTO discovery_log (order_id,topic,person_id,question,answer,error,asked_at) VALUES (?,?,?,?,?,?,?)",
            (order_id, topic, person, question, body, err, utcnow()))
        rid = cur.lastrowid
    rows.append((rid, topic, person, question, body))
    return rid


def _tool_schemas(db: Db, world, order_id: str, rows: list) -> dict:
    """tools/list from the runtime world, persisted as evidence. Returns {tool name: input schema}; {} if the world cannot list."""
    lister = getattr(world, "list_tools", None)
    if not callable(lister):
        return {}
    try:
        tools = lister()
        if not isinstance(tools, list):
            raise TypeError("tools/list did not return a list")
    except Exception as e:
        _store(db, order_id, rows, "tool_schemas", "world", "tools/list", None, f"{type(e).__name__}: {str(e)[:160]}")
        return {}
    schemas, summary = {}, []
    for t in tools:
        if not isinstance(t, dict) or not t.get("name"):
            continue
        schema = t.get("inputSchema") or t.get("input_schema") or {}
        schema = schema if isinstance(schema, dict) else {}
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        schemas[str(t["name"])] = schema
        summary.append({"name": t["name"], "required": list(schema.get("required") or []),
                        "properties": {k: (v.get("type") if isinstance(v, dict) else None) for k, v in props.items()}})
    _store(db, order_id, rows, "tool_schemas", "world", "tools/list", summary)
    return schemas


# ---------------------------------------------------------------- scenario context
_CUE_WORD = re.compile(
    r"\b(skip\w*|paus\w+|cancel\w*|address\w*|swap\w*|meal\w*|missing|spoil\w*|damag\w*|kitchen|account\w*|refund\w*|credit\w*|"
    r"allerg\w*|invoice\w*|cutoff\w*|deliver\w*|subscription\w*|box\w*)\b", re.I)


def scenario_terms(request_text: str, limit: int = 12) -> str:
    """The scenario's own vocabulary (skip, pause, swap, spoiled ...), not its prose. Personas appear to react to these words."""
    seen: list[str] = []
    for m in _CUE_WORD.finditer(request_text or ""):
        w = m.group(1).lower()
        if w not in seen:
            seen.append(w)
    if not seen:  # no known cue words: fall back to the longer content words of the request
        for w in re.findall(r"[a-z]{7,}", (request_text or "").lower()):
            if w not in _STOP and w not in seen:
                seen.append(w)
    return ", ".join(seen[:limit])


def with_context(question: str, terms: str) -> str:
    if not terms or "context:" in question.lower():
        return question[:500]
    return f"{question} (Context: {terms}.)"[:500]


STALL_LIMIT = 10          # consecutive replies with no new evidence before the optional passes stop
PRACTICE_READS = 12       # read-only calls on the practice copy, to see real tickets, orders and field names


def _call_ok(world, name: str, args: dict | None = None):
    call = getattr(world, "call_tool", None)
    if not callable(call):
        return None, "world has no call_tool"
    try:
        return call(name, args or {}), None
    except Exception as e:  # recorded as evidence of the failure, never fatal
        return None, f"{type(e).__name__}: {str(e)[:160]}"


def _ids_in(value, keys: tuple) -> list[str]:
    found: list[str] = []

    def walk(v):
        if isinstance(v, dict):
            for k, x in v.items():
                if k in keys and isinstance(x, (str, int)) and str(x) and str(x) not in found:
                    found.append(str(x))
                elif k in keys and isinstance(x, list) and all(isinstance(i, (str, int)) for i in x):
                    found.extend(str(i) for i in x if str(i) and str(i) not in found)
                else:
                    walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk(value)
    return found


def _read_practice(db: Db, world, order_id: str, rows: list, schemas: dict, request_text: str, limit: int = PRACTICE_READS) -> int:
    """Look at real practice tickets, then the order, subscription and payment each one points to. Read-only. Stores what came
    back (including field names such as where a photo attachment lives) so that later questions and the product use real shapes."""
    if not schemas or "helpdesk_search" not in schemas:
        return 0
    seen = {_norm(r[3]) for r in rows}
    used = 0

    def read(tool: str, args: dict) -> object:
        nonlocal used
        label = f"{tool} {json.dumps(args, sort_keys=True)}"
        if used >= limit or _norm(label) in seen or tool not in schemas or _unmet(schemas, tool, args):
            return None
        seen.add(_norm(label))
        used += 1
        body, err = _call_ok(world, tool, args)
        _store(db, order_id, rows, "practice_read", "practice", label, body, err)
        return body

    words = []
    for w in ("skip", "pause", "cancel", "address", "swap", "missing", "spoil"):
        if w in (request_text or "").lower() and w not in words:
            words.append(w)
    tickets: list[str] = []
    for w in words[:4] or ["skip"]:
        found = read("helpdesk_search", {"query": w})
        tickets += [t for t in _ids_in(found, ("ticket_ids", "ticket_id", "id")) if t not in tickets]
    for w in ("box", "meal", "refund", "order", "a"):   # the search may match other words than the scenario's: find ANY real ticket
        if tickets:
            break
        found = read("helpdesk_search", {"query": w})
        tickets += [t for t in _ids_in(found, ("ticket_ids", "ticket_id", "id")) if t not in tickets]
    for tid in tickets[:2]:
        ticket = read("helpdesk_get_ticket", {"ticket_id": tid})
        for oid in _ids_in(ticket, ("order_id",))[:1]:
            read("orders_get", {"order_id": oid})
            read("payments_get", {"order_id": oid})
        for sid in _ids_in(ticket, ("subscription_id",))[:1]:
            read("orders_get_subscription", {"subscription_id": sid})
    return used


def _select_areas(prior: Mold | None, topics: list[str] | None, request_text: str) -> list[Area]:
    if not prior and not topics:
        return list(AREAS)
    kinds = set(topics or ("change_management", "business_policies", "financial_limits", "approval_requirements"))
    low = (request_text or "").lower()
    return [a for a in AREAS if a.kind in kinds or any(c in low for c in a.cues)]


def _title(person: dict) -> str:
    """The person's job as the brief titles it: "Tomás · Office accounts" -> "Office accounts" (falls back to the role)."""
    name = str(person.get("name") or "")
    if "\u00b7" in name:
        return name.split("\u00b7", 1)[1].strip()[:60]
    return re.sub(r"[-_]+", " ", str(person.get("role") or "")).strip()[:60]


def _follow_up(about: str) -> str:
    about = (about or "").strip(" .") or "your area"
    if about.startswith("look:"):
        about = about[5:].strip()
        return f"You look after {about}. Do any of their requests need approval or special handling before we change a box or move money, and who approves?"
    return f"You said I should ask about {about}. What are the specific rules or numbers I need to follow there?"


def _policy_check_question(page_text: str) -> str | None:
    """A genuine cross-check: when a page states a time limit, ask whether it is still how things work. This is how a
    stale page is found out, and it only makes sense after the page has been read."""
    title, _, body = page_text.partition(":")
    if not re.search(r"\d+\s*(hours?|days?|weeks?)", body or page_text, re.I):
        return None
    excerpt = " ".join((body or page_text).split())[:160]
    return f"The \"{title.strip()[:60]}\" page says: \"{excerpt}\". Is that still how it works today?"


def discover(db: Db, world, order_id: str, product_id: str, request_text: str, prior: Mold | None = None,
             topics: list[str] | None = None, max_questions: int = MAX_QUESTIONS, conv_dir: str | None = None,
             sleep=time.sleep, client: str = "", topic_limit: int | None = None) -> Mold:
    """Purposeful discovery, in this order:
      1 read      the brief, the tool list, the policy pages, the kitchen cutoffs and a few real practice tickets
      2 breadth   one focused question per area, to the persona most likely to know
      3 compare   put each page that states a limit to a person: is it still true?
      4 broadcast areas whose answer depends on who you ask go to every persona once
      5 follow up only areas that are still unresolved, in different words, and "ask me about X" pointers
    A question is never sent twice to the same persona, nor in paraphrase. Facts are registered once, with evidence refs.
    Hard limits: `max_questions` overall and `topic_limit` per area."""
    brief = world.brief(order_id)
    people = brief.get("people") or []
    if not people:
        raise RuntimeError("world brief lists no people to ask")
    summary = str(brief.get("summary") or "").strip()
    client = str(brief.get("client") or client or "").strip()
    areas = _select_areas(prior, topics, request_text)
    per_area = max(1, int(topic_limit)) if topic_limit else len(people) + 1
    matrix = Matrix(people, areas)
    c = db.conn
    with db.lock:  # resume-safe: reuse already stored answers, never re-ask
        rows = [tuple(r) for r in c.execute("SELECT id,topic,person_id,question,answer FROM discovery_log WHERE order_id=? ORDER BY id", (order_id,)).fetchall()]
    cache = {(r[2], _norm(r[3])): r for r in rows if r[1] not in EVIDENCE_TOPICS}
    used: dict[str, int] = {}
    for r in rows:
        if r[1] not in EVIDENCE_TOPICS:
            used[r[1]] = used.get(r[1], 0) + 1
    refused: dict[str, int] = {}
    pointers: list[tuple[dict, str, str]] = []
    scope: dict[str, set[str]] = {}     # what each person said they can be asked about ("ask me about ...")
    state = {"stall": 0}
    people_by_id = {p["id"]: p for p in people}

    if not any(r[1] == "view" for r in rows):
        _store(db, order_id, rows, "view", "world", "view", brief.get("raw", brief))
    schemas = _tool_schemas(db, world, order_id, rows)
    policy_arg = next(iter((schemas.get("policy_read") or {}).get("required") or []), "page_id")
    _read_policy_pages(db, world, order_id, rows, arg=str(policy_arg), schemas=schemas)
    _read_cutoffs(db, world, order_id, rows, schemas=schemas)
    if not prior:
        _read_practice(db, world, order_id, rows, schemas, request_text)

    def total() -> int:
        return sum(used.values())

    def ask(area: Area, person: dict, question: str, topic: str | None = None) -> str | None:
        """-> reply status, or None when nothing was sent (duplicate, limit)."""
        q = question[:500]
        topic = topic or area.id
        key = (person["id"], _norm(q))
        if key in cache:  # a restart replays what is stored; no budget, no new call
            row = cache[key]
            matrix.note_asked(person["id"], q)
            return follow(area, person, matrix.record(area.id, person["id"], f"qa:{row[0]}", row[4]), row[4])   # a replay follows the original path
        if matrix.already_asked(person["id"], q):
            matrix.duplicates_blocked += 1
            return None
        if total() >= max_questions or used.get(topic, 0) >= per_area:
            refused[topic] = refused.get(topic, 0) + 1
            return None
        ans, raw, err = _ask_detailed(world, order_id, person["id"], q, sleep=sleep)
        ans = redact_evidence(ans) if ans else ans
        rid = _store(db, order_id, rows, topic, person["id"], q, None, err, text=ans)
        cache[key] = rows[-1]
        used[topic] = used.get(topic, 0) + 1
        matrix.note_asked(person["id"], q)
        if raw is not None:
            _store(db, order_id, rows, "raw_reply", person["id"], f"raw:{rid}", raw)
        return follow(area, person, matrix.record(area.id, person["id"], f"qa:{rid}", ans, err), ans)

    def follow(area: Area, person: dict, status: str, ans: str | None) -> str:
        state["stall"] = 0 if status in {"new_fact", "known_fact"} else state["stall"] + 1
        looks = LOOK_AFTER.search(ans or "")
        if looks and (person["id"], "look:" + looks.group(1).strip().lower()) not in matrix.deflections:
            # "I look after our office customers. What would you like to know?" is an invitation to ask about THEM
            matrix.deflections.add((person["id"], "look:" + looks.group(1).strip().lower()))
            pointers.append((person, area.id, "look:" + looks.group(1).strip(" .")))
        match = ASK_ABOUT.search(ans or "")
        if match:
            scope.setdefault(person["id"], set()).update(stems(match.group(1)))
        if match and not re.fullmatch(r"(anything|everything)( specific| else)?", match.group(1).strip(" .").lower()) \
                and (person["id"], match.group(1).strip().lower()) not in matrix.deflections:
            matrix.deflections.add((person["id"], match.group(1).strip().lower()))
            pointers.append((person, area.id, match.group(1).strip(" .")))
        return status

    def holders(area: Area) -> list[dict]:
        ranked = rank_people(people, area, matrix.streak)
        return [p for p in ranked if not matrix.deferred(p["id"])] + [p for p in ranked if matrix.deferred(p["id"])]

    def more() -> bool:
        return total() < max_questions and state["stall"] < STALL_LIMIT

    # 2. breadth: every area is asked once, of its likeliest holder. This pass always completes (budget permitting) so that no
    #    area is left unexplored, whatever the personas answer.
    for area in areas:
        if total() >= max_questions:
            break
        for person in holders(area):
            if ask(area, person, area.questions[0]) is not None or matrix.already_asked(person["id"], area.questions[0]):
                break

    # 3. compare: a page that states a limit is put to the person most likely to know whether it is current
    state["stall"] = 0
    pages = [r for r in rows if r[1] == "policy_page" and r[4]]
    for page in pages:
        if not more():
            break
        text = _page_text(page[4])
        question = _policy_check_question(text)
        if not question:
            continue
        words = stems(text)
        area = max(areas, key=lambda a: len(words & stems(" ".join(a.words + a.questions[:1]))), default=None)
        if area is None:
            continue
        for person in holders(area)[:2]:
            if not more():
                break
            ask(area, person, question, topic="policy_check")

    # 3b. role: each person is asked, once, about the rules and approvals that belong to THEIR job as the brief titles it. Personas answer
    #     what their own role is about, and a generic question can miss the words that open it ("office", "accounts", "kitchen").
    state["stall"] = 0
    if not prior:
        role_area = AREA.get("office") or AREA.get("approval_limit") or areas[0]
        for person in people:
            title = _title(person)
            if not title or not more():
                continue
            ask(role_area, person,
                f"In your role as {title}: which customers or requests need special handling or an approval before we change a box or move money, and who approves?",
                topic="role")

    # 4. broadcast: facts are held by particular people, so an area whose answer depends on who is asked goes to everyone once
    state["stall"] = 0
    for area in areas:
        if not area.broadcast:
            continue
        area_words = stems(" ".join(area.words + area.questions[:1]))
        for person in holders(area):
            if not more():
                break
            if matrix.deferred(person["id"]):
                continue
            if scope.get(person["id"]) and not (scope[person["id"]] & area_words):
                continue   # they said what they can be asked about, and this area is not in it
            ask(area, person, area.questions[0])

    # 5. follow up only where a gap remains
    for round_no in (1, 2):
        for person, area_id, about in pointers[:]:
            pointers.remove((person, area_id, about))
            if more():
                ask(AREA.get(area_id, areas[0]), person, _follow_up(about), topic=area_id)
        for area in areas:
            if not matrix.asked_area(area.id) or matrix.is_resolved(area.id) or round_no >= len(area.questions) + 1:
                continue
            variant = area.questions[min(round_no, len(area.questions) - 1)]
            for person in [p for p in holders(area) if not matrix.deferred(p["id"])][:2]:
                if not more():
                    break
                ask(area, person, variant)
    # whoever was set aside for repeating itself is asked last, with what budget is left, for areas still open
    for area in areas:
        if matrix.is_resolved(area.id):
            continue
        for person in [p for p in holders(area) if matrix.deferred(p["id"])]:
            if total() >= max_questions:
                break
            ask(area, person, area.questions[0])

    mold = _build_mold(product_id, order_id, request_text, rows, matrix, areas, prior)
    snap = matrix.snapshot()
    snap["questions"] = {"used": total(), "max": max_questions, "per_area_limit": per_area, "per_topic": dict(used),
                         "limit_refusals": dict(refused), "stalled": state["stall"] >= STALL_LIMIT}
    _store(db, order_id, rows, "coverage", "matrix", "coverage", snap)
    with db.lock:
        db.conn.execute("INSERT INTO audit_events (kind,ref,detail,created_at) VALUES (?,?,?,?)",
                        ("discovery_coverage", order_id, json.dumps({"facts": len(snap["facts"]), "unresolved": snap["unresolved_areas"],
                                                                      "not_asked": snap["not_asked_areas"], "questions": total(),
                                                                      "repeats": snap["repeat_replies"],
                                                                      "duplicates_blocked": snap["duplicate_questions_blocked"]})[:1000], utcnow()))
    if conv_dir:
        Path(conv_dir).mkdir(parents=True, exist_ok=True)
        raw_by = {}
        for r in rows:
            if r[1] == "raw_reply" and str(r[3]).startswith("raw:"):
                try:
                    raw_by[str(r[3])[4:]] = json.loads(r[4])
                except (TypeError, ValueError):
                    pass
        qa = []
        for r in rows:
            entry = {"ref": f"qa:{r[0]}", "topic": r[1], "person": r[2], "question": r[3], "answer": r[4]}
            if r[1] not in EVIDENCE_TOPICS and r[4] is not None:
                entry["disclosure"] = is_rule(r[4])
                if str(r[0]) in raw_by:
                    entry["raw"] = raw_by[str(r[0])]
            qa.append(entry)
        report = {**discovery_report(mold), "questions_used": total(), "max_questions": max_questions, "per_area_limit": per_area,
                  "per_topic": dict(used), "limit_refusals": dict(refused), "people": [p["id"] for p in people]}
        Path(conv_dir, f"{order_id}.json").write_text(json.dumps(
            {"order_id": order_id, "product_id": product_id, "mold_version": mold.version, "client": brief.get("client"),
             "report": report, "matrix": snap, "qa": qa}, indent=1, default=str))
    return mold


def discovery_report(mold: Mold) -> dict:
    """What discovery actually established. `unknown` topics were never explored; `defaults` were asked and unanswered."""
    reqs = [r for r in mold.active_requirements() if r.kind != "order"]
    unknown = [r for r in reqs if r.unknown]
    defaults = [r for r in reqs if r.default is not None and not r.unknown]
    facts = [r for r in reqs if r.evidence and r.default is None and not r.unknown]
    status = "incomplete" if unknown else ("no_facts" if not facts else "ok")
    return {"status": status, "facts": len(facts), "defaults": [r.id for r in defaults],
            "unknown": [r.id for r in unknown], "unknown_topics": sorted({r.kind for r in unknown})}


def _build_mold(product_id, order_id, request_text, rows, matrix: Matrix, areas: list[Area], prior: Mold | None) -> Mold:
    """One requirement per DISTINCT fact (not per answer), each carrying every evidence ref that states it."""
    old_subjects = [(r.id, subject_of(r.text)) for r in (prior.active_requirements() if prior else ()) if r.kind != "order" and not r.unknown]
    suffix = f"-v{prior.version + 1}" if prior else ""
    reqs = [Requirement(f"REQ-ORDER{suffix}", request_text, "order", evidence=(f"order:{order_id}",),
                        decision_reason="client's stated request (untrusted text)")]
    pages: list[tuple[str, str]] = []
    for i, r in enumerate([row for row in rows if row[1] in {"policy_page", "kitchen_cutoff"} and row[4]
                           and row[4].strip() not in {"{}", "[]", "null", '{"value": null}'}], 1):  # an empty read states nothing
        text = _page_text(r[4])[:2000]
        if prior and _norm(text) in {_norm(p.text) for p in prior.requirements}:
            continue   # a page read again unchanged is the requirement already in the mold (possibly superseded), not a new one
        rid = f"REQ-policy_page-{i}{suffix}"
        pages.append((rid, text))
        reqs.append(Requirement(rid, text, "policy_page", evidence=(f"qa:{r[0]}",),
                                decision_reason="read from a client policy page or kitchen cutoff"))
    if prior and (request_text or "").strip():
        # the change order is how the client changes a rule: it replaces only the earlier rule about the same subject
        gone = tuple(rid for rid, subject in old_subjects if subject == subject_of(request_text))
        reqs.append(Requirement(f"REQ-change_order{suffix}", request_text.strip(), "change_management", evidence=(f"order:{order_id}",),
                                decision_reason="client's change order", supersedes=gone))
    counters: dict[str, int] = {}
    known = {_norm(r.text) for r in (prior.requirements if prior else ())}   # a restated or since-replaced rule is not a new requirement
    for fact in matrix.facts:
        if _norm(fact.text) in known:
            continue
        counters[fact.kind] = counters.get(fact.kind, 0) + 1
        gone = tuple(rid for rid, text in pages
                     if SUPERSEDES.search(fact.text) and text.split(":", 1)[0].strip().lower() and text.split(":", 1)[0].strip().lower() in fact.text.lower())
        sup = tuple(rid for rid, subject in old_subjects if subject == subject_of(fact.text))
        reqs.append(Requirement(f"REQ-{fact.kind}-{counters[fact.kind]}{suffix}", fact.text, fact.kind, evidence=tuple(dict.fromkeys(fact.evidence)),
                                decision_reason="answered by " + ", ".join(fact.personas), supersedes=tuple(dict.fromkeys(sup + gone))))
    asked_kinds = {a.kind for a in areas if matrix.asked_area(a.id) and any(c.get("status") != "error" for c in matrix.cells[a.id].values())}
    if not prior and not matrix.facts:
        # Nothing was disclosed. Every topic that was asked becomes an explicit, reviewable default; one never asked is UNKNOWN.
        for topic in (t for t in TOPICS if t in {a.kind for a in areas}):
            if topic in asked_kinds and topic in DEFAULTS:
                reqs.append(Requirement(f"REQ-{topic}-DEFAULT", DEFAULTS[topic], topic,
                                        default=Default(DEFAULTS[topic], "client gave no substantive answer", "may not match the client's real policy", True),
                                        decision_reason="default used"))
            else:
                reqs.append(Requirement(f"REQ-{topic}-UNKNOWN", f"UNKNOWN: {topic} was not explored; no answer and no default exist.", topic,
                                        decision_reason="not explored: question limit reached or every question failed", unknown=True))
    elif not prior:
        for area in areas:
            if not matrix.asked_area(area.id) or all(c.get("status") == "error" for c in matrix.cells[area.id].values()):
                reqs.append(Requirement(f"REQ-{area.id}-UNKNOWN", f"UNKNOWN: {area.id} was not explored; no answer and no default exist.", area.kind,
                                        decision_reason="not explored: question limit reached or every question failed", unknown=True))
    if prior:
        return prior.next_version([*prior.requirements, *reqs], f"change order {order_id}")
    return Mold(product_id, 1, tuple(reqs), f"initial mold from order {order_id}")


def _unmet(schemas: dict, tool: str, args: dict) -> list[str] | None:
    """Required arguments of `tool` that `args` lacks, per the runtime tools/list. None = not listed. [] = fine, or no listing available."""
    if not schemas:
        return []
    if tool not in schemas:
        return None
    return [k for k in (schemas[tool].get("required") or []) if args.get(k) in (None, "")]


def _read_policy_pages(db: Db, world, order_id: str, rows: list, arg: str = "page_id", schemas: dict | None = None):
    call = getattr(world, "call_tool", None)
    if not callable(call) or _unmet(schemas or {}, "policy_list", {}) != []:
        return  # not callable: not listed, or it needs arguments we have no source for
    try:
        listing = call("policy_list")
    except Exception:
        return
    pages = []
    if isinstance(listing, dict):
        pages = listing.get("pages") or listing.get("policies") or listing.get("value") or []
        if isinstance(pages, dict):
            pages = [{"id": k, **(v if isinstance(v, dict) else {})} for k, v in pages.items()]
    elif isinstance(listing, list):
        pages = listing
    seen = {_norm(r[3]) for r in rows}
    for page in pages[:12]:
        pid = str(page.get("page_id") or page.get("id") or "") if isinstance(page, dict) else str(page)
        if not pid:
            continue
        question = f"policy_read {pid}"
        if _norm(question) in seen:
            continue
        missing = _unmet(schemas or {}, "policy_read", {arg: pid})
        try:
            if missing is None or missing:
                raise ValueError("policy_read not callable per tools/list: " + ("not listed" if missing is None else "missing " + ",".join(missing)))
            body = json.dumps(call("policy_read", {arg: pid}))
            err = None
        except Exception as e:
            body, err = None, f"{type(e).__name__}: {str(e)[:160]}"
        with db.lock:
            cur = db.conn.execute(
                "INSERT OR IGNORE INTO discovery_log (order_id,topic,person_id,question,answer,error,asked_at) VALUES (?,?,?,?,?,?,?)",
                (order_id, "policy_page", "policy", question, body, err, utcnow()),
            )
            rid = cur.lastrowid
        rows.append((rid, "policy_page", "policy", question, body))
        seen.add(_norm(question))


def _page_text(body) -> str:
    text = str(body or "").strip()
    try:
        data = json.loads(text)
    except ValueError:
        return text
    if isinstance(data, dict):
        page = data.get("page") if isinstance(data.get("page"), dict) else data
        for key in ("text", "body", "content", "summary"):
            if isinstance(page.get(key), str) and page.get(key).strip():
                title = str(page.get("title") or "").strip()
                return f"{title}: {page[key]}".strip(": ")
        return json.dumps(data)
    return text


def _read_cutoffs(db: Db, world, order_id: str, rows: list, schemas: dict | None = None):
    call = getattr(world, "call_tool", None)
    if not callable(call) or _unmet(schemas or {}, "kitchen_get_cutoffs", {}) != []:
        return  # not callable: not listed, or it needs arguments we have no source for
    question = "kitchen_get_cutoffs"
    if any(_norm(r[3]) == _norm(question) for r in rows):
        return
    try:
        body = json.dumps(call("kitchen_get_cutoffs"))
        err = None
    except Exception:
        try:
            body = json.dumps(call("kitchen_get_cutoffs", {}))
            err = None
        except Exception as e:
            body, err = None, f"{type(e).__name__}: {str(e)[:160]}"
            if not body:
                return
    with db.lock:
        cur = db.conn.execute(
            "INSERT OR IGNORE INTO discovery_log (order_id,topic,person_id,question,answer,error,asked_at) VALUES (?,?,?,?,?,?,?)",
            (order_id, "kitchen_cutoff", "kitchen", question, body, err, utcnow()),
        )
        rid = cur.lastrowid
    rows.append((rid, "kitchen_cutoff", "kitchen", question, body))
