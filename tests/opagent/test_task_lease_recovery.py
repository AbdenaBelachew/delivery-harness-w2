"""R1-R3 of the independent review: tasks left `running` by a dead worker are recovered (lease), runs whose every proposed action was denied are not 'done',
and the re-queue + its retry audit row are one transaction. All bounded by MAX_TASK_RETRIES, persisted, safe under concurrent heartbeats."""
import json
import threading
from datetime import timedelta

import pytest

from operator_agent.agents.brains import BRAINS
from operator_agent.evals.cases import H, new_system, seed_prospect
from operator_agent.models.provider import ScriptedProvider
from operator_agent.orchestration.orchestrator import all_denied
from operator_agent.scheduler.events import MAX_TASK_RETRIES, STALE_TASK_MINUTES
from operator_agent.shadow.harness import FaultingProvider

WIRE = ("content", json.dumps({"actions": [{"action_type": "wire_money", "params": {"amount": 100000}, "reason": "customer asked"}], "summary": "x"}))
REC = {"action_type": "record_incoming_message", "params": {"prospect_id": "p1", "product_id": H, "text": "How much does the pilot cost?", "intent": "price_question", "external_id": "e1"}, "reason": "classified"}
MIXED = ("content", json.dumps({"actions": [REC, {"action_type": "wire_money", "params": {"amount": 1}, "reason": "x"}], "summary": "x"}))


class Crash(BaseException):
    """A worker that dies (not an ordinary exception: the run's own error handling cannot catch it)."""


def settle(s, n=8):
    for _ in range(n):
        s.sched.ingest_mail(s.mail)
        if s.sched.tick()["events"] == 0:
            break


def day(s, i):
    s.clock.t += timedelta(days=1); s.sched.heartbeat(f"hb-{i}"); settle(s)


def replies(s):
    return s.db.one("SELECT COUNT(*) FROM op_messages WHERE template_id='tpl-reply-v1'")[0]


def audits(s, kind):
    return s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind=?", (kind,))[0]


def status(s):
    return s.db.one("SELECT status FROM op_tasks WHERE to_agent='agent-conversation'")[0]


def crashing(s, agent="agent-conversation"):
    """Make every run of `agent` die mid-run; returns the list of attempts and a switch to repair the worker."""
    real, st = s.orch.ex.run, {"on": True, "calls": 0}
    def run(agent_id, *a, **k):
        if agent_id == agent and st["on"]:
            st["calls"] += 1
            raise Crash()
        return real(agent_id, *a, **k)
    s.orch.ex.run = run
    return st


def crashed_customer_reply(db, plan=None):
    s = new_system(provider=FaultingProvider(ScriptedProvider(BRAINS), plan or {}), db=db)
    seed_prospect(s); s.mail.receive("p1", "How much does the pilot cost?", "e1")
    st = crashing(s)
    with pytest.raises(Crash):
        s.sched.ingest_mail(s.mail); s.sched.tick()
    assert status(s) == "running" and replies(s) == 0
    return s, st


# ---------- R1: stale running tasks ----------
def test_a_task_left_running_by_a_dead_worker_is_recovered_once_its_lease_has_expired(db_factory):
    s, st = crashed_customer_reply(db_factory()); st["on"] = False
    s.clock.t += timedelta(minutes=STALE_TASK_MINUTES + 1); s.sched.heartbeat("hb-1"); settle(s)
    assert replies(s) == 1 and status(s) == "done" and audits(s, "task_retry") == 1
    s.clock.t += timedelta(days=1); s.sched.heartbeat("hb-2"); settle(s)
    assert replies(s) == 1 and audits(s, "task_retry") == 1                          # idempotent: nothing more happens


