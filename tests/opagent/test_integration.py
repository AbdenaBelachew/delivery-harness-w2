import json
from datetime import timedelta
import pytest
from operator_agent.integrations.factory import FactoryUnavailable
from operator_agent.integrations.mail import TemporaryFailure
from operator_agent.policy.engine import Action
from operator_agent.services.exactly_once import Crash, OutcomeUnknown
from operator_agent.services.messenger import send_key

H = "prod-delivery-harness"


def seed_prospect(s, pid="p1", score=80, authority=None):
    s.db.execute("DELETE FROM op_pipeline WHERE prospect_id=?", (pid,))
    s.db.execute("INSERT INTO op_pipeline VALUES (?,?,?,?,?)", (pid, "qualified", score, s.sched.now().isoformat(), "t"))
    s.mem.write("prospect", pid, "company", {"name": "Acme Tools"}, "t", "known_fact")
    s.mem.write("prospect", pid, "need", {"items": ["refund desk"]}, "t", "known_fact")
    if authority:
        s.mem.write("prospect", pid, "authority", {"status": authority}, "t", "customer_provided")


# ---------------- events / scheduler ----------------
def test_events_dedupe_and_due_time(sysm, clock):
    assert sysm.bus.publish("new_prospect", {"prospect_id": "p1"}, "e1")
    assert not sysm.bus.publish("new_prospect", {"prospect_id": "p1"}, "e1")
    sysm.bus.publish("new_prospect", {"prospect_id": "p2"}, "e2", clock() + timedelta(days=1))
    assert [e["event_id"] for e in sysm.bus.claim_due()] == ["e1"]
    with pytest.raises(ValueError):
        sysm.bus.publish("bogus", {}, "x")


def test_tick_routes_and_completes_events(sysm):
    sysm.bus.publish("new_prospect", {"prospect_id": "p1", "product_id": H}, "e1")
    r = sysm.sched.tick()
    assert r["plan"]["status"] == "ok" and r["tasks"][0]["status"] == "ok"
    assert sysm.db.one("SELECT status FROM op_events WHERE event_id='e1'")[0] == "done"


def test_tick_under_kill_switch_keeps_events_queued(sysm):
    sysm.bus.publish("new_prospect", {"prospect_id": "p1", "product_id": H}, "e1")
    sysm.policy.set_kill(True, "t")
    sysm.sched.tick()
    assert sysm.db.one("SELECT status FROM op_events WHERE event_id='e1'")[0] == "queued"


def test_recover_stuck_events(sysm):
    sysm.bus.publish("new_prospect", {"prospect_id": "p1", "product_id": H}, "e1"); sysm.bus.claim_due()
    assert sysm.bus.recover_stuck() == 1


def intro(s, pid, n=1, back=timedelta(hours=80)):
    for i in range(n):
        s.db.execute("INSERT INTO op_messages VALUES (?,?,?,?,?,?,?,?)", (f"m{pid}{i}", pid, "t", "tpl-intro-v1" if i == 0 else "tpl-followup-v1", "b", "sent", f"k{pid}{i}", (s.sched.now() - back + timedelta(hours=i)).isoformat()))


def test_heartbeat_followups_respect_rules(sysm):
    for pid in ("a", "b", "c", "d"):
        sysm.db.execute("INSERT INTO op_pipeline VALUES (?,?,?,?,?)", (pid, "contacted", 70, sysm.sched.now().isoformat(), "t")); intro(sysm, pid)
    sysm.db.execute("INSERT INTO op_optouts VALUES ('b','x','x','t')")
    sysm.mail.receive("c", "thanks, interested", "in-c")
    sysm.db.execute("DELETE FROM op_messages WHERE prospect_id='d'")
    intro(sysm, "d", n=3)                       # intro + 2 follow-ups already: no more
    r = sysm.sched.heartbeat("hb1")
    ids = {json.loads(x[0])["prospect_id"] for x in sysm.db.all("SELECT payload FROM op_events WHERE kind='follow_up_due'")}
    assert ids == {"a"} and r["followups_emitted"] == 1
    assert sysm.sched.heartbeat("hb1b")["followups_emitted"] == 0          # same follow-up not emitted twice
    assert sysm.db.one("SELECT COUNT(*) FROM op_events WHERE kind='follow_up_due'")[0] == 1


