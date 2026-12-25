"""Closing interview gaps 1 and 2: (1) the pilot agent is shown the prospect's commitments made by other agents; (2) a confirmed call booking is a durable, pinned commitment.
LOCAL tests on the scripted test double and the sandboxed calendar: nothing here involves a real model or Sim Hours."""
import json

import pytest

from operator_agent.assemble import build
from operator_agent.context.builder import ContextBudgetError
from operator_agent.db import OpDb
from operator_agent.evals.cases import H, new_system, seed_prospect
from operator_agent.integrations.calendar import BookingRefused
from operator_agent.services import meeting_commitments

AGENTS_WITH_PINNED_COMMITMENTS = ("agent-outreach", "agent-conversation", "agent-sales", "agent-pilot")


def commitments(s, pid="p1", slot_prefix=None):
    rows = s.mem.read("prospect", pid, ["commitment"])
    return [r for r in rows if slot_prefix is None or r["slot"].startswith(slot_prefix)]


def pinned_commitments(s, agent, pid="p1"):
    b = s.builder.build(s.agents[agent], {"prospect_id": pid, "product_id": H})
    item = next(i for i in b.manifest["items"] if i["name"] == "commitments")
    return b, item, json.dumps(b.memory["commitments"], default=str)


def confirm(s, pid, slot, ext="c1"):
    s.mail.receive(pid, f"Yes, {slot[:16]} works for us.", ext)


def booked(s, pid="p1", ext="c1"):
    slot = s.cal.propose(pid)[0]
    confirm(s, pid, slot, ext)
    return slot, s.cal.book(pid, slot)["meeting_id"]


# ============================================================ gap 1: the pilot agent receives the prospect's commitments
def test_the_pilot_agent_receives_a_commitment_outreach_recorded_with_its_source_time_and_version():
    s = new_system(); seed_prospect(s)
    mid = s.mem.append("prospect", "p1", "commitment", {"type": "call", "text": "We promised Dana a walkthrough on Thursday"}, "agent:agent-outreach", "inference", s.agents["agent-outreach"])
    b, item, txt = pinned_commitments(s, "agent-pilot")
    assert "walkthrough on Thursday" in txt and item["pinned"] is True
    e = next(x for x in b.memory["commitments"] if x["memory_id"] == mid)
    assert e["source"] == "agent:agent-outreach" and e["provenance"] == "inference" and e["recorded_at"] and e["version"] == 1 and e["status"] == "in_force" and e["earlier_versions_superseded"] == 0


def test_the_pilot_agent_never_receives_another_prospects_commitments():
    s = new_system(); seed_prospect(s, "p1"); seed_prospect(s, "p2")
    s.mem.append("prospect", "p1", "commitment", {"type": "call", "text": "p1 promise: Thursday walkthrough"}, "m", "customer_provided")
    s.mem.append("prospect", "p2", "commitment", {"type": "report", "text": "p2 promise: SECRET-FOR-P2 report"}, "m", "customer_provided")
    for pid, other in (("p1", "SECRET-FOR-P2"), ("p2", "p1 promise")):
        _, _, txt = pinned_commitments(s, "agent-pilot", pid)
        assert other not in txt
        assert json.dumps(s.builder.build(s.agents["agent-pilot"], {"prospect_id": pid, "product_id": H}).to_messages(), default=str).count(other) == 0


def test_a_replaced_commitment_shows_its_new_version_and_never_the_superseded_text():
    s = new_system(); seed_prospect(s)
    mid = s.mem.append("prospect", "p1", "commitment", {"type": "call", "text": "walkthrough on Thursday"}, "m", "customer_provided")
    new = s.mem.replace(mid, {"type": "call", "text": "walkthrough moved to Friday"}, "owner")
    _, _, txt = pinned_commitments(s, "agent-pilot")
    assert "moved to Friday" in txt and "on Thursday" not in txt
    e = [x for x in s.builder.build(s.agents["agent-pilot"], {"prospect_id": "p1", "product_id": H}).memory["commitments"] if x["memory_id"] == new][0]
    assert e["version"] == 2 and e["earlier_versions_superseded"] == 1


