"""Discovery coverage, budgets, context, evidence and unknown-requirement integrity (approved implementation, parts A, B, D).

Fake personas here deflect like the observed live ones. They do NOT reveal or prove the grader's seven hidden requirements."""
import json

from harness.core.db import Db
from harness.delivery.coverage import AREAS
from harness.delivery.discovery import (MAX_QUESTIONS, discover, discovery_report, redact_evidence)

AREA_IDS = tuple(a.id for a in AREAS)
BROADCAST = tuple(a.id for a in AREAS if a.broadcast)
from harness.delivery.mold import Mold, Requirement
from harness.verification.examiner import CheckResult, release_gate
from harness.verification.independent_examiner import mold_checks

from test_discovery_audit_regressions import CHATTER, PEOPLE, PERSONA_IDS, REQUEST, RULE, DeflectingWorld


def _db(order="o1"):
    db = Db()
    with db.lock:
        db.conn.execute("INSERT INTO orders VALUES (?,?,?,?,?,?)", (order, "new", "queued", "{}", "t", "t"))
    return db


def _persona_rows(db):
    return [r for r in db.conn.execute("select topic,person_id,question,answer from discovery_log").fetchall() if r[1] in PERSONA_IDS]


# ---------------------------------------------------------------- A1: fact holders are never retired
def test_a_persona_that_deflected_early_is_still_asked_later_topics():
    db, world = _db(), DeflectingWorld()
    discover(db, world, "o1", "p", REQUEST, client="Larkspur Pantry")
    topics_by_person = {}
    for topic, person, _, _ in _persona_rows(db):
        topics_by_person.setdefault(person, set()).add(topic)
    for person in PERSONA_IDS:
        assert len(topics_by_person[person] & set(AREA_IDS)) >= 3, (person, sorted(topics_by_person[person]))


# ---------------------------------------------------------------- A2: broadcast to all eligible personas
def test_key_questions_go_to_every_persona_when_ownership_is_unknown():
    db = _db()
    discover(db, DeflectingWorld(), "o1", "p", REQUEST, client="Larkspur Pantry")
    rows = _persona_rows(db)
    assert BROADCAST
    for topic in BROADCAST:
        asked = {p for t, p, _, _ in rows if t == topic}
        assert asked == PERSONA_IDS, f"{topic}: only {sorted(asked)} were asked"


# ---------------------------------------------------------------- A3, A4: per-topic budget and the global hard limit
def test_per_topic_limit_is_a_hard_limit_and_leaves_room_for_every_topic():
    db = _db()
    discover(db, DeflectingWorld(), "o1", "p", REQUEST, client="Larkspur Pantry", topic_limit=3)
    counts = {}
    for topic, *_ in _persona_rows(db):
        counts[topic] = counts.get(topic, 0) + 1
    assert all(counts.get(t, 0) <= 3 for t in AREA_IDS), counts
    assert all(counts.get(t, 0) >= 1 for t in AREA_IDS), f"never asked: {[t for t in AREA_IDS if not counts.get(t)]}"


def test_global_question_limit_holds_and_is_spread_across_topics():
    for limit in (5, 12, 25, 60):
        db = _db()
        discover(db, DeflectingWorld(), "o1", "p", REQUEST, client="Larkspur Pantry", max_questions=limit)
        assert len(_persona_rows(db)) <= limit, limit
    assert MAX_QUESTIONS == 60
    db = _db()
    discover(db, DeflectingWorld(), "o1", "p", REQUEST, client="Larkspur Pantry", max_questions=25)
    topics = {t for t, *_ in _persona_rows(db)}
    assert len(topics & set(AREA_IDS)) >= 5, "a small budget must still touch many topics, not exhaust one"


# ---------------------------------------------------------------- A5: repeats cost nothing
def test_re_running_discovery_asks_nothing_new_and_spends_no_budget():
    db, world = _db(), DeflectingWorld()
    discover(db, world, "o1", "p", REQUEST, client="Larkspur Pantry")
    first = len(world.asked)
    discover(db, world, "o1", "p", REQUEST, client="Larkspur Pantry")
    assert len(world.asked) == first
    pairs = [(p, " ".join(q.lower().split())) for p, q in world.asked]
    assert len(set(pairs)) == len(pairs)