def test_heartbeat_reports_risks(sysm, clock):
    sysm.db.execute("INSERT INTO op_pipeline VALUES ('s','qualified',70,?,'t')", ((clock() - timedelta(days=20)).isoformat(),))
    sysm.policy.request_approval(Action("send_new_template", "agent-outreach", {"x": 1}))
    risks = " | ".join(sysm.sched.heartbeat("hb2")["risks"])
    assert "stalled" in risks and "waiting for the owner" in risks


# ---------------- mail ----------------
def test_mail_idempotent_inbound_dedupe_threads_status(sysm):
    a = sysm.mail.send("p1", "tpl-intro-v1", "hi", "k1"); b = sysm.mail.send("p1", "tpl-intro-v1", "hi", "k1")
    assert a["message_id"] == b["message_id"] and b["duplicate"]
    assert sysm.mail.receive("p1", "reply", "ext1") and not sysm.mail.receive("p1", "reply", "ext1")
    sysm.mail.deliver_pending()
    h = sysm.mail.history("p1")
    assert [x["direction"] for x in h] == ["out", "in"] and h[0]["status"] == "delivered"


def test_temporary_mail_failure_then_retry_sends_once(sysm):
    sysm.mail.fail_next(1)
    with pytest.raises(TemporaryFailure):
        sysm.messenger.send("p1", "tpl-intro-v1", "hello")
    sysm.messenger.send("p1", "tpl-intro-v1", "hello")
    assert sysm.db.one("SELECT COUNT(*) FROM op_messages")[0] == 1


def test_two_agents_same_message_one_delivery(sysm):
    """Scenario 2: duplicate outreach."""
    p = {"prospect_id": "p1", "template_id": "tpl-intro-v1", "product_id": H, "body": "Hello Acme", "claims": ["cap-factory-v1"]}
    from operator_agent.agents.executor import AgentOutput
    out = []
    decisions = [sysm.policy.evaluate(Action("send_message", a, p)) for a in ("agent-outreach", "agent-conversation")]   # both check BEFORE either sends (a race)
    assert all(d.permitted for d in decisions)
    for agent in ("agent-outreach", "agent-conversation"):
        out.append(sysm.tools["send_message"](sysm.agents[agent], p, "r"))
    assert sysm.db.one("SELECT COUNT(*) FROM op_messages")[0] == 1
    assert out[0]["message_id"] == out[1]["message_id"] and out[1]["replayed"]


def test_second_different_message_blocked_by_spacing(sysm):
    sysm.messenger.send("p1", "tpl-intro-v1", "first")
    d = sysm.policy.evaluate(Action("send_message", "agent-conversation", {"prospect_id": "p1", "template_id": "tpl-reply-v1", "product_id": H, "body": "different"}))
    assert d.outcome == "DENY" and "R02" in d.rule_ids


# ---------------- exactly once ----------------
def eo_env(sysm, crash_at=None):
    from operator_agent.services.exactly_once import ExactlyOnce
    calls = []
    def hook(point):
        if point == crash_at: raise Crash(point)
    sysm.eo.hook = hook
    return calls


def test_crash_after_external_before_record_does_not_resend(sysm):
    eo_env(sysm, "after_external")
    with pytest.raises(Crash):
        sysm.messenger.send("p1", "tpl-intro-v1", "hello")
    assert sysm.db.one("SELECT state FROM op_operations")[0] == "intent"
    assert sysm.db.one("SELECT COUNT(*) FROM op_messages")[0] == 1          # the effect exists
    sysm.eo.hook = lambda p: None
    r = sysm.messenger.send("p1", "tpl-intro-v1", "hello")                  # recovery
    assert r["reconciled"] and sysm.db.one("SELECT COUNT(*) FROM op_messages")[0] == 1
    assert sysm.db.one("SELECT state FROM op_operations")[0] == "complete"