def test_the_acceptance_already_shown_as_the_agreement_is_not_repeated_in_the_commitments():
    s = new_system(); seed_prospect(s)                                                       # seed_prospect writes an agreement whose acceptance_ref is "mem-acc"
    acc = s.mem.append("prospect", "p1", "commitment", {"type": "pilot_acceptance", "text": "yes, start the pilot"}, "customer_reply", "customer_provided")
    s.mem.write("prospect", "p1", "agreement", {"acceptance_ref": acc, "request_text": "refund desk", "price_id": "price-pilot-std", "product_id": H}, "e", "customer_provided", slot="agreement")
    other = s.mem.append("prospect", "p1", "commitment", {"type": "call", "text": "call on Tuesday"}, "m", "customer_provided")
    b, _, _ = pinned_commitments(s, "agent-pilot")
    ids = [x["memory_id"] for x in b.memory["commitments"]]
    assert acc not in ids and other in ids and acc in json.dumps(b.memory["agreement"])     # the acceptance is in the agreement item, once


def test_the_pilot_context_with_commitments_stays_within_its_budget_and_overflow_still_fails_loudly():
    s = new_system(); seed_prospect(s)
    for i in range(25):
        s.mem.append("prospect", "p1", "commitment", {"type": "note", "text": f"promise {i}: " + "detail " * 15}, "m", "customer_provided")
    b = s.builder.build(s.agents["agent-pilot"], {"prospect_id": "p1", "product_id": H})
    assert b.manifest["total_tokens"] <= b.manifest["budget"]
    tiny = s.agents["agent-pilot"].model_copy(update={"token_budget": 150})
    with pytest.raises(ContextBudgetError):
        s.builder.build(tiny, {"prospect_id": "p1", "product_id": H})


# ============================================================ gap 2: a confirmed booking is a durable, pinned commitment
def test_a_confirmed_booking_creates_a_pinned_commitment_with_prospect_date_time_source_and_status():
    s = new_system(); seed_prospect(s)
    slot, mid = booked(s)
    c = commitments(s, slot_prefix="meeting:")
    assert len(c) == 1 and c[0]["slot"] == f"meeting:{mid}"
    x = c[0]["content"]
    assert x["type"] == "call" and x["status"] == "booked" and x["slot_start"] == slot and x["meeting_id"] == mid
    assert c[0]["source"] == f"calendar:{mid}" and c[0]["provenance"] == "verified_evidence" and c[0]["created_at"]
    for a in AGENTS_WITH_PINNED_COMMITMENTS:
        _, item, txt = pinned_commitments(s, a)
        assert item["pinned"] is True and slot in txt, a


def test_a_proposed_or_refused_booking_is_not_a_commitment():
    s = new_system(); seed_prospect(s)
    slot = s.cal.propose("p1")[0]
    assert commitments(s, slot_prefix="meeting:") == []                                        # proposed only
    with pytest.raises(BookingRefused):
        s.cal.book("p1", slot)                                                                  # the customer has not confirmed this slot
    with pytest.raises(BookingRefused):
        s.cal.book("p1", "2030-01-01T10:00:00+00:00")                                          # never proposed
    s2 = new_system(); seed_prospect(s2, authority=None)
    slot2 = s2.cal.propose("p1")[0]; confirm(s2, "p1", slot2)
    with pytest.raises(BookingRefused):
        s2.cal.book("p1", slot2)                                                                # buying authority not discovered: the booking fails
    assert commitments(s, slot_prefix="meeting:") == [] and commitments(s2, slot_prefix="meeting:") == []
    s.cal.propose("p1")                                                                         # a second proposal round changes nothing either
    assert commitments(s, slot_prefix="meeting:") == []


def test_the_book_meeting_tool_records_the_commitment_too():
    s = new_system(); seed_prospect(s)
    slot = s.cal.propose("p1")[0]; confirm(s, "p1", slot)
    r = s.tools["book_meeting"](s.agents["agent-sales"], {"prospect_id": "p1", "slot_start": slot}, "run-1")
    assert r["status"] == "booked" and len(commitments(s, slot_prefix="meeting:")) == 1


def test_the_booking_commitment_survives_a_restart(tmp_path):
    path = str(tmp_path / "op.db")
    s = new_system(db=OpDb(path)); seed_prospect(s)
    slot, mid = booked(s)
    s.db.conn.close()
    s2 = build(OpDb(path), market=DictMarket_p1(), now=s.clock)                                # new objects over the same storage
    assert [c["content"]["status"] for c in commitments(s2, slot_prefix="meeting:")] == ["booked"]
    for a in AGENTS_WITH_PINNED_COMMITMENTS:
        assert slot in pinned_commitments(s2, a)[2], a


def DictMarket_p1():
    from operator_agent.evals.cases import DictMarket, PROFILE
    return DictMarket({"p1": PROFILE})


