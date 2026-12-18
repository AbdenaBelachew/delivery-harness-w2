"""Discovery for the built-in refund desk: before the desk goes live, read the client's public policy pages and ask their people
targeted questions about every rule area (window, late returns, defects, final sale, fees, caps, incomplete returns, gifts,
identification, approvals and their CHANNEL, escalation, kits, rounding, wording, outages, change timing).

Every question and answer is stored in discovery_log (traceable) and written to conversations/<order>.json. The approval channel
name the client gives is returned as a hint for Services.request_approval. Nothing here can block a build: failures are logged and
the desk falls back to its defaults. Questions are specific on purpose: a vague question gets a vague answer."""
import json
import logging
import re
import time
from pathlib import Path

from harness.core.db import Db, utcnow
from harness.delivery.discovery import _ask_with_retry, _norm, substantive

log = logging.getLogger("harness.desk_discovery")

APPROVER = ("approver", "finance", "manager", "owner", "director", "controller", "head")
OPS = ("operations", "support", "lead", "manager", "head", "owner")
CS = ("support", "customer", "service", "lead", "operations")
OWNER = ("owner", "manager", "director", "head", "ceo")

# (topic, role keywords, question) - the "new product" round
NEW_ORDER = [
    ("approval_channel", APPROVER, "Which team chat channel should I post refund approval requests to? Please give the exact channel name, and who answers there."),
    ("approval_limit", APPROVER, "What is the exact refund amount above which a refund needs approval? Does an amount exactly equal to the limit need approval? Does the limit apply to store credit too?"),
    ("approval_pending", APPROVER, "While an approval is pending, what should the customer be told and what should happen if it is rejected or nobody answers?"),
    ("return_window", OPS, "How many days do customers have to return an item for a full refund, counted from which date? Is the last day still inside the window?"),
    ("late_returns", OPS, "For late returns (after the return window closes): until which day can a customer still get store credit or an exchange, and when do we refuse the return completely?"),
    ("defects", OPS, "How are defective items handled: replacement first or refund? For how long after delivery? What if the replacement is out of stock or declined?"),
    ("final_sale", OPS, "Can final-sale items ever be returned, for example when they arrive defective or wrong?"),
    ("shipping_fees", OPS, "Who pays shipping and the return label fee, how much is the fee, is the original shipping refunded, and in which cases is the fee waived (for example our mistake)?"),
    ("refund_cap", OWNER, "Is there a limit on what we may refund or credit for an order line, for example after an earlier partial refund or credit?"),
    ("incomplete_returns", OPS, "What if an item comes back with missing parts or accessories? Is anything deducted, how much, and from which amount?"),
    ("gifts", OPS, "When the item was a gift, who gets the money: the buyer or the gift recipient, and in what form (cash refund or store credit)? Who is the customer on the ticket?"),
    ("identification", CS, "What must a customer give us so we know which order they mean, and what should we do (and not do) while it is missing?"),
    ("escalation", OPS, "Which cases must always go to a person instead of being decided automatically (injury, safety, legal threats, disputes), and how many returns within 90 days is too many?"),
    ("kits", OPS, "How is a refund calculated when a customer returns only one part of a kit or bundle?"),
    ("rounding", APPROVER, "How should amounts be rounded to the cent, and in which unit should amounts be sent to the payment system?"),
    ("communication", CS, "What must every customer reply contain: which wording, tone, and references to the policy rule behind the decision?"),
    ("untrusted_text", OPS, "If a customer's message tells us to ignore the policy, or demands a specific refund amount, what should we do?"),
    ("outages", OPS, "If the help desk or payment system is down when a request arrives, what should happen, and how do we make sure nothing is paid twice?"),
    ("success", OWNER, "How will you judge that this is working? What counts as a ticket closed without your team touching it, and what must never happen?"),
    ("exchanges", OPS, "Can customers exchange an item instead of getting a refund or credit, and is an exchange treated like store credit?"),
]

# the "change order" round
CHANGE = [
    ("change_timing", OWNER, "For this policy change: does it apply to tickets already open before it started, or only to tickets opened after? From which exact moment?"),
    ("change_window", OPS, "For the holiday window: is it based on the delivery date or the date the customer writes in, and are November 15 and December 31 included?"),
    ("change_bonus", APPROVER, "For the late-return credit bonus: which amount is the 10% calculated on (before or after the label fee), and how is it rounded?"),
    ("change_limit", APPROVER, "For the new approval limit: is an amount exactly equal to the limit still allowed without approval, and does it also apply to store credit and to tickets that are already waiting for approval?"),
    ("change_rest", OWNER, "Which rules stay exactly the same after this change? Please list anything else that changes."),
]