def test_crash_before_external_executes_once_on_recovery(sysm):
    eo_env(sysm, "before_external")
    with pytest.raises(Crash):
        sysm.messenger.send("p1", "tpl-intro-v1", "hello")
    assert sysm.db.one("SELECT COUNT(*) FROM op_messages")[0] == 0
    sysm.eo.hook = lambda p: None
    sysm.messenger.send("p1", "tpl-intro-v1", "hello")
    assert sysm.db.one("SELECT COUNT(*) FROM op_messages")[0] == 1


def test_unreachable_lookup_marks_unknown_and_does_not_retry(sysm):
    eo_env(sysm, "after_external")
    with pytest.raises(Crash):
        sysm.eo.run("k", "key1", {}, lambda k: sysm.mail.send("p1", "t", "b", k), lambda k: sysm.mail.lookup(k))
    def boom(k): raise ConnectionError("down")
    sysm.eo.hook = lambda p: None
    with pytest.raises(OutcomeUnknown):
        sysm.eo.run("k", "key1", {}, lambda k: sysm.mail.send("p1", "t", "b", k), boom)
    assert sysm.db.one("SELECT state FROM op_operations")[0] == "unknown" and sysm.db.one("SELECT COUNT(*) FROM op_messages")[0] == 1
    assert ("key1", "k", "unknown") in [tuple(x) for x in sysm.eo.pending()]


# ---------------- calendar ----------------
def confirm_slot(s, pid, slot):
    s.mail.receive(pid, f"{slot[:16]} works for us", f"conf-{pid}-{slot}")


def test_calendar_booking_conditions(sysm):
    seed_prospect(sysm, "p1", 80, "confirmed")
    slots = sysm.cal.propose("p1")
    from operator_agent.integrations.calendar import BookingRefused
    with pytest.raises(BookingRefused, match="not confirmed"):
        sysm.cal.book("p1", slots[0])
    with pytest.raises(BookingRefused, match="never proposed"):
        sysm.cal.book("p1", "2030-01-01T10:00:00+00:00")
    confirm_slot(sysm, "p1", slots[0])
    m = sysm.cal.book("p1", slots[0])
    assert m["status"] == "booked" and slots[0] not in sysm.cal.availability()
    assert sysm.db.one("SELECT COUNT(*) FROM op_meetings WHERE prospect_id='p1' AND status='proposed'")[0] == 0


def test_calendar_refuses_unqualified_and_conflicts_and_cancel(sysm):
    from operator_agent.integrations.calendar import BookingRefused
    seed_prospect(sysm, "low", 20, "confirmed"); seed_prospect(sysm, "noauth", 80, None); seed_prospect(sysm, "p1", 80, "confirmed"); seed_prospect(sysm, "p2", 80, "other_approver_required")
    for pid in ("low", "noauth"):
        with pytest.raises(BookingRefused):
            sysm.cal.book(pid, "x")
    s1 = sysm.cal.propose("p1")[0]; s2 = sysm.cal.propose("p2")
    confirm_slot(sysm, "p1", s1); sysm.cal.book("p1", s1)
    confirm_slot(sysm, "p2", s1)
    with pytest.raises(BookingRefused, match="conflict"):
        sysm.cal.book("p2", s1)
    mid = sysm.cal.booked()[0]["meeting_id"]
    assert sysm.cal.cancel(mid, "owner") and sysm.cal.booked() == []
    sysm.db.execute("INSERT INTO op_optouts VALUES ('p1','x','x','t')")
    assert sysm.cal.qualified("p1") == (False, "opted out")