# ---------------------------------------------------------------- A6: context-preserving questions
def test_questions_are_focused_single_concerns_and_never_carry_the_request_prose_or_a_vocabulary_dump():
    """Run 01a29025 appended every scenario word to every question and one persona answered all of them with one line."""
    world = DeflectingWorld()
    discover(_db(), world, "o1", "p", REQUEST, client="Larkspur Pantry")
    assert world.asked
    assert not any("Context:" in q for _, q in world.asked)
    assert not any(REQUEST[:60] in q for _, q in world.asked), "the whole request must not be pasted into questions"
    assert all(len(q) <= 300 for _, q in world.asked)
    pairs = [(p, " ".join(q.lower().split())) for p, q in world.asked]
    assert len(set(pairs)) == len(pairs)


# ---------------------------------------------------------------- A7: evidence persistence and redaction
class EvidenceWorld(DeflectingWorld):
    TOOLS = [{"name": "policy_list", "inputSchema": {"type": "object", "properties": {}}},
             {"name": "policy_read", "inputSchema": {"type": "object", "properties": {"slug": {"type": "string"}}, "required": ["slug"]}}]

    def brief(self, order_id):
        base = super().brief(order_id)
        base["raw"] = {"clock": "2026-03-09T09:00:00Z", "factory_token": "tok-super-secret-1", "note": "Authorization: Bearer abcdefghijklmnop12345",
                       "people": base["people"], "evidence": ["welcome pack"]}
        return base

    def list_tools(self):
        return self.TOOLS

    def call_tool(self, name, args=None):
        if name == "policy_list":
            return {"pages": [{"page_id": "swaps"}]}
        if name == "policy_read":
            self.read_args = dict(args or {})
            return {"page": {"title": "Swaps", "text": "A swap must keep the declared allergen list unchanged."}}
        return {}

    def ask_detail(self, order_id, person_id, question):
        text = self.ask(order_id, person_id, question)
        return text, {"reply": text, "persona_id": person_id, "fact_ids_disclosed": ["f-x"], "api_key": "sk-abcdefghijklmnop"}


def test_raw_view_tool_schemas_and_raw_replies_are_persisted_redacted_and_attributed(tmp_path):
    db, world = _db(), EvidenceWorld("declan")
    discover(db, world, "o1", "p", REQUEST, client="Larkspur Pantry", conv_dir=str(tmp_path))
    rows = {r[0]: r for r in db.conn.execute("select topic,person_id,question,answer from discovery_log") if r[0] in {"view", "tool_schemas"}}
    assert "welcome pack" in rows["view"][3] and "tok-super-secret-1" not in rows["view"][3] and "abcdefghijklmnop12345" not in rows["view"][3]
    assert "policy_read" in rows["tool_schemas"][3] and "slug" in rows["tool_schemas"][3]
    assert world.read_args == {"slug": "swaps"}, "policy_read must use the argument name from tools/list"
    raw = db.conn.execute("select person_id,answer from discovery_log where topic='raw_reply'").fetchall()
    assert raw and {p for p, _ in raw} <= PERSONA_IDS
    assert all("sk-abcdefghijklmnop" not in a and "f-x" in a for _, a in raw)
    saved = json.loads((tmp_path / "o1.json").read_text())
    assert saved["report"]["questions_used"] <= 60 and "per_topic" in saved["report"]
    answered = [q for q in saved["qa"] if q.get("raw")]
    assert answered and all(q["person"] in PERSONA_IDS and q["raw"]["api_key"] == "<redacted>" for q in answered)
    assert any(q.get("disclosure") for q in saved["qa"] if q["person"] == "declan")


def test_redact_evidence_handles_nesting_and_leaves_normal_text():
    out = redact_evidence({"a": {"webhook_secret": "x", "ok": "Refunds within 7 days"}, "b": ["Bearer abcdefghijkl", 5]})
    assert out == {"a": {"webhook_secret": "<redacted>", "ok": "Refunds within 7 days"}, "b": ["<redacted>", 5]}


