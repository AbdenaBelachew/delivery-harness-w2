"""Regression tests for the defects in docs/week2/LARKSPUR_PANTRY_DISCOVERY_AUDIT.md.

These tests were strict xfails that documented CONFIRMED defects (audit sections 3 and 5); the fixes landed, so the markers are
gone and they now guard against regression. Fake personas below deflect like the observed live ones; the
'swap' trigger for the fact holder is a HYPOTHESIS taken from the ATIF (f-202 came only from Declan on questions that mention swaps).
They do not prove a live Sim Hours discovery score."""
import json
from pathlib import Path

import pytest

from harness.core.db import Db
from harness.delivery.discovery import TOPICS, discover
from harness.delivery.mold import Mold, Requirement
from harness.delivery.world_mcp import HELPER
from harness.verification.examiner import CheckResult, release_gate

REQUEST = (
    "Customers write to us to skip, pause, cancel, change addresses, swap meals and complain about missing or spoiled items. "
    "Build a box desk that handles these tickets end to end in our systems and keeps the kitchen and accounts right. Talk to the team."
)
PEOPLE = [("roisin", "Customer care lead"), ("declan", "Kitchen operations"), ("aoife", "Accounts"), ("tomas", "Office accounts")]
CHATTER = {
    "roisin": "Most tickets are skips, pauses and address changes; a few are complaints.",
    "declan": "At 09:00: The packing list for Monday changed late twice this month.",
    "aoife": "At 09:00: Refunds and store credit both went up this month in the accounts.",
    "tomas": "About twenty office customers order every week.",
}
RULE = "Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer."
PERSONA_IDS = {p for p, _ in PEOPLE}


class DeflectingWorld:
    """Four personas that deflect everything; `holder` alone returns RULE when asked about swaps or allergens."""

    def __init__(self, holder=None):
        self.holder, self.asked = holder, []

    def brief(self, order_id):
        return {"client": "Larkspur Pantry", "summary": "box desk", "people": [{"id": i, "name": i, "role": r} for i, r in PEOPLE]}

    def call_tool(self, name, args=None):
        return {"pages": []} if name == "policy_list" else {}

    def ask(self, order_id, person_id, question):
        self.asked.append((person_id, question))
        if person_id == self.holder and ("swap" in question.lower() or "allergen" in question.lower()):
            return RULE
        return CHATTER[person_id]


def _run(world, max_questions=60):
    db = Db()
    with db.lock:
        db.conn.execute("INSERT INTO orders VALUES (?,?,?,?,?,?)", ("o1", "new", "queued", "{}", "t", "t"))
    mold = discover(db, world, "o1", "p", REQUEST, max_questions=max_questions, client="Larkspur Pantry")
    rows = db.conn.execute("select topic,person_id,question,answer from discovery_log").fetchall()
    return db, mold, rows


def _persona_rows(rows):
    return [r for r in rows if r[1] in PERSONA_IDS]


# ---------------------------------------------------------------- D1, D3: fact holders must be reachable
@pytest.mark.parametrize("holder", ["roisin", "declan", "aoife", "tomas"])
def test_fact_holder_is_reached_whoever_it_is(holder):
    _, mold, rows = _run(DeflectingWorld(holder))
    assert any(r[1] == holder and RULE in (r[3] or "") for r in rows), "the only persona holding the rule was never asked the right question"
    assert any(RULE in r.text for r in mold.requirements)


# ---------------------------------------------------------------- D2: budget and topic breadth
def test_every_topic_is_asked_before_any_topic_repeats():
    _, _, rows = _run(DeflectingWorld())
    asked_topics = {r[0] for r in _persona_rows(rows)}
    from harness.delivery.coverage import AREAS
    ids = {a.id for a in AREAS}
    assert ids <= asked_topics, f"never asked: {sorted(ids - asked_topics)}"


def test_question_budget_is_not_spent_on_repeats():
    """Broadcast legitimately sends one text to several personas. A repeat is the same text to the SAME persona, or whitespace padding."""
    _, _, rows = _run(DeflectingWorld())
    persona = _persona_rows(rows)
    pairs = [(r[1], " ".join((r[2] or "").lower().split())) for r in persona]
    assert len(set(pairs)) == len(pairs), "a persona was asked the same question twice"
    assert not any(r[2] != r[2].strip() or "  " in r[2] for r in persona), "padded duplicate question text"
    assert len(persona) <= 60


