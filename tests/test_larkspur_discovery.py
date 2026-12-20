"""Coverage-driven discovery against a Larkspur-shaped keyword-persona double (tests/larkspur_sim.py).

These prove harness MECHANICS: every concern is put to someone, questions are focused and never repeated, a fact is established
only from a persona's reply and carries evidence refs, unresolved areas stay visibly unresolved. They do NOT prove which seven
requirements the grader holds, and they say nothing about a live Sim Hours score."""
import json
import re

from harness.core.db import Db
from harness.delivery.coverage import AREAS, Matrix, is_rule, similar, subject_of
from harness.delivery.discovery import discover, discovery_report
from larkspur_sim import CUTOFF, FACTS, LarkspurSim, MISSING, OFFICE, THRESHOLD, SIGNATURE, ALLERGEN

REQUEST = ("Customers write to us to skip, pause, cancel, change addresses, swap meals and complain about missing or spoiled items. "
           "Build a box desk that handles these tickets end to end in our systems and keeps the kitchen and accounts right.")


def _db(oid="o1"):
    db = Db()
    with db.lock:
        db.conn.execute("INSERT INTO orders VALUES (?,?,?,?,?,?)", (oid, "new", "queued", "{}", "t", "t"))
    return db


def _run(world=None, tmp_path=None, **kw):
    db, world = _db(), world or LarkspurSim()
    mold = discover(db, world, "o1", "p", REQUEST, conv_dir=str(tmp_path) if tmp_path else None, **kw)
    return db, world, mold


def test_every_candidate_fact_is_established_within_the_sixty_question_budget(tmp_path):
    db, world, mold = _run(tmp_path=tmp_path)
    assert len(world.asked) <= 60
    texts = " ".join(r.text for r in mold.requirements)
    for name, fact in FACTS.items():
        assert fact in texts, f"fact not established: {name}"
    # each established fact is its own requirement, attributed and evidenced; nothing is a default or unknown
    stated = [r for r in mold.requirements if r.decision_reason.startswith("answered by ")]
    assert len(stated) >= len(FACTS)
    assert all(r.evidence and all(e.startswith("qa:") for e in r.evidence) for r in stated)
    assert not any(r.unknown for r in mold.requirements) and not mold.validate()
    assert discovery_report(mold)["status"] == "ok"


def test_the_threshold_that_the_vocabulary_dump_approach_missed_is_reached():
    """Run 01a29025 appended every scenario word to every question; the keyword persona then answered the 'missing' line for all of
    them and the EUR 300 approval rule was never stated. The focused approval question reaches it."""
    old_style = ("Which actions need a human's approval? Context: skip, pause, cancel, address, swap, missing, spoiled, refund, credit.")
    assert LarkspurSim().ask("o1", "aoife", old_style) == MISSING
    _, world, mold = _run()
    assert THRESHOLD in " ".join(r.text for r in mold.requirements)


def test_no_persona_is_asked_the_same_question_twice_or_a_paraphrase_of_it():
    _, world, _ = _run()
    by_person = {}
    for pid, q in world.asked:
        assert q == q.strip() and len(q) <= 300
        for earlier in by_person.setdefault(pid, []):
            assert q != earlier and not similar(q, earlier), (pid, q, earlier)
        by_person[pid].append(q)


def test_questions_go_to_a_relevant_persona_first():
    _, world, _ = _run()
    first = {}
    for pid, q in world.asked:
        first.setdefault(q, pid)
    pick = lambda needle: [pid for q, pid in first.items() if needle in q.lower()]
    assert pick("packing cutoffs")[0] == "declan" and pick("packing report")[0] == "declan"
    assert pick("skip their next box")[0] == "roisin"
    assert pick("swap one of their meals")[0] == "declan"
    assert pick("was missing from their box")[0] == "aoife"


def test_a_question_that_gets_no_answer_does_not_establish_a_requirement(tmp_path):
    """Asking is not knowing: when nobody states the EUR 300 rule, the report says the approval area is open."""
    db, world, mold = _run(LarkspurSim(drop={THRESHOLD}), tmp_path=tmp_path)
    texts = " ".join(r.text for r in mold.requirements)
    assert "300" not in texts
    saved = json.loads((tmp_path / "o1.json").read_text())
    # the role question can legitimately surface a DIFFERENT approval rule (office customers); what must stay unestablished is the amount
    assert not re.search(r"[\u20ac$]\s*\d", texts)
    assert all(a not in saved["matrix"]["not_asked_areas"] for a in ("approval_limit", "cutoff", "missing"))


def test_coverage_matrix_is_persisted_with_every_area_and_a_budget_summary(tmp_path):
    db, world, _ = _run(tmp_path=tmp_path)
    saved = json.loads((tmp_path / "o1.json").read_text())
    assert set(saved["matrix"]["areas"]) == {a.id for a in AREAS}
    assert saved["matrix"]["questions"]["used"] == len(world.asked) <= 60
    assert db.conn.execute("select count(*) from discovery_log where topic='coverage'").fetchone()[0] == 1
    assert db.conn.execute("select count(*) from audit_events where kind='discovery_coverage'").fetchone()[0] == 1