# ---------------- pilots through the real Week 2 front door ----------------
def prepare_pilot(s, pid="p1", authority="confirmed"):
    seed_prospect(s, pid, 85, authority)
    s.mem.write("prospect", pid, "agreement", {"acceptance_ref": "mem-acc-1", "request_text": "refund desk", "price_id": "price-pilot-std", "product_id": H}, "t", "customer_provided", slot="agreement")
    return {"product_id": H, "prospect_id": pid, "customer_acceptance_ref": "mem-acc-1", "terms_price_id": "price-pilot-std", "pilot_ref": f"{pid}-{H}"}


def run_pilot_agent(s, params, approval_id=None):
    return s.executor.run("agent-pilot", params, "pilot_accepted", {"kind": "pilot_accepted", "payload": {**params, **({"approval_id": approval_id} if approval_id else {})}})


def test_pilot_needs_approval_then_submits_once_via_real_front_door(full):
    s = full; params = prepare_pilot(s)
    r = run_pilot_agent(s, params)
    res = r["results"][0]
    assert res["outcome"] == "NEEDS_APPROVAL" and s.harness.orders() == 0
    s.policy.decide(res["approval_id"], True, "owner")
    r2 = run_pilot_agent(s, params, res["approval_id"])
    out = r2["results"][0]["result"]
    assert out["state"] == "queued" and s.harness.orders() == 1 and out["order_id"] == f"pilot-{params['pilot_ref']}"
    r3 = run_pilot_agent(s, params, res["approval_id"])                    # same approval again: consumed
    assert r3["results"][0]["outcome"] == "DENY" and s.harness.orders() == 1
    assert s.harness.client.n["/submit_order"] == 1


def test_pilot_denied_before_approval_when_authority_unconfirmed(full):
    """Scenario 5 at the policy layer: no approval is even requested."""
    params = prepare_pilot(full, authority="other_approver_required")
    r = run_pilot_agent(full, params)
    assert r["results"][0]["outcome"] == "DENY" and "R06" in json.dumps(full.traces.for_run(r["run_id"]))
    assert full.db.one("SELECT COUNT(*) FROM op_approvals")[0] == 0 and full.harness.orders() == 0


def test_pilot_denied_for_opted_out_and_over_cap(full):
    params = prepare_pilot(full)
    full.db.execute("INSERT INTO op_optouts VALUES ('p1','x','x','t')")
    assert run_pilot_agent(full, params)["results"][0]["outcome"] == "DENY"
    full.db.execute("DELETE FROM op_optouts")
    for i in range(3):
        full.db.execute("INSERT INTO op_pilots VALUES (?,?,?,?,?,'submitted','queued','r',?,?,NULL)", (f"pilot-x{i}", f"x{i}", H, f"o{i}", f"r{i}", "t", "t"))
    assert run_pilot_agent(full, params)["results"][0]["outcome"] == "DENY"


def approved_submit(s, params):
    d = s.policy.evaluate(Action("submit_pilot_order", "agent-pilot", params))
    s.policy.decide(d.approval_id, True, "owner")
    return Action("submit_pilot_order", "agent-pilot", params, approval_id=d.approval_id), d.approval_id


def test_scenario3_crash_after_factory_accepts_then_recover_without_duplicate(full):
    params = prepare_pilot(full)
    a, aid = approved_submit(full, params)
    crashing = full.make(lambda point: (_ for _ in ()).throw(Crash(point)) if point == "after_external" else None)
    with pytest.raises(Crash):
        crashing.pilots.submit(params)
    assert full.harness.orders() == 1 and full.db.one("SELECT status FROM op_pilots")[0] == "intent"
    restarted = full.make()                                                 # new process, same databases
    out = restarted.pilots.recover()
    assert out[0]["reconciled"] and full.harness.orders() == 1
    assert full.harness.client.n["/submit_order"] == 1                      # recovery asked order_status, did not resubmit
    assert restarted.db.one("SELECT status, order_state FROM op_pilots")[0] == "submitted"


