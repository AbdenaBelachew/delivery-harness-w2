"""R5: durable exactly-once customer replies. One outbound message per (inbound message, purpose), enforced by a unique claim written after policy and before the
external send, reconciled against the ORIGINAL body and key on every later attempt. Model task keys, model bodies and R02 spacing are not what guarantees it."""
import json
import threading
from datetime import timedelta

import pytest

from operator_agent.evals.cases import H, new_system, seed_prospect
from operator_agent.agents.brains import BRAINS
from operator_agent.models.provider import ScriptedProvider
from operator_agent.policy.engine import Action
from operator_agent.scheduler.events import MAX_TASK_RETRIES, STALE_TASK_MINUTES
from operator_agent.services import reply_claims
from operator_agent.shadow.harness import FaultingProvider
from test_task_lease_recovery import Crash, audits, settle, status

B1 = "Thanks for asking. I will send the details shortly."
B2 = "Happy to help with your question. More information is coming."
LATE = STALE_TASK_MINUTES + 1


def out(body, irt="e1", extra=None):
    acts = [{"action_type": "record_incoming_message", "params": {"prospect_id": "p1", "product_id": H, "text": "How much does the pilot cost?", "intent": "price_question", "external_id": irt or "e1"}, "reason": "c"}]
    p = {"prospect_id": "p1", "template_id": "tpl-reply-v1", "product_id": H, "body": body, "claims": [], **(extra or {})}
    if irt:
        p["in_reply_to"] = irt
    return ("content", json.dumps({"actions": acts + [{"action_type": "send_message", "params": p, "reason": "reply"}], "summary": "s"}))


def sysm(db, plan=()):
    s = new_system(provider=FaultingProvider(ScriptedProvider(BRAINS), {"agent-conversation": list(plan)}), db=db)
    seed_prospect(s)
    s.mail.receive("p1", "How much does the pilot cost?", "e1")
    return s


def add_task(s, key, ext="e1"):
    s.db.execute("INSERT INTO op_tasks VALUES (?,?,?,?,?,?,?,NULL,?,?,?)", ("task-" + key, None, "agent-lead", "agent-conversation", "customer_reply",
                 json.dumps({"prospect_id": "p1", "product_id": H, "text": "How much does the pilot cost?", "external_id": ext}, sort_keys=True), "queued", "t", "t", key))


def outbound(s):
    return s.db.one("SELECT COUNT(*) FROM op_messages WHERE template_id='tpl-reply-v1'")[0]


def bodies(s):
    return [r[0] for r in s.db.all("SELECT body FROM op_messages WHERE template_id='tpl-reply-v1'")]


def claim(s, ext="e1", purpose="reply"):
    return reply_claims.get(s.db, ext, purpose)


def crash_after_send(s):
    def hook(point):
        if point == "after_external":
            raise Crash()
    s.messenger.eo.hook = hook


# 1
def test_same_inbound_delegated_twice_with_different_keys_and_bodies_sends_one_reply_with_the_original_body(db_factory):
    s = sysm(db_factory(), [out(B1), out(B2)])
    add_task(s, "k-A"); s.orch.drain()
    s.clock.t += timedelta(days=3)                                            # well past the spacing limits: R02 is not what stops the second reply
    add_task(s, "k-B"); s.orch.drain()
    assert outbound(s) == 1 and bodies(s) == [B1]
    c = claim(s)
    assert c["body"] == B1 and c["state"] == "sent" and c["message_id"]
    assert s.db.one("SELECT COUNT(*) FROM op_reply_claims")[0] == 1


# 2
def test_duplicate_inbound_event_and_a_republished_event_give_one_reply(db_factory):
    s = sysm(db_factory(), [out(B1), out(B2)])
    s.mail.receive("p1", "How much does the pilot cost?", "e1")               # duplicate delivery
    s.sched.ingest_mail(s.mail); settle(s)
    s.mail.receive("p1", "How much does the pilot cost?", "e1")
    s.clock.t += timedelta(days=3)
    s.bus.publish("customer_reply", {"prospect_id": "p1", "product_id": H, "text": "How much does the pilot cost?", "external_id": "e1"}, "reply:e1:other-id")      # a second event for the same inbound
    settle(s)
    assert outbound(s) == 1


