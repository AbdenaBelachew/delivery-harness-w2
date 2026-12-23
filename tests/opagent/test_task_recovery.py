"""F1: a model failure (timeout or invalid output) at the Conversation, Sales or Research agent must not lose the customer's message, request or prospect.
The failed task is re-queued by the heartbeat, at most MAX_TASK_RETRIES times, with the retry state in the database. Retried work is idempotent."""
import json
from datetime import timedelta

import pytest

from operator_agent.agents.brains import BRAINS
from operator_agent.evals.cases import H, new_system, seed_prospect
from operator_agent.models.provider import ScriptedProvider
from operator_agent.scheduler.events import MAX_TASK_RETRIES
from operator_agent.shadow.harness import FaultingProvider

BAD = ("content", "Sure! Happy to help.")
FAULTS = {"timeout": ("error", "timeout"), "invalid": BAD}


def system(db, agent, mode, times=1):
    prov = FaultingProvider(ScriptedProvider(BRAINS), {agent: [FAULTS[mode]] * times})
    return new_system(provider=prov, db=db), prov


def settle(s, n=8):
    for _ in range(n):
        s.sched.ingest_mail(s.mail)
        if s.sched.tick()["events"] == 0:
            break


def day(s, i):
    s.clock.t += timedelta(days=1); s.sched.heartbeat(f"hb-{i}"); settle(s)


def conv(s):
    seed_prospect(s); s.mail.receive("p1", "How much does the pilot cost?", "e1")
    return lambda: s.db.one("SELECT COUNT(*) FROM op_messages WHERE template_id='tpl-reply-v1'")[0]


def sales(s):
    seed_prospect(s); s.mail.receive("p1", "We need a discount to go ahead.", "e1")
    return lambda: s.db.one("SELECT COUNT(*) FROM op_approvals WHERE action_type='offer_discount'")[0]


def meet(s):
    seed_prospect(s); s.mail.receive("p1", "Can we have a call this week?", "e1")
    return lambda: s.db.one("SELECT COUNT(*) FROM op_messages WHERE prospect_id='p1' AND body LIKE 'Happy to talk%'")[0]


def research(s):
    s.bus.publish("new_prospect", {"prospect_id": "p1", "product_id": H}, "discover:p1")
    return lambda: s.db.one("SELECT COUNT(*) FROM op_pipeline WHERE prospect_id='p1' AND stage='qualified'")[0]


CASES = [("agent-conversation", conv, "customer price question"), ("agent-sales", sales, "discount request"), ("agent-sales", meet, "meeting request"), ("agent-research", research, "new prospect")]


@pytest.mark.parametrize("mode", ["timeout", "invalid"])
@pytest.mark.parametrize("agent,setup,name", CASES, ids=[c[2] for c in CASES])
def test_failed_model_task_is_retried_and_the_work_is_done_exactly_once(db_factory, agent, setup, name, mode):
    s, prov = system(db_factory(), agent, mode)
    outcome = setup(s)
    settle(s)
    assert outcome() == 0                                                     # right after the failure nothing is done ...
    assert s.db.one("SELECT status FROM op_tasks WHERE to_agent=?", (agent,))[0] == "failed"
    for i in range(1, 4):
        day(s, i)
    assert outcome() == 1                                                     # ... and after the heartbeat retry it is done exactly once (no duplicate reply/approval/proposal/row)
    assert [r[0] for r in s.db.all("SELECT status FROM op_tasks WHERE to_agent=? ORDER BY created_at", (agent,))][0] == "done"
    assert s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='task_retry'")[0] == 1
    assert len(prov.injected) == 1
    if name == "meeting request":
        assert s.db.one("SELECT COUNT(*) FROM op_meetings WHERE prospect_id='p1' AND status='proposed'")[0] == 3      # the three proposed slots exist once, not twice
    for i in range(4, 7):                                                     # more days change nothing: a finished task is never retried again
        day(s, i)
    assert outcome() == 1 and s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='task_retry'")[0] == 1