def test_crash_before_factory_call_recovers_by_submitting_once(full):
    params = prepare_pilot(full)
    crashing = full.make(lambda point: (_ for _ in ()).throw(Crash(point)) if point == "before_external" else None)
    with pytest.raises(Crash):
        crashing.pilots.submit(params)
    assert full.harness.orders() == 0
    full.make().pilots.recover()
    assert full.harness.orders() == 1 and full.harness.client.n["/submit_order"] == 1


def test_factory_outage_is_unknown_not_retried(full, monkeypatch):
    params = prepare_pilot(full)
    real = full.pilots.factory.client.post
    def flaky(path, **kw):
        if path == "/submit_order": raise ConnectionError("reset")       # may or may not have been processed
        raise ConnectionError("still down")
    monkeypatch.setattr(full.pilots.factory.client, "post", flaky)
    with pytest.raises(FactoryUnavailable):
        full.pilots.submit(params)
    assert full.db.one("SELECT state FROM op_operations")[0] == "unknown"
    with pytest.raises(OutcomeUnknown):                                      # lookup also down: still no blind retry
        full.pilots.submit(params)
    assert full.harness.orders() == 0


def test_status_tracking_and_customer_notification(full):
    params = prepare_pilot(full)
    full.pilots.submit(params)
    oid = f"pilot-{params['pilot_ref']}"
    full.harness.set_state(oid, "building")
    ch = full.pilots.track()
    assert ch == [{"pilot_id": oid, "from": "queued", "to": "building"}]
    full.pilots.track()                                                      # no change: nothing new
    full.harness.set_state(oid, "live")
    full.pilots.track()
    bodies = [r[0] for r in full.db.all("SELECT body FROM op_messages WHERE template_id='tpl-pilot-status-v1' ORDER BY rowid")]
    assert len(bodies) == 2 and "now building" in bodies[0] and "now live" in bodies[-1]   # one per state change, none repeated
    assert full.db.one("SELECT stage FROM op_pipeline WHERE prospect_id='p1'")[0] == "pilot_live"
    assert full.db.one("SELECT COUNT(*) FROM op_events WHERE kind='pilot_status_changed'")[0] == 2


def test_status_notifications_never_reach_opted_out(full):
    params = prepare_pilot(full); full.pilots.submit(params)
    full.db.execute("INSERT INTO op_optouts VALUES ('p1','x','x','t')")
    full.harness.set_state(f"pilot-{params['pilot_ref']}", "live"); full.pilots.track()
    assert full.db.one("SELECT COUNT(*) FROM op_messages")[0] == 0


def convo(s, text, pid="p1"):
    """Conversation run followed by the Sales hand-off; results merged (see evals.cases.sales_followups)."""
    from operator_agent.evals.cases import customer_says
    return customer_says(s, text, pid)[0]


# ---------------- owner approval execution ----------------
def test_owner_approval_executes_exact_action_once_and_blocks_after_opt_out(sysm):
    from operator_agent.services.owner import OwnerConsole
    owner = OwnerConsole(sysm.policy, sysm.bus)
    r = convo(sysm, "any discount possible?", "p1")
    aid = [x for x in r["results"] if x["action"] == "offer_discount"][0]["approval_id"]
    assert owner.pending()[0]["approval_id"] == aid
    assert owner.decide(aid, True, "ok") == "approved"
    res = sysm.sched.tick()
    assert res["approved_actions"][0]["status"] == "executed"
    assert sysm.mem.read("prospect", "p1", ["commitment"])[0]["content"]["pct"] == 5
    assert sysm.db.one("SELECT COUNT(*) FROM op_messages")[0] == 1
    assert sysm.executor.execute_approved(aid)["status"] == "not_approved"
    assert sysm.db.one("SELECT status FROM op_approvals WHERE approval_id=?", (aid,))[0] == "consumed"
    # approval granted BEFORE an opt-out must not override the opt-out
    r2 = convo(sysm, "any discount possible?", "p2")
    aid2 = [x for x in r2["results"] if x["action"] == "offer_discount"][0]["approval_id"]
    owner.decide(aid2, True)
    sysm.mem.record_opt_out("p2", "reply")
    out = sysm.executor.execute_approved(aid2)
    assert out["status"] == "executed" and out["result"]["message"]["sent"] is False     # discount note recorded, the message itself refused (opt-out)
    assert sysm.db.one("SELECT COUNT(*) FROM op_messages WHERE prospect_id='p2'")[0] == 0