def test_the_booking_commitment_stays_after_message_history_is_truncated_and_summarised():
    s = new_system(); seed_prospect(s)
    slot, mid = booked(s)
    for i in range(80):
        s.mem.append("prospect", "p1", "message", {"direction": "in" if i % 2 else "out", "text": f"filler message {i} " + "padding " * 25}, "mail", "customer_provided")
    b = s.builder.build(s.agents["agent-conversation"], {"prospect_id": "p1", "product_id": H})
    assert b.manifest["total_tokens"] <= b.manifest["budget"]
    assert any("compacted" in x for x in b.untrusted["conversation"]["summary"])                # history WAS summarised
    assert slot not in json.dumps(b.untrusted["conversation"], default=str)                    # and no longer carries the call
    assert slot in json.dumps(b.memory["commitments"], default=str)                            # the pinned commitment does


def test_cancelling_updates_the_same_commitment_and_keeps_its_history():
    s = new_system(); seed_prospect(s)
    slot, mid = booked(s)
    assert s.cal.cancel(mid, "customer") is True
    c = commitments(s, slot_prefix="meeting:")
    assert len(c) == 1 and c[0]["content"]["status"] == "cancelled" and c[0]["content"]["cancelled_by"] == "customer" and c[0]["version"] == 2
    assert [h["content"]["status"] for h in s.mem.history("prospect", "p1", "commitment") if h["slot"] == f"meeting:{mid}"] == ["booked", "cancelled"]
    assert "no call is scheduled" in pinned_commitments(s, "agent-conversation")[2]
    assert s.cal.cancel(mid, "customer") is False and commitments(s, slot_prefix="meeting:")[0]["version"] == 2          # cancelling twice changes nothing


def test_rescheduling_is_a_cancelled_commitment_plus_a_new_booked_one():
    s = new_system(); seed_prospect(s)
    slot1, mid1 = booked(s, ext="c1")
    s.cal.cancel(mid1, "customer")
    slot2 = [x for x in s.cal.propose("p1", 3) if x != slot1][0]
    confirm(s, "p1", slot2, ext="c2")
    mid2 = s.cal.book("p1", slot2)["meeting_id"]
    st = {c["content"]["meeting_id"]: c["content"]["status"] for c in commitments(s, slot_prefix="meeting:")}
    assert st == {mid1: "cancelled", mid2: "booked"} and slot1 != slot2


def test_duplicate_booking_events_do_not_create_duplicate_commitments():
    s = new_system(); seed_prospect(s)
    slot, mid = booked(s)
    with pytest.raises(BookingRefused):
        s.cal.book("p1", slot)                                                                  # the same booking event again is refused ...
    for _ in range(3):
        meeting_commitments.record(s.db, s.mem, mid)                                            # ... and re-recording, reconciling or a heartbeat change nothing
        assert meeting_commitments.reconcile(s.db, s.mem) == 0
    s.sched.heartbeat("hb-dup-1"); s.sched.heartbeat("hb-dup-2")
    rows = commitments(s, slot_prefix="meeting:")
    assert len(rows) == 1 and rows[0]["version"] == 1
    assert s.db.one("SELECT COUNT(*) FROM op_memory WHERE kind='commitment' AND slot=?", (f"meeting:{mid}",))[0] == 1       # one row in total, not one valid plus copies


def test_a_booking_whose_commitment_write_failed_is_repaired_at_the_next_heartbeat_and_the_booking_is_not_undone():
    s = new_system(); seed_prospect(s)
    s.cal.on_change = lambda m: (_ for _ in ()).throw(RuntimeError("memory unavailable"))
    slot, mid = booked(s)
    assert s.cal.booked() and commitments(s, slot_prefix="meeting:") == []                    # booked, but the commitment is missing ...
    assert s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='meeting_commitment_failed'")[0] == 1      # ... and that is audited
    s.cal.on_change = lambda m: meeting_commitments.record(s.db, s.mem, m)
    s.sched.heartbeat("hb-repair")
    assert [c["content"]["status"] for c in commitments(s, slot_prefix="meeting:")] == ["booked"]


def test_a_forgotten_prospect_is_not_resurrected_by_the_repair():
    s = new_system(); seed_prospect(s)
    slot, mid = booked(s)
    s.mem.forget("prospect", "p1", "customer asked to be forgotten")
    assert commitments(s) == []
    s.sched.heartbeat("hb-forget")
    assert meeting_commitments.record(s.db, s.mem, mid) is None and commitments(s) == []