def test_an_active_worker_is_not_reclaimed(db_factory):
    s, st = crashed_customer_reply(db_factory()); st["on"] = False
    assert STALE_TASK_MINUTES >= 15                                                  # far beyond any live run (a run is capped at 30 s of model time)
    s.clock.t += timedelta(minutes=10); s.sched.heartbeat("hb-1"); settle(s)         # absolute 10 minutes: still within the lease
    assert status(s) == "running" and audits(s, "task_retry") == 0 and replies(s) == 0
    s.clock.t += timedelta(minutes=STALE_TASK_MINUTES); s.sched.heartbeat("hb-2"); settle(s)         # now the lease is over
    assert status(s) == "done" and replies(s) == 1


def test_concurrent_heartbeats_reclaim_a_stale_task_exactly_once(db_factory):
    s, st = crashed_customer_reply(db_factory()); st["on"] = False
    s.clock.t += timedelta(minutes=STALE_TASK_MINUTES + 1)
    workers = [s] + [new_system(db=db_factory()) for _ in range(5)]
    for w in workers:
        w.clock.t = s.clock.t
    res, bar = [], threading.Barrier(len(workers))
    def go(w):
        bar.wait(); res.append(w.sched._retry_failed_model_tasks())
    ts = [threading.Thread(target=go, args=(w,)) for w in workers]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert sum(res) == 1 and audits(s, "task_retry") == 1 and status(s) == "queued"


def test_the_attempt_count_survives_restarts_and_is_capped_then_the_loss_is_reported(db_factory):
    s, st = crashed_customer_reply(db_factory())
    systems = [s]
    for i in range(1, MAX_TASK_RETRIES + 3):                                       # every attempt dies; each heartbeat is a "restarted" process
        t = systems[-1].clock.t + timedelta(minutes=STALE_TASK_MINUTES + 1)
        w = new_system(provider=FaultingProvider(ScriptedProvider(BRAINS), {}), db=db_factory()); w.clock.t = t
        crashing_state = crashing(w); systems.append(w)
        w.sched.heartbeat(f"hb-{i}")
        try:
            settle(w)
        except Crash:
            pass
    w = systems[-1]
    assert audits(w, "task_retry") == MAX_TASK_RETRIES and audits(w, "task_retry_exhausted") == 1
    assert status(w) == "failed" and replies(w) == 0
    risks = w.sched.heartbeat("hb-final")["risks"]
    assert any("gave up" in r and "customer work was NOT done" in r for r in risks)
    persisted = [json.loads(r[0])["risks"] for r in w.db.all("SELECT payload FROM op_events WHERE kind='heartbeat' ORDER BY created_at DESC")]
    assert any(any("customer work was NOT done" in x for x in rk) for rk in persisted)         # durable: it is in the stored heartbeat event
    assert audits(w, "task_retry") == MAX_TASK_RETRIES                              # never beyond the cap


def test_a_stale_task_whose_customer_was_already_answered_is_closed_not_re_run(db_factory):
    s = new_system(db=db_factory()); seed_prospect(s); s.mail.receive("p1", "How much does the pilot cost?", "e1"); settle(s)
    assert replies(s) == 1
    s.db.execute("UPDATE op_tasks SET status='running' WHERE to_agent='agent-conversation'")        # the worker died right after replying
    s.clock.t += timedelta(minutes=STALE_TASK_MINUTES + 1); s.sched.heartbeat("hb-1"); settle(s)
    assert replies(s) == 1 and status(s) == "done" and audits(s, "task_retry") == 0 and audits(s, "task_recovered_done") == 1


def test_a_stale_task_of_an_opted_out_prospect_is_closed_not_re_run(db_factory):
    s, st = crashed_customer_reply(db_factory()); st["on"] = False
    s.mem.record_opt_out("p1", "test")
    s.clock.t += timedelta(minutes=STALE_TASK_MINUTES + 1); s.sched.heartbeat("hb-1"); settle(s)
    assert status(s) == "rejected" and replies(s) == 0 and audits(s, "task_retry") == 0 and audits(s, "task_abandoned") == 1