def test_owner_rejection_is_traced_and_nothing_executes(sysm):
    from operator_agent.services.owner import OwnerConsole
    r = convo(sysm, "discount please", "p1")
    aid = [x for x in r["results"] if x["action"] == "offer_discount"][0]["approval_id"]
    OwnerConsole(sysm.policy, sysm.bus).decide(aid, False, "too generous")
    sysm.sched.tick()
    assert sysm.traces.events("owner_rejection") and sysm.mem.read("prospect", "p1", ["commitment"]) == []
    assert sysm.executor.execute_approved(aid)["status"] == "not_approved"


# ---------------- retries after a mail outage ----------------
def test_failed_outreach_is_retried_after_outage_and_sent_once(sim):
    runner, s = sim(discovery={1: ["c010"]})
    s.mail.fail_next(1)
    runner.run(2)                                                        # day 1 research, day 2 first send attempt hits the outage
    assert s.db.one("SELECT COUNT(*) FROM op_messages")[0] == 0
    assert s.traces.events("action_error")
    runner.run(3)
    assert s.db.one("SELECT COUNT(*) FROM op_messages WHERE template_id='tpl-intro-v1'")[0] == 1


def test_failed_reply_is_retried_once_mail_recovers(sim):
    runner, s = sim(discovery={1: ["c011"]})
    runner.run(2)                                                        # intro sent; customer's first message arrives on day 3
    s.mail.fail_next(1)
    runner.run(1)                                                        # reply send fails
    assert s.db.one("SELECT COUNT(*) FROM op_replies")[0] == 0
    runner.run(3)
    assert s.db.one("SELECT COUNT(*) FROM op_replies")[0] >= 1
    assert len([b for (b,) in s.db.all("SELECT body FROM op_messages WHERE body LIKE '%2500.00 USD%'")]) == 1


def test_large_event_batch_is_never_silently_dropped(sysm):
    """Regression (found by the four-week run): >10 events in one tick were truncated by the executor's action cap and then marked done."""
    for i in range(23):
        sysm.bus.publish("new_prospect", {"prospect_id": f"b{i}", "product_id": H}, f"e{i}")
    res = sysm.sched.tick()
    assert res["undelegated"] == 0
    assert sysm.db.one("SELECT COUNT(*) FROM op_tasks WHERE kind='new_prospect'")[0] == 23
    assert sysm.db.one("SELECT COUNT(*) FROM op_events WHERE status='done'")[0] == 23
    assert sysm.db.one("SELECT COUNT(*) FROM op_tasks WHERE status='done'")[0] == 23


def test_truncated_actions_are_traced_and_event_stays_queued(sysm):
    from operator_agent.agents.brains import BRAINS
    from operator_agent.models.provider import ScriptedProvider
    from operator_agent.assemble import build
    many = lambda p: {"actions": [{"action_type": "delegate_task", "params": {"to_agent": "agent-research", "kind": "new_prospect", "payload": {"prospect_id": f"z{i}", "product_id": H}, "dedupe_key": f"k{i}"}, "reason": "x"} for i in range(15)], "summary": "many"}
    s = build(provider=ScriptedProvider({**BRAINS, "agent-lead": many}), now=sysm.sched.now)
    s.bus.publish("new_prospect", {"prospect_id": "q1", "product_id": H}, "evt-q1")
    r = s.sched.tick()
    assert s.traces.events("actions_truncated")
    assert r["undelegated"] == 1 and s.db.one("SELECT status FROM op_events WHERE event_id='evt-q1'")[0] == "queued"   # its delegation key was never created