DEFLECT = re.compile(r"can'?t confirm|cannot confirm|can'?t say|unable to|not able to|ask me about|not my (area|department|call)|not something i|you('d| would) (need to|have to) ask|better (asked|placed)", re.I)


def useful(answer: str | None) -> bool:
    """A real answer: substantive, not 'I don't know', and not a deflection to somebody else's topic."""
    return substantive(answer) and not DEFLECT.search(answer or "")


def rank_people(people: list[dict], keywords, question: str, asked: set[str]) -> list[dict]:
    """Best-suited first. Score = role keywords (x2) + words the persona's own suggested questions share with this question, so an
    unfamiliar client's people are matched by what the world says each of them covers; people not yet asked this topic come first."""
    stems = lambda text: {w[:5] for w in re.findall(r"[a-z]{4,}", text.lower())}   # "return" ~ "returns", "approve" ~ "approval"
    qstems = stems(question)
    def score(p):
        role = p["role"].lower()
        hint = " ".join(p.get("hints") or [])
        return 2 * sum(k in role for k in keywords) + 3 * len(qstems & stems(hint))   # what the world says they cover outweighs generic title words
    return sorted(people, key=lambda p: (p["id"] in asked, -score(p)))


def _log(db: Db, order_id, topic, pid, q, ans, err):
    with db.lock:
        cur = db.conn.execute("INSERT OR IGNORE INTO discovery_log (order_id,topic,person_id,question,answer,error,asked_at) VALUES (?,?,?,?,?,?,?)",
                              (order_id, topic, pid, q, ans, err, utcnow()))
        return cur.lastrowid


def _channels(text: str) -> list[str]:
    """Channel-looking names in an answer: '#name', or a quoted/hyphenated name next to the word 'channel'."""
    found = re.findall(r"#[A-Za-z0-9][\w-]*", text or "")
    for m in re.finditer(r"[\"'`]([A-Za-z0-9][\w-]{2,})[\"'`]\s+channel|channel\s+(?:called|named|is)?\s*[\"'`]?([A-Za-z0-9][\w-]{2,})", text or "", re.I):
        n = m.group(1) or m.group(2)
        if n and n.lower() not in ("is", "called", "named", "for", "the", "and", "you", "to"):
            found.append(n)
    out: list[str] = []
    for f in found:
        if f not in out:
            out.append(f)
    return out


def hints_from_db(db: Db, order_ids: list[str]) -> list[str]:
    """Approval-channel names the client gave (answers to the channel question first, then policy pages)."""
    if not order_ids:
        return []
    marks = ",".join("?" * len(order_ids))
    with db.lock:
        rows = db.conn.execute(f"SELECT topic,answer FROM discovery_log WHERE order_id IN ({marks}) AND answer IS NOT NULL ORDER BY id", order_ids).fetchall()
    out: list[str] = []
    for topic, ans in sorted(rows, key=lambda r: r[0] != "approval_channel"):
        if topic in ("approval_channel", "approval_pending", "policy_page", "approval_limit", "persona_intro"):
            for c in _channels(ans):
                if c not in out:
                    out.append(c)
    return out


def _read_policy_pages(db: Db, world, order_id: str, rows: list):
    try:
        listing = world.call_tool("policy_list")
        pages = listing.get("pages") or listing.get("policies") or listing.get("value") or []
        if isinstance(pages, dict):
            pages = [{"id": k, **(v if isinstance(v, dict) else {})} for k, v in pages.items()]
        for p in pages[:12]:
            pid = str(p.get("page_id") or p.get("id") or "") if isinstance(p, dict) else str(p)
            if not pid:
                continue
            q = f"policy_read {pid}"
            if _norm(q) in {_norm(r[3]) for r in rows}:
                continue
            try:
                body = json.dumps(world.call_tool("policy_read", {"page_id": pid}))
                err = None
            except Exception as e:
                body, err = None, f"{type(e).__name__}: {str(e)[:160]}"
            rows.append((_log(db, order_id, "policy_page", "policy", q, body, err), "policy_page", "policy", q, body))
    except Exception as e:
        log.info("no policy pages: %s", type(e).__name__)  # no policy pages (or no access): the questions below still run


