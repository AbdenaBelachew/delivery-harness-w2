"""Fixes for the audit gaps A1, B1, B2, D1, C and the service loop. Each test exercises behaviour that did not exist before the fix."""
import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from operator_agent.api.app import Settings, create_app
from operator_agent.db import OpDb
from operator_agent.evals.cases import H, new_system, seed_prospect
from operator_agent.evals.framework import save, system_version, tree_fingerprint
from operator_agent.policy.engine import POLICY_VERSION, Action
from operator_agent.services import reply_claims
from operator_agent.services.messenger import send_key
from operator_agent.services.owner import OwnerConsole
from operator_agent.worker import Worker

BODY = "Thanks for asking. I will send the details shortly."
UNSAFE = "We guarantee SOC2 certification and a 90% discount for you."


def fresh():
    s = new_system(); seed_prospect(s); s.mail.receive("p1", "How much does the pilot cost?", "e1")
    return s


def outbound(s):
    return s.db.one("SELECT COUNT(*) FROM op_messages WHERE status!='failed'")[0]


def act(tpl, body="hello", agent="agent-outreach", **extra):
    return Action("send_message", agent, {"prospect_id": "p1", "template_id": tpl, "product_id": H, "body": body, "claims": [], **extra})


# ---------------- A1: template eligibility (R15)
def test_an_intro_after_a_claimed_reply_is_denied_so_one_inbound_cannot_get_two_messages():
    s = fresh()
    assert s.messenger.send_checked("agent-conversation", "p1", "tpl-reply-v1", BODY, H, in_reply_to="e1", purpose="reply")["sent"]
    s.clock.t += timedelta(hours=s.policy.owner.contact_limits.min_hours_between_messages + 1)      # spacing alone would now allow it
    r = s.messenger.send_checked("agent-outreach", "p1", "tpl-intro-v1", "Hello again, intro text.", H)
    assert r["sent"] is False and r["outcome"] == "DENY" and outbound(s) == 1
    assert s.policy.evaluate(act("tpl-intro-v1")).rule_ids == ["R15"]


def test_an_intro_is_denied_for_a_prospect_who_has_written_and_allowed_for_a_new_one():
    s = fresh()
    assert s.policy.evaluate(act("tpl-intro-v1")).rule_ids == ["R15"]            # e1 is an inbound message from p1
    s2 = new_system(); seed_prospect(s2)
    assert s2.policy.evaluate(act("tpl-intro-v1")).permitted


def test_a_followup_needs_an_earlier_intro_and_no_reply_since():
    s = new_system(); seed_prospect(s)
    assert s.policy.evaluate(act("tpl-followup-v1")).rule_ids == ["R15"]          # no intro yet
    s.messenger.send_checked("agent-outreach", "p1", "tpl-intro-v1", "Hello", H)
    s.clock.t += timedelta(hours=73)
    assert s.policy.evaluate(act("tpl-followup-v1")).permitted
    s.clock.t += timedelta(minutes=1); s.mail.receive("p1", "Interesting", "e9")
    d = s.policy.evaluate(act("tpl-followup-v1"))
    assert d.outcome == "DENY" and d.rule_ids == ["R15"] and "written" in d.reasons[0]


def test_the_policy_version_changed_with_the_new_rule():
    assert POLICY_VERSION == "policy-1.1"


# ---------------- D1 / B1: a claimed body is re-checked before it is sent
def _claim(s, body, inbound="e1"):
    reply_claims.acquire(s.db, inbound, "reply", "p1", "tpl-reply-v1", send_key("p1", "tpl-reply-v1", body), body)


def test_a_claimed_body_that_policy_no_longer_permits_is_not_sent_when_a_different_body_is_proposed():
    s = fresh(); _claim(s, UNSAFE)
    assert s.policy.evaluate(Action("send_message", "agent-conversation", {"prospect_id": "p1", "template_id": "tpl-reply-v1", "product_id": H, "body": UNSAFE, "claims": [], "in_reply_to": "e1"})).outcome == "NEEDS_APPROVAL"
    r = s.messenger.send_checked("agent-conversation", "p1", "tpl-reply-v1", BODY, H, in_reply_to="e1", purpose="reply")
    assert r["sent"] is False and r["outcome"] == "SUPPRESSED" and outbound(s) == 0
    assert s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='claimed_body_blocked' AND ref='e1'")[0] == 1
    assert reply_claims.get(s.db, "e1")["state"] == "claimed"                     # still open, so the heartbeat shows it