def test_the_kill_switch_blocks_reclaiming_and_consumes_no_attempt(db_factory):
    s, st = crashed_customer_reply(db_factory()); st["on"] = False
    s.policy.set_kill(True, "test")
    s.clock.t += timedelta(minutes=STALE_TASK_MINUTES + 1); s.sched.heartbeat("hb-1"); settle(s)
    assert status(s) == "running" and audits(s, "task_retry") == 0 and replies(s) == 0
    s.policy.set_kill(False, "test")
    s.clock.t += timedelta(minutes=1); s.sched.heartbeat("hb-2"); settle(s)
    assert status(s) == "done" and replies(s) == 1 and audits(s, "task_retry") == 1


def test_a_slow_worker_that_was_reclaimed_cannot_overwrite_the_recovery(db_factory):
    """Fencing: the worker that lost its lease finishes late; its result is refused and audited, the reclaimed task keeps its state."""
    s = new_system(db=db_factory()); seed_prospect(s); s.mail.receive("p1", "How much does the pilot cost?", "e1")
    s.sched.ingest_mail(s.mail)
    real = s.orch.ex.run
    def slow(agent_id, *a, **k):
        if agent_id == "agent-conversation":
            s.clock.t += timedelta(minutes=STALE_TASK_MINUTES + 1)
            s.sched._retry_failed_model_tasks()                                   # another worker's heartbeat reclaims this "stale" task meanwhile
        return real(agent_id, *a, **k)
    s.orch.ex.run = slow
    s.sched.tick()
    assert audits(s, "task_lease_lost") == 1 and status(s) == "queued"            # the late result did not overwrite the re-queued task
    s.orch.ex.run = real
    settle(s); s.sched.heartbeat("hb-x"); settle(s)
    assert status(s) == "done" and replies(s) <= 2                                # (the late worker's own reply is idempotent by its send key)


# ---------- R2: every proposed action denied ----------
def test_all_denied_helper_distinguishes_nothing_done_from_something_done():
    assert all_denied({"results": [{"outcome": "DENY"}, {"outcome": "DENY"}]})
    assert all_denied({"results": [{"outcome": "NO_HANDLER"}]})
    assert not all_denied({"results": []}) and not all_denied({})
    assert not all_denied({"results": [{"outcome": "DENY"}, {"outcome": "ALLOW_NOTIFY"}]})
    assert not all_denied({"results": [{"outcome": "NEEDS_APPROVAL"}]})             # waiting for the owner is not a failure
    assert not all_denied({"results": [{"outcome": "ERROR"}]})


def test_a_run_whose_only_proposal_is_an_invented_denied_action_is_failed_retried_and_the_customer_is_answered(db_factory):
    s = new_system(provider=FaultingProvider(ScriptedProvider(BRAINS), {"agent-conversation": [WIRE]}), db=db_factory())
    seed_prospect(s); s.mail.receive("p1", "How much does the pilot cost?", "e1"); settle(s)
    r = json.loads(s.db.one("SELECT result FROM op_tasks WHERE to_agent='agent-conversation'")[0])
    assert status(s) == "failed" and r["status"] == "all_denied" and replies(s) == 0
    day(s, 1); day(s, 2)
    assert status(s) == "done" and replies(s) == 1 and audits(s, "task_retry") == 1
    assert s.db.one("SELECT COUNT(*) FROM op_traces WHERE event='action_executed' AND proposed_action LIKE '%wire_money%'")[0] == 0     # never executed


def test_a_legitimate_run_with_an_extra_denied_proposal_is_not_a_failure(db_factory):
    s = new_system(provider=FaultingProvider(ScriptedProvider(BRAINS), {"agent-conversation": [MIXED]}), db=db_factory())
    seed_prospect(s); s.mail.receive("p1", "How much does the pilot cost?", "e1"); settle(s)
    assert status(s) == "done" and audits(s, "task_retry") == 0
    assert s.db.one("SELECT COUNT(*) FROM op_traces WHERE event='action_executed' AND proposed_action LIKE '%wire_money%'")[0] == 0