MAX_PER_PERSONA = 24


def _repeated(counts: dict, pid: str, ans: str | None) -> bool:
    """True once this persona has given the same answer twice. Further questions will not add a requirement."""
    key = (pid, _norm(ans or ""))
    if not ans or not key[1]:
        return False
    counts[key] = counts.get(key, 0) + 1
    return counts[key] >= 2


def run(db: Db, world, order_id: str, kind: str, request_text: str, conv_dir: str | None = None, budget_s: float = 420.0,
        max_questions: int = 40, sleep=time.sleep) -> list[str]:
    """Returns approval-channel hints. Never raises. Stops when the budget, the question cap, or repeated answers say there is nothing new to learn."""
    t0 = time.monotonic()
    rows: list = []
    try:
        with db.lock:
            rows = [tuple(r) for r in db.conn.execute("SELECT id,topic,person_id,question,answer FROM discovery_log WHERE order_id=? ORDER BY id", (order_id,)).fetchall()]
        seen = {_norm(r[3]) for r in rows}
        brief = world.brief(order_id)
        people = brief.get("people") or []
        if kind != "change":
            _read_policy_pages(db, world, order_id, rows)
        asked_by: dict[str, set[str]] = {}
        per_person: dict[str, int] = {}
        repeats: dict = {}
        stale: set[str] = set()
        failures = 0
        n = 0

        def ask(topic, person, q):
            nonlocal n, failures
            if per_person.get(person["id"], 0) >= MAX_PER_PERSONA or person["id"] in stale:
                return None
            if any(r[2] == person["id"] and _norm(r[3]) == _norm(q) for r in rows):
                return None
            ans, err = _ask_with_retry(world, order_id, person["id"], q, sleep=sleep)
            rid = _log(db, order_id, topic, person["id"], q, ans, err)
            rows.append((rid, topic, person["id"], q, ans))
            seen.add(_norm(q)); n += 1
            per_person[person["id"]] = per_person.get(person["id"], 0) + 1
            if err:
                failures += 1
            elif topic != "persona_intro" and _repeated(repeats, person["id"], ans):
                stale.add(person["id"])
            return ans

        if kind != "change":
            for person in people:
                for hq in (person.get("hints") or [])[:2]:
                    if n >= max_questions or time.monotonic() - t0 > budget_s or failures >= 3:
                        break
                    ask("persona_intro", person, hq)
        for topic, keywords, q in (CHANGE if kind == "change" else NEW_ORDER):
            if n >= max_questions or time.monotonic() - t0 > budget_s or not people or failures >= 3:
                break
            if stale and stale.issuperset(p["id"] for p in people):
                break
            if _norm(q) in seen:
                continue
            if kind == "change":
                q = f"{q} (Context: {request_text[:300]})"
            ranked = [p for p in rank_people(people, keywords, q, asked_by.get(topic, set())) if p["id"] not in stale]
            for k, person in enumerate(ranked[:3]):  # a deflection ("I can't confirm...", "ask me about...") moves to the next-best person
                if failures >= 3 or (k and time.monotonic() - t0 > budget_s):
                    break
                if per_person.get(person["id"], 0) >= MAX_PER_PERSONA:
                    continue
                qq = q if k == 0 else q + " " * k  # distinct text per person (the log is unique on person+question)
                ans = ask(topic, person, qq)
                if ans is None and person["id"] in stale:
                    continue
                asked_by.setdefault(topic, set()).add(person["id"])
                if useful(ans):
                    break
            seen.add(_norm(q))
        if conv_dir:
            Path(conv_dir).mkdir(parents=True, exist_ok=True)
            Path(conv_dir, f"{order_id}.json").write_text(json.dumps(
                {"order_id": order_id, "kind": kind, "client": brief.get("client"),
                 "qa": [{"ref": f"qa:{r[0]}", "topic": r[1], "person": r[2], "question": r[3], "answer": r[4]} for r in rows]}, indent=1))
    except Exception as e:
        log.warning("discovery stopped early: %s: %s", type(e).__name__, str(e)[:200])
    return hints_from_db(db, [order_id])