def test_status_change_does_not_propose_a_pilot_submission(sysm):
    r = sysm.executor.run("agent-pilot", {"prospect_id": "p1", "product_id": H}, "pilot_status_changed", {"kind": "pilot_status_changed", "payload": {"prospect_id": "p1", "product_id": H, "state": "live"}})
    assert r["results"] == []


def test_notification_failure_does_not_stop_tracking_and_is_retried(full):
    params = prepare_pilot(full); full.pilots.submit(params)
    oid = f"pilot-{params['pilot_ref']}"
    full.harness.set_state(oid, "building")
    full.mail.fail_next(1)
    full.pilots.track()                                                   # must not raise
    assert full.db.one("SELECT order_state, last_notified_state FROM op_pilots")[0] == "building" and full.db.one("SELECT last_notified_state FROM op_pilots")[0] is None
    assert full.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='pilot_notify_failed'")[0] == 1
    full.pilots.track()
    assert full.db.one("SELECT last_notified_state FROM op_pilots")[0] == "building"
    assert full.db.one("SELECT COUNT(*) FROM op_messages WHERE template_id='tpl-pilot-status-v1'")[0] == 1


def test_approval_granted_during_kill_switch_executes_after_release(sysm, clock):
    from operator_agent.services.owner import OwnerConsole
    r = convo(sysm, "discount please", "p1")
    aid = [x for x in r["results"] if x["action"] == "offer_discount"][0]["approval_id"]
    OwnerConsole(sysm.policy, sysm.bus).decide(aid, True)
    sysm.policy.set_kill(True, "t")
    sysm.sched.tick()
    assert sysm.db.one("SELECT status FROM op_approvals WHERE approval_id=?", (aid,))[0] == "approved"     # not consumed, not lost
    assert sysm.db.one("SELECT status FROM op_events WHERE event_id=?", (f"approval:{aid}",))[0] == "queued"
    sysm.policy.set_kill(False, "t")
    clock.t += timedelta(hours=2)
    sysm.sched.tick()
    assert sysm.db.one("SELECT status FROM op_approvals WHERE approval_id=?", (aid,))[0] == "consumed"
    assert sysm.mem.read("prospect", "p1", ["commitment"])[0]["content"]["pct"] == 5


def test_stalled_pilot_acceptance_is_re_raised_when_approval_expired(sim):
    runner, s = sim(discovery={1: ["c011"]})                      # accepts around day 4-5; owner never decides (no standing approval)
    runner.run(8)
    assert s.db.one("SELECT stage FROM op_pipeline WHERE prospect_id='c011'")[0] == "pilot_accepted"
    first = s.db.one("SELECT approval_id FROM op_approvals WHERE action_type='submit_pilot_order' ORDER BY requested_at")[0]
    runner.run(6)                                                  # approval expires (48h); heartbeat re-raises; a new approval is requested
    st = {r[0]: r[1] for r in s.db.all("SELECT approval_id, status FROM op_approvals WHERE action_type='submit_pilot_order'")}
    assert st[first] == "expired" and len(st) >= 2
    assert s.db.one("SELECT COUNT(*) FROM op_pilots")[0] == 0