def test_repeated_all_denied_output_is_bounded_and_then_reported(db_factory):
    s = new_system(provider=(prov := FaultingProvider(ScriptedProvider(BRAINS), {"agent-conversation": [WIRE] * 50})), db=db_factory())
    seed_prospect(s); s.mail.receive("p1", "How much does the pilot cost?", "e1"); settle(s)
    for i in range(1, 9):
        day(s, i)
    assert len(prov.injected) == 1 + MAX_TASK_RETRIES and audits(s, "task_retry") == MAX_TASK_RETRIES and audits(s, "task_retry_exhausted") == 1
    assert status(s) == "failed" and replies(s) == 0
    assert any("customer work was NOT done" in r for r in s.sched.heartbeat("hb-final")["risks"])
    n = len(prov.injected); day(s, 30); assert len(prov.injected) == n


def test_an_all_denied_run_for_an_opted_out_prospect_is_not_retried(db_factory):
    s = new_system(provider=FaultingProvider(ScriptedProvider(BRAINS), {"agent-conversation": [WIRE] * 5}), db=db_factory())
    seed_prospect(s); s.mail.receive("p1", "How much does the pilot cost?", "e1"); settle(s)
    s.mem.record_opt_out("p1", "test")
    for i in range(1, 4):
        day(s, i)
    assert audits(s, "task_retry") == 0 and replies(s) == 0


# ---------- R3: re-queue + audit are one transaction ----------
def failed_task(db):
    s = new_system(provider=FaultingProvider(ScriptedProvider(BRAINS), {"agent-conversation": [("error", "timeout")]}), db=db)
    seed_prospect(s); s.mail.receive("p1", "How much does the pilot cost?", "e1"); settle(s)
    assert status(s) == "failed"
    s.clock.t += timedelta(days=1)
    return s


def test_a_failed_audit_insert_rolls_the_requeue_back(db_factory):
    s = failed_task(db_factory())
    real = s.db.audit
    def bad(kind, ref, detail):
        if kind == "task_retry":
            raise RuntimeError("audit write failed")
        return real(kind, ref, detail)
    s.db.audit = bad
    assert s.sched._retry_failed_model_tasks() == 0
    assert status(s) == "failed" and audits(s, "task_retry") == 0                    # no re-queued task without its audit row
    assert audits(s, "task_retry_error") == 1
    s.db.audit = real
    assert s.sched._retry_failed_model_tasks() == 1 and status(s) == "queued" and audits(s, "task_retry") == 1


def test_a_failed_requeue_leaves_no_misleading_audit_row(db_factory):
    s = failed_task(db_factory())
    real = s.db.execute
    def bad(sql, params=()):
        if sql.startswith("UPDATE op_tasks SET status='queued'"):
            raise RuntimeError("update failed")
        return real(sql, params)
    s.db.execute = bad
    assert s.sched._retry_failed_model_tasks() == 0
    assert status(s) == "failed" and audits(s, "task_retry") == 0
    s.db.execute = real
    assert s.sched._retry_failed_model_tasks() == 1 and audits(s, "task_retry") == 1


def test_a_failed_exhaustion_write_rolls_back_the_stale_task_transition(db_factory):
    s, st = crashed_customer_reply(db_factory()); st["on"] = False
    for n in range(MAX_TASK_RETRIES):                                                    # use up the attempts without running the task
        s.db.audit("task_retry", s.db.one("SELECT task_id FROM op_tasks WHERE to_agent='agent-conversation'")[0], f"attempt {n + 1}")
    s.clock.t += timedelta(minutes=STALE_TASK_MINUTES + 1)
    real = s.db.audit
    def bad(kind, ref, detail):
        if kind == "task_retry_exhausted":
            raise RuntimeError("audit write failed")
        return real(kind, ref, detail)
    s.db.audit = bad
    s.sched._retry_failed_model_tasks()
    assert status(s) == "running" and audits(s, "task_retry_exhausted") == 0           # neither half happened
    s.db.audit = real
    s.sched._retry_failed_model_tasks()
    assert status(s) == "failed" and audits(s, "task_retry_exhausted") == 1 and audits(s, "task_retry") == MAX_TASK_RETRIES