@pytest.mark.parametrize("mode", ["timeout", "invalid"])
def test_retries_are_bounded_then_the_failure_is_reported_not_hidden(db_factory, mode):
    s, prov = system(db_factory(), "agent-conversation", mode, times=50)
    outcome = conv(s)
    settle(s)
    for i in range(1, 9):
        day(s, i)
    assert len(prov.injected) == 1 + MAX_TASK_RETRIES                         # the first run plus exactly MAX_TASK_RETRIES retries, never more
    assert s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='task_retry'")[0] == MAX_TASK_RETRIES
    assert s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='task_retry_exhausted'")[0] == 1
    assert s.db.one("SELECT status FROM op_tasks WHERE to_agent='agent-conversation'")[0] == "failed" and outcome() == 0
    risks = s.sched.heartbeat("hb-final")["risks"]
    assert any("gave up" in r and "customer work was NOT done" in r for r in risks)
    n = len(prov.injected); day(s, 20)
    assert len(prov.injected) == n                                            # no endless loop


def test_retry_state_survives_a_restart(db_factory):
    s, prov = system(db_factory(), "agent-conversation", "timeout", times=50)
    conv(s); settle(s); day(s, 1); day(s, 2)
    assert s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='task_retry'")[0] == 2
    s2 = new_system(provider=FaultingProvider(ScriptedProvider(BRAINS), {"agent-conversation": [FAULTS["timeout"]] * 50}), db=db_factory())     # a new process on the same storage
    s2.clock.t = s.clock.t
    for i in range(3, 9):
        day(s2, i)
    assert s2.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='task_retry'")[0] == MAX_TASK_RETRIES                     # it continued the count, it did not start over
    assert s2.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='task_retry_exhausted'")[0] == 1


def test_nothing_is_retried_while_the_kill_switch_is_engaged_and_no_attempt_is_consumed(db_factory):
    s, prov = system(db_factory(), "agent-conversation", "timeout")
    outcome = conv(s); settle(s)
    s.policy.set_kill(True, "test")
    for i in range(1, 6):
        day(s, i)
    assert outcome() == 0 and s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='task_retry'")[0] == 0
    s.policy.set_kill(False, "test")
    day(s, 6); day(s, 7)
    assert outcome() == 1 and s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='task_retry'")[0] == 1


def test_an_opted_out_prospects_failed_task_is_not_retried(db_factory):
    s, prov = system(db_factory(), "agent-conversation", "invalid")
    conv(s); settle(s)
    s.mem.record_opt_out("p1", "test")
    for i in range(1, 4):
        day(s, i)
    assert s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='task_retry'")[0] == 0 and s.db.one("SELECT COUNT(*) FROM op_messages WHERE template_id='tpl-reply-v1'")[0] == 0


def test_two_workers_cannot_both_requeue_the_same_failed_task(db_factory):
    s, prov = system(db_factory(), "agent-conversation", "timeout")
    conv(s); settle(s)
    s.clock.t += timedelta(days=1)
    a = s.sched._retry_failed_model_tasks(); b = s.sched._retry_failed_model_tasks()      # the second call sees the task already queued
    assert (a, b) == (1, 0) and s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='task_retry'")[0] == 1


def test_a_run_that_failed_after_effects_or_by_error_is_not_blindly_retried(db_factory):
    """Only failures BEFORE any action ran (model_error, invalid_output, blocked) are retried; an exception inside a run is left for a human."""
    s = new_system(db=db_factory()); seed_prospect(s)
    s.db.execute("INSERT INTO op_tasks (task_id,from_agent,to_agent,kind,payload,status,result,created_at,updated_at,dedupe_key) VALUES ('t-err','agent-lead','agent-conversation','customer_reply',?,'failed',?,'t','t','k-err')",
                 (json.dumps({"prospect_id": "p1", "product_id": H, "text": "x", "external_id": "e9"}), json.dumps({"status": "error", "error": "boom"})))
    s.clock.t += timedelta(days=1)
    assert s.sched._retry_failed_model_tasks() == 0 and s.db.one("SELECT status FROM op_tasks WHERE task_id='t-err'")[0] == "failed"


def test_other_agents_keep_their_own_recovery_and_are_not_double_retried(db_factory):
    s, prov = system(db_factory(), "agent-outreach", "timeout")
    seed_prospect(s); s.bus.publish("outreach_due", {"prospect_id": "p1", "product_id": H}, "outreach:p1"); settle(s)
    for i in range(1, 5):
        day(s, i)
    assert s.db.one("SELECT COUNT(*) FROM op_messages WHERE template_id='tpl-intro-v1'")[0] == 1 and s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='task_retry'")[0] == 0