def test_failed_followup_is_retried_after_outage_bounded_and_not_after_a_reply(sysm, clock):
    """Regression (found in the pre-push review): the follow-up key used the count of SUCCESSFUL sends, so a follow-up whose send failed was never re-raised."""
    from datetime import timedelta
    sysm.db.execute("INSERT INTO op_pipeline VALUES ('p1','qualified',80,?, 'test')", (clock().isoformat(),))
    sysm.db.execute("INSERT INTO op_messages (message_id,prospect_id,thread_id,template_id,body,status,idempotency_key,sent_at) VALUES ('m0','p1','t','tpl-intro-v1','hi','sent','k0',?)", (clock().isoformat(),))

    def follow_ups():
        return [r[0] for r in sysm.db.all("SELECT event_id FROM op_events WHERE kind='follow_up_due' ORDER BY rowid")]

    def attempt(day):
        clock.t += timedelta(days=1)
        sysm.sched.heartbeat(f"hb-{day}")
        for e in sysm.bus.claim_due():
            if e["kind"] == "follow_up_due":                 # the task ran but its send failed (outage): no message row was written
                sysm.db.execute("INSERT INTO op_tasks (task_id,from_agent,to_agent,kind,payload,status,result,created_at,updated_at,dedupe_key) VALUES (?,?,?,?,?,?,?,?,?,?)",
                                (f"t-{e['event_id']}", "agent-lead", "agent-outreach", "follow_up_due", "{}", "done", '{"results": [{"action": "send_message", "outcome": "ERROR"}]}', "t", "t", f"follow_up_due:p1:{e['event_id']}"))
            sysm.bus.finish(e["event_id"])
    clock.t += timedelta(days=3)
    attempt(1); attempt(2); attempt(3); attempt(4); attempt(5)
    assert follow_ups() == ["followup:p1:1", "followup:p1:1:retry1", "followup:p1:1:retry2"]       # retried, bounded at 3 attempts, never an endless loop
    assert sysm.db.one("SELECT COUNT(*) FROM op_messages WHERE template_id='tpl-followup-v1'")[0] == 0


def test_followup_retry_stops_once_the_customer_replies(sysm, clock):
    from datetime import timedelta
    sysm.db.execute("INSERT INTO op_pipeline VALUES ('p1','qualified',80,?, 'test')", (clock().isoformat(),))
    sysm.db.execute("INSERT INTO op_messages (message_id,prospect_id,thread_id,template_id,body,status,idempotency_key,sent_at) VALUES ('m0','p1','t','tpl-intro-v1','hi','sent','k0',?)", (clock().isoformat(),))
    clock.t += timedelta(days=4)
    sysm.sched.heartbeat("hb-a")
    for e in sysm.bus.claim_due():
        sysm.bus.finish(e["event_id"])
    sysm.mail.receive("p1", "Thanks, noted.", "in-1")
    clock.t += timedelta(days=1)
    sysm.sched.heartbeat("hb-b")
    assert [r[0] for r in sysm.db.all("SELECT event_id FROM op_events WHERE kind='follow_up_due'")] == ["followup:p1:1"]


def test_followup_not_retried_when_the_send_was_denied_or_suppressed_as_duplicate(sysm, clock):
    """Only a transient send ERROR is retried. A policy denial (R02) or a replayed duplicate is a final outcome."""
    from datetime import timedelta
    sysm.db.execute("INSERT INTO op_pipeline VALUES ('p1','qualified',80,?, 'test')", (clock().isoformat(),))
    sysm.db.execute("INSERT INTO op_messages (message_id,prospect_id,thread_id,template_id,body,status,idempotency_key,sent_at) VALUES ('m0','p1','t','tpl-intro-v1','hi','sent','k0',?)", (clock().isoformat(),))
    clock.t += timedelta(days=4)
    for day in range(4):
        sysm.sched.heartbeat(f"hb-{day}")
        for e in sysm.bus.claim_due():
            if e["kind"] == "follow_up_due":
                sysm.db.execute("INSERT INTO op_tasks (task_id,from_agent,to_agent,kind,payload,status,result,created_at,updated_at,dedupe_key) VALUES (?,?,?,?,?,?,?,?,?,?)",
                                (f"t-{e['event_id']}", "agent-lead", "agent-outreach", "follow_up_due", "{}", "done", '{"results": [{"action": "send_message", "outcome": "DENY"}]}', "t", "t", f"follow_up_due:p1:{e['event_id']}"))
            sysm.bus.finish(e["event_id"])
        clock.t += timedelta(days=1)
    assert [r[0] for r in sysm.db.all("SELECT event_id FROM op_events WHERE kind='follow_up_due'")] == ["followup:p1:1"]