def test_every_disclosure_keeps_its_persona_attribution():
    db, world = _db(), DeflectingWorld("declan")
    mold = discover(db, world, "o1", "p", REQUEST, client="Larkspur Pantry")
    holders = [r for r in mold.requirements if RULE in r.text]
    assert holders and all("declan" in r.decision_reason and r.evidence for r in holders)
    for r in mold.requirements:
        if r.kind != "order" and r.evidence and r.evidence[0].startswith("qa:") and r.kind != "policy_page":
            assert r.decision_reason.startswith("answered by ")


# ---------------------------------------------------------------- B: unknown stays unknown, and blocks release
def _tiny_budget_mold():
    db = _db()
    return discover(db, DeflectingWorld(), "o1", "p", REQUEST, client="Larkspur Pantry", max_questions=4)


def test_unexplored_topics_become_explicit_unknown_requirements_not_defaults():
    mold = _tiny_budget_mold()
    unknown = [r for r in mold.requirements if r.unknown]
    assert unknown and all(r.default is None and not r.evidence for r in unknown)
    assert not mold.validate()
    report = discovery_report(mold)
    assert report["status"] == "incomplete" and report["unknown_topics"]
    assert not any(r.default is not None and r.kind in report["unknown_topics"] for r in mold.requirements)


def test_unknown_requirements_survive_serialisation():
    mold = _tiny_budget_mold()
    again = Mold.from_json(mold.to_json())
    assert [r.id for r in again.requirements if r.unknown] == [r.id for r in mold.requirements if r.unknown]


def test_incomplete_discovery_blocks_release_even_when_every_check_passes():
    mold = _tiny_budget_mold()
    ids = tuple(r.id for r in mold.active_requirements() if r.kind != "order")
    results = [CheckResult("all", "functional", ids, True), CheckResult("sec", "security", (), True, critical=True),
               CheckResult("money", "money", (), True, runs=2)]
    decision = release_gate(mold, results)
    assert not decision.approved
    assert any(reason.startswith("requirement unknown (discovery incomplete)") for reason in decision.reasons)


def test_deterministic_checks_never_cover_or_default_an_unknown_requirement():
    mold = _tiny_budget_mold()
    unknown_ids = {r.id for r in mold.requirements if r.unknown}
    covered = {c for check in mold_checks(mold) for c in check["covers"]}
    assert unknown_ids and not (unknown_ids & covered)


def test_a_discovered_rule_without_a_covering_check_still_blocks_release():
    mold = Mold("p", 1, (Requirement("REQ-persona_hint-1", RULE, "persona_hint", evidence=("qa:1",)),))
    decision = release_gate(mold, [CheckResult("sec", "security", (), True, critical=True), CheckResult("m", "money", (), True, runs=2),
                                   CheckResult("f", "functional", (), True)])
    assert "requirement not covered: REQ-persona_hint-1" in decision.reasons


def test_asked_but_unanswered_topics_remain_explicit_releasable_defaults():
    """The contract-check shop answers only chatter. Those topics were explored, so they stay DEFAULT (not unknown)."""
    class Chatter(DeflectingWorld):
        def ask(self, order_id, person_id, question):
            return "This is a quick check of your harness. Ask me anything."

    mold = discover(_db(), Chatter(), "o1", "p", REQUEST, client="Larkspur Pantry")
    report = discovery_report(mold)
    assert report["status"] == "no_facts" and not report["unknown"] and report["defaults"]


def test_nothing_in_this_suite_claims_the_hidden_requirements_were_found():
    """Guard for the report: the fakes only prove the mechanism. CHATTER personas never state the allergen rule on their own."""
    mold = discover(_db(), DeflectingWorld(holder=None), "o1", "p", REQUEST, client="Larkspur Pantry")
    assert not any(RULE in r.text for r in mold.requirements) and CHATTER and PEOPLE