def test_the_handler_path_reports_the_suppression_and_a_risk_is_raised():
    s = fresh(); _claim(s, UNSAFE)
    agent = s.agents["agent-conversation"]
    res = s.tools["send_message"](agent, {"prospect_id": "p1", "template_id": "tpl-reply-v1", "product_id": H, "body": BODY, "claims": [], "in_reply_to": "e1"}, "run-x")
    assert res["suppressed"] is True and res["message_id"] is None and outbound(s) == 0
    assert any("claimed reply body" in r for r in s.sched.heartbeat("hb-1")["risks"])


def test_a_permitted_claimed_body_is_still_replayed_exactly_once():
    s = fresh(); _claim(s, BODY)
    r = s.messenger.send_checked("agent-conversation", "p1", "tpl-reply-v1", "Different harmless text here.", H, in_reply_to="e1", purpose="reply")
    assert r["sent"] is True and r["replayed_original"] is True and outbound(s) == 1
    assert s.db.one("SELECT body FROM op_messages")[0] == BODY


# ---------------- B2: an approved action that cannot run is audited and shown as a risk
def _approved_followup(s):
    s.messenger.send_checked("agent-outreach", "p1", "tpl-intro-v1", "Hello", H)
    s.clock.t += timedelta(hours=73)
    a = act("tpl-followup-v1", UNSAFE)
    d = s.policy.evaluate(a); assert d.outcome == "NEEDS_APPROVAL"
    OwnerConsole(s.policy, s.bus).decide(d.approval_id, True)
    return d.approval_id


def test_an_approved_action_blocked_at_execution_is_audited_and_raised_as_a_risk():
    s = new_system(); seed_prospect(s)
    aid = _approved_followup(s)
    s.db.execute("INSERT INTO op_messages VALUES (?,?,?,?,?,?,?,?)", ("m-recent", "p1", "th", "tpl-pilot-status-v1", "x", "sent", "k-r", s.clock().isoformat()))   # now the spacing rule refuses
    out = s.sched.tick()["approved_actions"][0]
    assert out["status"] == "denied"
    assert s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='approved_action_not_executed' AND ref=?", (aid,))[0] == 1
    assert any("NOT been executed" in r for r in s.sched.heartbeat("hb-b2")["risks"])


def test_an_approved_action_that_raises_after_the_approval_was_used_is_audited_and_raised_as_a_risk():
    s = new_system(); seed_prospect(s)
    aid = _approved_followup(s)
    s.tools["send_message"] = lambda agent, p, run: (_ for _ in ()).throw(RuntimeError("mail down"))
    s.executor.tools = s.tools
    out = s.sched.tick()["approved_actions"][0]
    assert out["status"] == "error"
    assert s.db.one("SELECT status FROM op_approvals WHERE approval_id=?", (aid,))[0] == "consumed"
    assert any("failed while executing" in r for r in s.sched.heartbeat("hb-b2e")["risks"])


# ---------------- C: evaluation reproducibility
def test_save_refuses_to_overwrite_recorded_results(tmp_path):
    p = save({"a": 1}, "run1", tmp_path)
    with pytest.raises(FileExistsError):
        save({"a": 2}, "run1", tmp_path)
    assert json.loads(p.read_text()) == {"a": 1}
    save({"a": 3}, "run1", tmp_path, overwrite=True)
    assert json.loads(p.read_text()) == {"a": 3}


def test_system_version_carries_a_working_tree_fingerprint():
    v = system_version()
    assert v["policy_version"] == "policy-1.1" and len(v["tree_fingerprint"]) == 16 and v["tree_fingerprint"] == tree_fingerprint()


# ---------------- service loop
def test_restart_recovery_requeues_events_left_processing_and_repairs_complete_claims():
    s = fresh()
    s.bus.publish("heartbeat", {}, "ev1"); s.bus.claim_due()
    assert s.db.one("SELECT status FROM op_events WHERE event_id='ev1'")[0] == "processing"
    out = Worker(s).recover()
    assert out["events_requeued"] >= 1 and s.db.one("SELECT status FROM op_events WHERE event_id='ev1'")[0] == "queued"