# 3
def test_concurrent_workers_with_different_bodies_on_separate_connections_send_one_message(db_factory):
    s = sysm(db_factory()); workers = [s] + [new_system(db=db_factory()) for _ in range(3)]
    res, bar = [], threading.Barrier(len(workers))
    def go(w, body):
        bar.wait(); res.append(w.messenger.send("p1", "tpl-reply-v1", body, "e1", purpose="reply"))
    ts = [threading.Thread(target=go, args=(w, f"Body number {i} for you.")) for i, w in enumerate(workers)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert outbound(s) == 1 and len({r["message_id"] for r in res}) == 1
    assert s.db.one("SELECT COUNT(*) FROM op_reply_claims")[0] == 1 and claim(s)["state"] == "sent" and bodies(s) == [claim(s)["body"]]


def test_concurrent_claim_acquisition_never_overwrites_the_first_claim(db_factory):
    s = sysm(db_factory()); handles = [s.db] + [db_factory() for _ in range(3)]
    got, bar = [], threading.Barrier(len(handles))
    def go(h, i):
        bar.wait(); got.append(reply_claims.acquire(h, "e1", "reply", "p1", "tpl-reply-v1", f"key{i}", f"body{i}"))
    ts = [threading.Thread(target=go, args=(h, i)) for i, h in enumerate(handles)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len({g["send_key"] for g in got}) == 1 and len({g["body"] for g in got}) == 1       # everyone sees the same owning claim
    assert s.db.one("SELECT COUNT(*) FROM op_reply_claims")[0] == 1


# 4, 5
@pytest.mark.parametrize("retry_body", [B1, B2], ids=["same-body-retry", "different-body-retry"])
def test_crash_after_the_external_send_then_a_retry_sends_nothing_new_and_keeps_the_original_body(db_factory, retry_body):
    s = sysm(db_factory(), [out(B1), out(retry_body)])
    crash_after_send(s); add_task(s, "k-crash")
    with pytest.raises(Crash):
        s.orch.drain()
    assert outbound(s) == 1 and status(s) == "running" and claim(s)["state"] == "claimed"            # sent, but nothing recorded as done
    s.messenger.eo.hook = lambda p: None
    s.clock.t += timedelta(minutes=LATE); s.sched.heartbeat("hb-1"); settle(s)
    s.clock.t += timedelta(days=3); s.sched.heartbeat("hb-2"); settle(s)
    assert outbound(s) == 1 and bodies(s) == [B1] and claim(s)["state"] == "sent" and status(s) == "done"


# 6
def test_crash_after_operation_complete_but_before_the_reply_is_recorded_is_repaired_without_sending(db_factory):
    s = sysm(db_factory(), [out(B1), out(B2)]); add_task(s, "k-w")
    real = s.db.execute
    def bad(sql, params=()):
        if "INTO op_replies" in sql:
            raise Crash()
        return real(sql, params)
    s.db.execute = bad
    with pytest.raises(Crash):
        s.orch.drain()
    s.db.execute = real
    assert outbound(s) == 1 and claim(s)["state"] == "claimed" and s.db.one("SELECT COUNT(*) FROM op_replies")[0] == 0         # the whole mark-sent transaction rolled back
    assert s.db.one("SELECT state FROM op_operations WHERE kind='mail_send'")[0] == "complete"
    s.clock.t += timedelta(minutes=LATE); s.sched.heartbeat("hb-1"); settle(s)
    assert outbound(s) == 1 and claim(s)["state"] == "sent" and s.db.one("SELECT COUNT(*) FROM op_replies")[0] == 1
    assert status(s) == "done" and audits(s, "task_retry") == 0 and audits(s, "task_recovered_done") == 1         # closed from the claim: the model did not run again


# 7
def test_restart_and_heartbeat_recovery_preserve_the_claim(db_factory):
    s = sysm(db_factory(), [out(B1)]); crash_after_send(s); add_task(s, "k-r")
    with pytest.raises(Crash):
        s.orch.drain()
    s2 = new_system(provider=FaultingProvider(ScriptedProvider(BRAINS), {"agent-conversation": [out(B2)]}), db=db_factory())          # a new process on the same storage
    s2.clock.t = s.clock.t + timedelta(minutes=LATE)
    assert claim(s2)["body"] == B1 and claim(s2)["state"] == "claimed"
    s2.sched.heartbeat("hb-1"); settle(s2); s2.clock.t += timedelta(days=3); s2.sched.heartbeat("hb-2"); settle(s2)
    assert outbound(s2) == 1 and bodies(s2) == [B1] and claim(s2)["state"] == "sent"


def test_an_unreachable_mail_service_leaves_the_claim_and_a_durable_risk_and_never_sends_another_body(db_factory):
    s = sysm(db_factory(), [out(B1), out(B2), out(B2)]); crash_after_send(s); add_task(s, "k-u")
    with pytest.raises(Crash):
        s.orch.drain()
    s.messenger.eo.hook = lambda p: None
    real = s.mail.lookup
    def down(key):
        raise RuntimeError("mail service unreachable")
    s.mail.lookup = down
    s.clock.t += timedelta(minutes=LATE); risks = s.sched.heartbeat("hb-1")["risks"]; settle(s)
    s.clock.t += timedelta(days=1); risks = s.sched.heartbeat("hb-2")["risks"]; settle(s)
    assert outbound(s) == 1 and claim(s)["state"] == "claimed" and claim(s)["body"] == B1
    assert s.db.one("SELECT state FROM op_operations WHERE kind='mail_send'")[0] == "unknown"
    assert any("reply claim(s) not completed" in r for r in risks) and any("external operation" in r for r in risks)           # durable risk, in the stored heartbeat event
    s.mail.lookup = real
    s.clock.t += timedelta(days=1); s.sched.heartbeat("hb-3"); settle(s); s.clock.t += timedelta(days=3); s.sched.heartbeat("hb-4"); settle(s)
    assert outbound(s) == 1 and bodies(s) == [B1] and claim(s)["state"] == "sent"                         # resolved with the original key, original body


# 8
def test_a_new_inbound_message_from_the_same_prospect_gets_its_own_reply(db_factory):
    s = sysm(db_factory(), [out(B1), out(B2, irt="e2")])
    add_task(s, "k-1"); s.orch.drain()
    s.mail.receive("p1", "Another question about the pilot.", "e2"); s.clock.t += timedelta(days=3)
    add_task(s, "k-2", ext="e2"); s.orch.drain()
    assert outbound(s) == 2 and sorted(bodies(s)) == sorted([B1, B2]) and claim(s, "e1")["body"] == B1 and claim(s, "e2")["body"] == B2


# 9
def test_discount_note_and_meeting_proposal_are_independent_of_the_reply_and_of_each_other(db_factory):
    s = sysm(db_factory())
    r = s.messenger.send("p1", "tpl-reply-v1", B1, "e1", purpose="reply"); assert r["message_id"]
    send = lambda body, purpose, tpl="tpl-reply-v1": s.messenger.send_checked("agent-sales", "p1", tpl, body, H, in_reply_to="e1", purpose=purpose)
    s.clock.t += timedelta(days=8)
    d = send("Good news: the owner approved a 5% discount on the pilot.", "discount_note"); assert d["sent"]
    s.clock.t += timedelta(days=8)
    m = send("Happy to talk. Proposed times: 2026-01-12T10:00. Reply with the exact time that suits you.", "meeting_proposal"); assert m["sent"]
    assert {c["purpose"] for c in [claim(s, "e1", p) for p in ("reply", "discount_note", "meeting_proposal")]} == {"reply", "discount_note", "meeting_proposal"}
    assert outbound(s) == 3
    s.clock.t += timedelta(days=8)
    again = send("Good news: the owner approved a 5% discount on the pilot.", "discount_note")            # identical retry: replayed, not re-sent
    assert again["sent"] and outbound(s) == 3
    other = send("Good news: the owner approved a 8% discount on the pilot.", "discount_note")           # different content: suppressed, not substituted
    assert other["sent"] is False and other["outcome"] == "SUPPRESSED" and outbound(s) == 3


def test_a_model_cannot_choose_the_purpose_of_its_message(db_factory):
    s = sysm(db_factory(), [out(B1, extra={"purpose": "discount_note"})]); add_task(s, "k-p"); s.orch.drain()
    assert [r[0] for r in s.db.all("SELECT purpose FROM op_reply_claims")] == ["reply"]


# 10, 11
def test_opt_out_creates_no_claim_and_sends_nothing(db_factory):
    s = sysm(db_factory(), [out(B1)]); s.mem.record_opt_out("p1", "test")
    add_task(s, "k-o"); s.orch.drain()
    assert outbound(s) == 0 and s.db.one("SELECT COUNT(*) FROM op_reply_claims")[0] == 0


def test_kill_switch_creates_no_claim_and_after_release_exactly_one_reply_is_sent(db_factory):
    s = sysm(db_factory(), [out(B1), out(B2), out(B2)])
    s.policy.set_kill(True, "test"); add_task(s, "k-k"); s.orch.drain()
    assert outbound(s) == 0 and s.db.one("SELECT COUNT(*) FROM op_reply_claims")[0] == 0
    s.policy.set_kill(False, "test")
    for i in range(1, 6):
        s.clock.t += timedelta(days=1); s.sched.heartbeat(f"hb-{i}"); settle(s)
    assert outbound(s) == 1                                                 # released: one reply
    add_task(s, "k-dup"); s.clock.t += timedelta(days=3); s.orch.drain()
    assert outbound(s) == 1                                                 # and no duplicate


# 12
@pytest.mark.parametrize("body", ["It costs $1 for the pilot.", "Use the api_key to log in."], ids=["price-denied", "secret-denied"])
def test_a_policy_denied_reply_creates_no_claim(db_factory, body):
    s = sysm(db_factory(), [out(body)]); add_task(s, "k-d"); s.orch.drain()
    assert outbound(s) == 0 and s.db.one("SELECT COUNT(*) FROM op_reply_claims")[0] == 0


def test_a_claim_never_authorises_an_action_policy_denies(db_factory):
    s = sysm(db_factory(), [out(B1)]); add_task(s, "k-1"); s.orch.drain(); assert claim(s)["state"] == "sent"
    s.mem.record_opt_out("p1", "later")                                      # the customer opts out AFTER the claim
    d = s.policy.evaluate(Action("send_message", "agent-conversation", {"prospect_id": "p1", "template_id": "tpl-reply-v1", "product_id": H, "body": B1, "claims": [], "in_reply_to": "e1"}))
    assert not d.permitted


# 13
def test_missing_invented_and_foreign_in_reply_to_are_denied(db_factory):
    s = sysm(db_factory()); seed_prospect(s, "p2"); s.mail.receive("p2", "hello", "e-other")
    ev = lambda **kw: s.policy.evaluate(Action("send_message", "agent-conversation", {"prospect_id": "p1", "template_id": "tpl-reply-v1", "product_id": H, "body": B1, "claims": [], **kw}))
    for kw in ({}, {"in_reply_to": None}, {"in_reply_to": "made-up"}, {"in_reply_to": "e-other"}):          # missing, invented, another prospect's message
        d = ev(**kw)
        assert d.outcome == "DENY" and "R14" in d.rule_ids, kw
    assert ev(in_reply_to="e1").permitted
    with pytest.raises(ValueError):
        s.messenger.send("p1", "tpl-reply-v1", B1, "made-up", purpose="reply")                              # the boundary refuses too
    assert s.db.one("SELECT COUNT(*) FROM op_reply_claims")[0] == 0


# claim lifecycle / database
def test_the_first_claim_is_immutable(db_factory):
    s = sysm(db_factory())
    a = reply_claims.acquire(s.db, "e1", "reply", "p1", "tpl-reply-v1", "k1", "first")
    b = reply_claims.acquire(s.db, "e1", "reply", "p1", "tpl-intro-v1", "k2", "second")
    assert a["body"] == b["body"] == "first" and b["send_key"] == "k1" and b["template_id"] == "tpl-reply-v1" and s.db.one("SELECT COUNT(*) FROM op_reply_claims")[0] == 1


def test_mark_sent_is_one_transaction(db_factory):
    s = sysm(db_factory()); reply_claims.acquire(s.db, "e1", "reply", "p1", "tpl-reply-v1", "k1", "first")
    real = s.db.execute
    def bad(sql, params=()):
        if "INTO op_replies" in sql:
            raise RuntimeError("write failed")
        return real(sql, params)
    s.db.execute = bad
    with pytest.raises(RuntimeError):
        reply_claims.mark_sent(s.db, "e1", "reply", "p1", "msg-x")
    s.db.execute = real
    assert claim(s)["state"] == "claimed" and s.db.one("SELECT COUNT(*) FROM op_replies")[0] == 0              # rolled back together


def test_migration_006_is_applied_once_and_is_idempotent(db_factory):
    db = db_factory(); db2 = db_factory()                                    # a second start on the same storage must not re-apply or fail
    name = "006_reply_claims.sql"
    assert db.one("SELECT COUNT(*) FROM op_schema_version WHERE name=?", (name,))[0] == 1 and db2.has_table("op_reply_claims")
    db.execute("INSERT INTO op_reply_claims (inbound_id, purpose, prospect_id, template_id, send_key, body, state, created_at) VALUES ('i','reply','p','t','k','b','claimed','now')")
    with pytest.raises(Exception) as e:
        db.execute("INSERT INTO op_reply_claims (inbound_id, purpose, prospect_id, template_id, send_key, body, state, created_at) VALUES ('i','reply','p','t','k2','b2','claimed','now')")
    assert db.is_unique_violation(e.value)                                   # (inbound_id, purpose) is unique


def test_a_claim_whose_send_never_happened_sends_the_original_body_not_the_new_one(db_factory):
    """Crash between the claim and the external send: the next attempt (with a different body) must send what was claimed, under the claimed key."""
    from operator_agent.services.messenger import send_key
    s = sysm(db_factory())
    reply_claims.acquire(s.db, "e1", "reply", "p1", "tpl-reply-v1", send_key("p1", "tpl-reply-v1", B1), B1)
    assert outbound(s) == 0
    r = s.messenger.send("p1", "tpl-reply-v1", B2, "e1", purpose="reply")
    assert outbound(s) == 1 and bodies(s) == [B1] and r["replayed_original"] is True and claim(s)["state"] == "sent"
    assert s.db.one("SELECT idempotency_key FROM op_messages WHERE template_id='tpl-reply-v1'")[0] == send_key("p1", "tpl-reply-v1", B1)