# ---------------------------------------------------------------- D6, D7: raw evidence is kept
def test_discovery_persists_raw_view_and_replies():
    _, _, rows = _run(DeflectingWorld())
    assert any(r[0] == "view" for r in rows), "the raw view payload is not recorded in discovery_log"


# ---------------------------------------------------------------- D9: live desk argument filling against real schemas
FIXTURE = Path(__file__).parent / "fixtures" / "world_tools.json"


class FixtureWorld:
    """Real tools/list schemas (contract-check world, NOT Larkspur) with a tiny scripted back end."""

    def __init__(self, customer):
        data = json.loads(FIXTURE.read_text())
        self.tools = data.get("tools", data) if isinstance(data, dict) else data
        self.customer, self.calls = customer, []

    def list_tools(self):
        return self.tools

    def call_tool(self, name, arguments=None):
        self.calls.append((name, dict(arguments or {})))
        if name == "helpdesk_get_ticket":
            return {"ticket_id": "T-1", "customer_id": self.customer, "order_id": "O-1", "text": "the soup was missing"}
        if name == "payments_get_order":
            return {"order_id": "O-1", "customer": self.customer, "delivered_on": "2026-03-09",
                    "lines": [{"line_id": "L1", "name": "Soup", "amount": 1200}]}
        if name == "teamchat_request_approval":
            return {"approval_id": "A-1"}
        return {"ok": True}

    def args(self, tool):
        return [a for n, a in self.calls if n == tool]


def _live(monkeypatch, world, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WORLD_MCP_URL", "https://world.example/mcp")
    monkeypatch.setenv("WORLD_APP_TOKEN", "app-tok")
    ns = {}
    exec(HELPER, ns)
    ns["list_tools"], ns["call_tool"] = world.list_tools, world.call_tool
    return ns["handle_live"](
        {"request_id": "r1", "kind": "ticket.created", "ticket_id": "T-1", "order_id": "O-1", "virtual_now": "2026-03-10T09:00:00Z"},
        "", "missing", "The Larkspur Pantry team", "", ["Office customers (customer ids starting office-) need my approval in #office-orders first.",
         "Refunds of \u20ac300.00 or more need my approval in #accounts."],
    )


@pytest.mark.parametrize("customer,tool,argument", [("office-3", "teamchat_request_approval", "subject"), ("c-9", "payments_refund", "line_id")])
def test_live_desk_fills_required_subject_and_line_id(monkeypatch, tmp_path, customer, tool, argument):
    world = FixtureWorld(customer)
    _live(monkeypatch, world, tmp_path)
    calls = world.args(tool)
    assert calls and argument in calls[0], f"{tool} was never called with {argument}"


def test_live_desk_names_the_missing_argument_instead_of_world_unavailable(monkeypatch, tmp_path):
    """Two product lines and a ticket that names neither: the line cannot be chosen, so nothing is refunded and the gap is named."""
    class TwoLines(FixtureWorld):
        def call_tool(self, name, arguments=None):
            if name == "helpdesk_get_ticket":
                self.calls.append((name, dict(arguments or {})))
                return {"ticket_id": "T-1", "customer_id": self.customer, "order_id": "O-1", "text": "something was missing"}
            if name == "payments_get_order":
                self.calls.append((name, dict(arguments or {})))
                return {"order_id": "O-1", "customer": self.customer, "delivered_on": "2026-03-09",
                        "lines": [{"line_id": "L1", "name": "Soup", "paid": 1200}, {"line_id": "L2", "name": "Stew", "paid": 900}]}
            return super().call_tool(name, arguments)

    world = TwoLines("c-9")
    reply = _live(monkeypatch, world, tmp_path)
    body = reply["body"]
    assert reply["status"] == "deferred" and body["reason"] == "missing_required_argument"
    assert body["tool"] == "payments_refund" and "line_id" in body["missing"]
    assert not world.args("payments_refund"), "money must not move with an unresolved line"


# ---------------------------------------------------------------- D11: the gate does block a discovered rule that has no check
def test_gate_blocks_a_discovered_rule_with_no_covering_check():
    mold = Mold("p", 1, (
        Requirement("REQ-persona_hint-1", RULE, "persona_hint", evidence=("qa:1",)),
        Requirement("REQ-security-DEFAULT", "Identify the customer.", "security", evidence=("qa:2",)),
    ))
    results = [CheckResult("sec", "security", ("REQ-security-DEFAULT",), True, critical=True)]
    decision = release_gate(mold, results)
    assert not decision.approved
    assert "requirement not covered: REQ-persona_hint-1" in decision.reasons