def test_real_reads_come_before_questions_and_are_read_only():
    _, world, _ = _run()
    names = [n for n, _ in world.calls]
    assert names[:2] == ["policy_list", "policy_read"] or "policy_list" in names[:3]
    assert "kitchen_get_cutoffs" in names
    write_tools = {"payments_refund", "subscription_skip", "subscription_pause", "subscription_swap", "orders_update_address",
                   "teamchat_request_approval", "helpdesk_reply", "helpdesk_set_status", "kitchen_file_packing_report"}
    assert not write_tools & set(names), "discovery must only read"
    assert len([n for n in names if n in {"helpdesk_search", "helpdesk_get_ticket", "orders_get", "payments_get", "orders_get_subscription"}]) <= 12


def test_the_stale_policy_page_is_superseded_by_the_person_who_says_it_is_out_of_date():
    _, _, mold = _run()
    stale = next(r for r in mold.requirements if r.kind == "policy_page" and "48 hours" in r.text)
    current = next(r for r in mold.requirements if CUTOFF in r.text)
    assert stale.id in current.supersedes
    assert stale.id not in {r.id for r in mold.active_requirements()}


def test_re_running_with_the_same_order_replays_from_the_log_and_asks_nothing_new():
    db, world, _ = _run()
    first = len(world.asked)
    discover(db, world, "o1", "p", REQUEST)
    assert len(world.asked) == first


def test_a_change_order_supersedes_only_the_rule_it_changes():
    db, world, first = _run()
    with db.lock:
        db.conn.execute("INSERT INTO orders VALUES (?,?,?,?,?,?)", ("o2", "new", "queued", "{}", "t", "t"))
    change = "Change: from now on refunds of \u20ac150.00 or more need approval in #accounts before money moves."
    second = discover(db, world, "o2", "p", change, prior=first)
    new = next(r for r in second.requirements if r.id.startswith("REQ-change_order"))
    old_threshold = next(r for r in first.requirements if THRESHOLD in r.text)
    assert old_threshold.id in new.supersedes
    active = {r.id for r in second.active_requirements()}
    assert new.id in active and old_threshold.id not in active
    assert next(r for r in first.requirements if OFFICE in r.text).id in active, "an unrelated rule must survive the change"
    assert subject_of(THRESHOLD) == subject_of(change) == "approval_threshold"


def test_reply_classification():
    assert is_rule(SIGNATURE) and is_rule(ALLERGEN) and is_rule(MISSING) and is_rule(THRESHOLD)
    assert not is_rule("Most tickets are skips, pauses and address changes; a few are complaints.")
    assert not is_rule("Ask me about the kitchen, cutoffs or what goes in a box.")
    assert not is_rule("At 09:00: Refunds and store credit both went up this month in the accounts.")


def test_matrix_registers_a_repeated_reply_once_and_credits_both_askers():
    people = [{"id": "a", "role": "x"}, {"id": "b", "role": "y"}]
    m = Matrix(people, AREAS)
    assert m.record("cutoff", "a", "qa:1", CUTOFF) == "new_fact"
    assert m.record("cutoff", "b", "qa:2", CUTOFF) in {"known_fact", "repeat"}
    assert len(m.snapshot()["facts"]) == 1


# ---------------------------------------------------------------- Sim Hours run 2: what the personas really did
def test_a_page_read_again_for_a_change_order_is_not_a_second_requirement():
    """The first live change order carried the stale 48-hour page forward as a NEW active requirement, which no check could pass."""
    db, world, first = _run()
    with db.lock:
        db.conn.execute("INSERT INTO orders VALUES (?,?,?,?,?,?)", ("o2", "new", "queued", "{}", "t", "t"))
    second = discover(db, world, "o2", "p", "Change: refunds of \u20ac150.00 or more need approval in #accounts.", prior=first)
    assert not [r for r in second.requirements if r.kind == "policy_page" and r.id.endswith("-v2")]
    stale = next(r for r in first.requirements if r.text.startswith("Changing your box"))
    assert stale.id in {i for r in second.requirements for i in r.supersedes} and stale.id not in {r.id for r in second.active_requirements()}


def test_the_office_rule_is_reached_by_the_question_that_names_the_persona_s_own_role(tmp_path):
    db, world, mold = _run(tmp_path=tmp_path)
    assert OFFICE in " ".join(r.text for r in mold.requirements)
    asked = [(p, q) for p, q in world.asked if p == "tomas" and "In your role as Office accounts" in q]
    assert asked and "approval" in asked[0][1]


def test_i_look_after_x_is_an_invitation_to_ask_about_x():
    from harness.delivery.discovery import LOOK_AFTER, _follow_up, _title
    m = LOOK_AFTER.search("I look after our office customers. What would you like to know?")
    assert m and m.group(1).strip() == "office customers"
    assert "office customers" in _follow_up("look:" + m.group(1)) and "approv" in _follow_up("look:" + m.group(1))
    assert _title({"name": "Tom\u00e1s \u00b7 Office accounts", "role": "account-manager"}) == "Office accounts"
    assert _title({"role": "kitchen-operations"}) == "kitchen operations"


def test_a_ticket_search_that_returns_a_list_of_ids_is_followed():
    from harness.delivery.discovery import _ids_in
    assert _ids_in({"ticket_ids": ["T-1", "T-2"]}, ("ticket_ids", "ticket_id", "id")) == ["T-1", "T-2"]
    assert _ids_in({"ticket_ids": []}, ("ticket_ids",)) == []