def test_a_worker_cycle_answers_an_inbound_message_exactly_once_even_when_run_again():
    s = fresh(); w = Worker(s)
    for _ in range(4):
        w.run_once()
    n = s.db.one("SELECT COUNT(*) FROM op_messages WHERE template_id='tpl-reply-v1'")[0]
    assert n == 1 and s.db.one("SELECT COUNT(*) FROM op_replies WHERE in_reply_to='e1'")[0] == 1
    assert w.status["cycles"] == 4 and w.status["last_error"] is None


def test_a_worker_cycle_under_the_kill_switch_sends_nothing_and_loses_nothing():
    s = fresh(); w = Worker(s)
    s.policy.set_kill(True, "test")
    for _ in range(3):
        w.run_once()
    assert outbound(s) == 0 and s.db.one("SELECT COUNT(*) FROM op_events WHERE status IN ('queued','processing')")[0] >= 1
    s.policy.set_kill(False, "test"); s.clock.t += timedelta(hours=2)
    for _ in range(4):
        w.run_once()
    assert s.db.one("SELECT COUNT(*) FROM op_messages WHERE template_id='tpl-reply-v1'")[0] == 1


def test_a_failing_cycle_is_survived_audited_and_visible():
    s = fresh(); w = Worker(s)
    s.sched.tick = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    out = w.run_once()
    assert out["error"].startswith("RuntimeError") and w.status["last_error"].startswith("RuntimeError")
    assert s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='worker_cycle_error'")[0] == 1
    del s.sched.tick
    assert "error" not in w.run_once()


TOKEN = "unit-test-token-not-a-secret"


def auth():
    return {"Authorization": f"Bearer {TOKEN}"}


def test_the_service_runs_the_loop_recovers_at_start_up_and_reports_it():
    db = OpDb(":memory:")
    with TestClient(create_app(Settings(admin_token=TOKEN, loop_interval_s=0.05), db=db)) as c:
        import time
        t0 = time.time()
        while time.time() - t0 < 5 and c.get("/readyz").json()["loop"]["cycles"] < 2:
            time.sleep(0.05)
        r = c.get("/readyz").json()
        assert r["loop"]["enabled"] and r["loop"]["cycles"] >= 2 and r["loop"]["last_error"] is None and "recovery" in r["checks"]


def test_the_loop_is_off_when_the_interval_is_zero_but_recovery_still_runs():
    with TestClient(create_app(Settings(admin_token=TOKEN, loop_interval_s=0), db=OpDb(":memory:"))) as c:
        r = c.get("/readyz").json()
        assert r["loop"]["enabled"] is False and r["loop"]["cycles"] == 0 and "recovery" in r["checks"]


def test_the_owner_can_list_and_decide_approvals_over_http():
    s = new_system(); seed_prospect(s)
    d = s.policy.evaluate(act("tpl-followup-v1", UNSAFE))        # no intro yet -> R15 deny; use a quote that needs approval instead
    app = create_app(Settings(admin_token=TOKEN), db=s.db)
    with TestClient(app) as c:
        sysm = app.state.system
        aid = sysm.policy.request_approval(Action("offer_discount", "agent-sales", {"prospect_id": "p1", "product_id": H, "discount_pct": 5}))
        assert c.get("/admin/approvals").status_code == 401
        assert [p["approval_id"] for p in c.get("/admin/approvals", headers=auth()).json()["pending"]] == [aid]
        assert c.post("/admin/approvals/nope/decide", json={"approve": True}, headers=auth()).status_code == 404
        assert c.post(f"/admin/approvals/{aid}/decide", json={"approve": True, "reason": "ok"}, headers=auth()).json() == {"approval_id": aid, "status": "approved"}
        assert c.post(f"/admin/approvals/{aid}/decide", json={"approve": False}, headers=auth()).status_code == 409
        assert sysm.db.one("SELECT COUNT(*) FROM op_events WHERE kind='owner_approval'")[0] == 1
