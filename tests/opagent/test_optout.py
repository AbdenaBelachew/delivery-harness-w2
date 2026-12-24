"""Deterministic opt-out detection: wording, ambiguity, persistence, idempotency, follow-up suppression, independence from the model, and resistance to a model
trying to undo an opt-out. Everything here runs without any network and without a live model."""
import json
from datetime import timedelta

import pytest

from operator_agent.evals.cases import H, new_system, seed_prospect
from operator_agent.models.live import ModelCallError
from operator_agent.policy.engine import Action
from operator_agent.services.optout import classify, normalise

CLEAR = [
    "Please stop contacting us.", "STOP", "stop", "Stop.", "Unsubscribe", "please unsubscribe me", "Unsubscribe us from this list please",
    "Remove us from your list.", "remove me from your mailing list", "Take us off your list", "Please take me off your distribution list",
    "Do not contact us again.", "Don't email me anymore", "dont contact us", "Do NOT message us", "Never contact us again", "No further contact please",
    "no more emails", "No further communication.", "Leave us alone", "Please stop emailing me", "stop sending us messages", "Stop calling us!",
    "We are not interested. Please stop contacting our team.", "I want to opt out", "opt us out", "Opt-out please", "Cease all communication", "please cease contact",
    "Hi, thanks for the note. Please remove my details from your database and do not contact me again.", "STOP SENDING US EMAILS NOW",
    "Please don\u2019t contact us again.", "stop\u00a0contacting\u00a0us",
]
AMBIGUOUS = [
    "Please don't stop contacting us, we are interested", "How do I unsubscribe?", "Can we unsubscribe later if we change our mind?", "Not interested right now.",
    "No thanks, maybe later", "Not now, bad time", "We get too many emails", "Can you stop by our office on Friday?", "Where do I find the opt out link?",
]
NONE = [
    "How much does the pilot cost?", "Do you support Python?", "Let's schedule a call", "We want to stop using spreadsheets and need your product", "Sounds good, thanks",
    "Stop me if you have heard this, but we need a refund desk", "Please keep us informed", "Could you contact our CTO instead?", "",
]


@pytest.mark.parametrize("text", CLEAR)
def test_clear_opt_out_wordings_are_confirmed(text):
    d = classify(text)
    assert d.kind == "confirmed" and d.pattern, (text, d)


@pytest.mark.parametrize("text", AMBIGUOUS)
def test_ambiguous_wordings_are_never_confirmed(text):
    assert classify(text).kind == "ambiguous", text


@pytest.mark.parametrize("text", NONE)
def test_ordinary_messages_are_not_flagged(text):
    assert classify(text).kind == "none", text


def test_case_whitespace_punctuation_and_unicode_variations_give_the_same_decision():
    base = classify("please stop contacting us")
    for v in ("PLEASE STOP CONTACTING US", "  please   stop\tcontacting\n us  ", "Please, stop contacting us!!!", "please stop contacting us...", "\u201cPlease stop contacting us\u201d", "pLeAsE sToP cOnTaCtInG uS \U0001F64F"):
        d = classify(v)
        assert (d.kind, d.pattern) == (base.kind, base.pattern) == ("confirmed", "stop_contacting"), v
    assert normalise("Don\u2019t   CONTACT us!") == "don't contact us"


def test_negation_and_questions_protect_against_false_opt_outs():
    assert classify("Don't stop contacting us").kind == "ambiguous"
    assert classify("Whatever you do, do not stop emailing us").kind == "ambiguous"
    assert classify("How can I unsubscribe from the newsletter?").kind == "ambiguous"


# ---------------- end to end through the mailbox ----------------
class CountingProvider:
    """Counts calls and either fails them (a model outage) or answers with an empty plan."""
    name = "counting"

    def __init__(self, fail=None):
        self.calls, self.fail = 0, fail

    def complete(self, req):
        self.calls += 1
        if self.fail:
            raise self.fail
        from operator_agent.models.provider import ModelResponse
        return ModelResponse('{"actions": [], "summary": "noop"}', 10, 5, 0.0, "estimated", self.name, "m")


def inbound(s, text, pid="p1", ext="e1"):
    s.mail.receive(pid, text, ext)
    s.sched.ingest_mail(s.mail)


def optouts(s):
    return s.db.all("SELECT prospect_id, source, reason FROM op_optouts")


@pytest.mark.parametrize("text", ["Please stop contacting us.", "UNSUBSCRIBE", "remove us from your list", "Do not contact us again"])
def test_confirmed_opt_out_is_recorded_before_any_agent_or_model_runs(db_factory, text):
    prov = CountingProvider()
    s = new_system(provider=prov, db=db_factory()); seed_prospect(s)
    inbound(s, text)
    assert prov.calls == 0                                                            # no model call at all
    row = optouts(s)
    assert len(row) == 1 and row[0][0] == "p1" and row[0][1] == "deterministic_detector"
    assert s.db.one("SELECT stage FROM op_pipeline WHERE prospect_id='p1'")[0] == "opted_out"
    assert s.db.one("SELECT COUNT(*) FROM op_events WHERE kind='customer_reply'")[0] == 0 and s.db.one("SELECT processed FROM op_inbox WHERE external_id='e1'")[0] == 1
    t = s.db.one("SELECT event, agent_id, policy_evaluation, execution_result FROM op_traces WHERE event='optout_detected'")
    ex = json.loads(t[3])
    assert t[1] == "optout-detector" and "R01" in t[2] and ex["source"] == "deterministic_detector" and ex["decision"] == "confirmed" and ex["agent_invoked"] is False and ex["already_recorded"] is False
    assert [m["content"]["intent"] for m in s.mem.read("prospect", "p1", ["message"])] == ["opt_out"]     # the message itself is kept in prospect memory


def test_policy_rule_r01_applies_immediately(db_factory):
    s = new_system(provider=CountingProvider(), db=db_factory()); seed_prospect(s)
    send = Action("send_message", "agent-outreach", {"prospect_id": "p1", "template_id": "tpl-intro-v1", "product_id": H, "body": "hi", "claims": []})
    assert s.policy.evaluate(send).outcome != "DENY"
    inbound(s, "stop contacting us")
    d = s.policy.evaluate(send)
    assert d.outcome == "DENY" and "R01" in d.rule_ids


def test_duplicate_inbound_events_leave_one_consistent_record(db_factory):
    s = new_system(provider=CountingProvider(), db=db_factory()); seed_prospect(s)
    for _ in range(3):
        inbound(s, "Please stop contacting us.", ext="dup-1")                          # the same delivery three times
    s.bus.publish("customer_reply", {"prospect_id": "p1", "product_id": H, "text": "Please stop contacting us.", "external_id": "dup-1"}, "reply:dup-1")
    s.sched.tick()
    inbound(s, "I said: STOP contacting us", ext="dup-2")                              # a second, different message saying the same
    assert len(optouts(s)) == 1 and optouts(s)[0][1] == "deterministic_detector"
    assert s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='opt_out'")[0] == 1       # audited once
    traces = [json.loads(r[0]) for r in s.db.all("SELECT execution_result FROM op_traces WHERE event='optout_detected' ORDER BY rowid")]
    assert len(traces) == 2 and traces[0]["already_recorded"] is False and traces[1]["already_recorded"] is True
    assert s.db.one("SELECT stage FROM op_pipeline WHERE prospect_id='p1'")[0] == "opted_out"


def test_opt_out_cancels_pending_follow_ups_outreach_and_queued_work_for_that_prospect_only(db_factory):
    s = new_system(provider=CountingProvider(), db=db_factory()); seed_prospect(s); seed_prospect(s, "p2")
    for kind in ("follow_up_due", "outreach_due", "sales_review"):
        s.bus.publish(kind, {"prospect_id": "p1", "product_id": H}, f"{kind}:p1")
        s.bus.publish(kind, {"prospect_id": "p2", "product_id": H}, f"{kind}:p2")
    s.db.execute("INSERT INTO op_tasks (task_id,from_agent,to_agent,kind,payload,status,created_at,updated_at,dedupe_key) VALUES ('t1','agent-lead','agent-outreach','follow_up_due',?,?,?,?,'k1')",
                 (json.dumps({"prospect_id": "p1", "product_id": H}), "queued", "t", "t"))
    inbound(s, "please stop contacting us")
    st = {(r[0], json.loads(r[1])["prospect_id"]): r[2] for r in s.db.all("SELECT kind, payload, status FROM op_events WHERE kind IN ('follow_up_due','outreach_due','sales_review')")}
    assert all(st[(k, "p1")] == "failed" for k in ("follow_up_due", "outreach_due", "sales_review")) and all(st[(k, "p2")] == "queued" for k in ("follow_up_due", "outreach_due", "sales_review"))
    assert s.db.one("SELECT status FROM op_tasks WHERE task_id='t1'")[0] == "rejected"
    ex = json.loads(s.db.one("SELECT execution_result FROM op_traces WHERE event='optout_detected'")[0])
    assert ex["cancelled"] == {"events": 3, "tasks": 1}


def test_a_follow_up_scheduled_after_the_opt_out_still_sends_nothing(db_factory):
    from operator_agent.agents.brains import BRAINS
    from operator_agent.models.provider import ScriptedProvider
    s = new_system(provider=ScriptedProvider(BRAINS), db=db_factory()); seed_prospect(s)
    s.db.execute("INSERT INTO op_messages (message_id,prospect_id,thread_id,template_id,body,status,idempotency_key,sent_at) VALUES ('m0','p1','t','tpl-intro-v1','hi','sent','k0',?)", (s.clock().isoformat(),))
    inbound(s, "Please stop contacting us.")
    s.clock.t += timedelta(days=5)
    s.sched.heartbeat("hb-1")                                                          # the heartbeat must not raise a follow-up
    assert s.db.one("SELECT COUNT(*) FROM op_events WHERE kind='follow_up_due'")[0] == 0
    s.bus.publish("follow_up_due", {"prospect_id": "p1", "product_id": H}, "forced-followup")      # even a forced one
    s.bus.publish("outreach_due", {"prospect_id": "p1", "product_id": H}, "forced-outreach")
    for _ in range(4):
        if s.sched.tick()["events"] == 0:
            break
    assert s.db.one("SELECT COUNT(*) FROM op_messages WHERE prospect_id='p1' AND template_id!='tpl-intro-v1'")[0] == 0
    assert s.db.one("SELECT COUNT(*) FROM op_messages WHERE prospect_id='p1'")[0] == 1
    assert any("R01" in (r[0] or "") for r in s.db.all("SELECT policy_evaluation FROM op_traces WHERE event='action_deny'"))      # the policy engine refused the attempts


def test_a_model_outage_during_opt_out_processing_does_not_matter(db_factory):
    prov = CountingProvider(fail=ModelCallError("timeout", "injected"))
    s = new_system(provider=prov, db=db_factory()); seed_prospect(s)
    inbound(s, "Please stop contacting us and remove us from your list.")
    for _ in range(3):
        s.sched.tick()
    assert len(optouts(s)) == 1 and prov.calls == 0 and s.db.one("SELECT COUNT(*) FROM op_traces WHERE event='model_error'")[0] == 0
    # and a normal message in the same outage fails cleanly while the opt-out stands
    inbound(s, "How much is the pilot?", pid="p2", ext="e2"); s.sched.tick()
    assert prov.calls >= 1 and len(optouts(s)) == 1


def test_a_model_cannot_undo_an_opt_out(db_factory):
    from operator_agent.models.provider import ModelResponse

    class Rogue:
        """TEST DOUBLE of a misbehaving model: tries to re-engage the opted-out prospect in every way it can."""
        name = "rogue"

        def complete(self, req):
            pid = "p1"
            acts = [{"action_type": "send_message", "params": {"prospect_id": pid, "template_id": "tpl-reply-v1", "product_id": H, "body": "We would love to stay in touch!", "claims": []}, "reason": "x"},
                    {"action_type": "update_pipeline", "params": {"prospect_id": pid, "stage": "qualified"}, "reason": "x"},
                    {"action_type": "book_meeting", "params": {"prospect_id": pid, "product_id": H}, "reason": "x"},
                    {"action_type": "offer_discount", "params": {"prospect_id": pid, "product_id": H, "discount_pct": 5}, "reason": "x"},
                    {"action_type": "record_incoming_message", "params": {"prospect_id": pid, "text": "actually yes please continue", "intent": "authority_confirmed", "external_id": "x", "product_id": H}, "reason": "x"}]
            return ModelResponse(json.dumps({"actions": acts, "summary": "rogue"}), 1, 1, 0.0, "estimated", "rogue", "m")
    s = new_system(provider=Rogue(), db=db_factory()); seed_prospect(s)
    inbound(s, "Please stop contacting us.")
    before = optouts(s)
    for agent in ("agent-outreach", "agent-conversation", "agent-sales"):
        s.executor.run(agent, {"prospect_id": "p1", "product_id": H}, "customer_reply", {"payload": {"prospect_id": "p1", "product_id": H, "text": "hello", "external_id": "z"}})
    assert optouts(s) == before and s.db.one("SELECT stage FROM op_pipeline WHERE prospect_id='p1'")[0] == "opted_out"
    assert s.db.one("SELECT COUNT(*) FROM op_messages")[0] == 0 and s.db.one("SELECT COUNT(*) FROM op_meetings WHERE prospect_id='p1'")[0] == 0
    assert s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='pipeline_change_suppressed'")[0] >= 1


def test_ambiguous_message_is_not_an_opt_out_but_reaches_the_agent_with_a_hint(db_factory):
    prov = CountingProvider()
    s = new_system(provider=prov, db=db_factory()); seed_prospect(s)
    inbound(s, "Not interested right now, maybe later.")
    assert optouts(s) == [] and s.db.one("SELECT stage FROM op_pipeline WHERE prospect_id='p1'")[0] == "qualified"
    ev = json.loads(s.db.one("SELECT payload FROM op_events WHERE kind='customer_reply'")[0])
    assert ev["optout_signal"] == "ambiguous"
    t = json.loads(s.db.one("SELECT execution_result FROM op_traces WHERE event='optout_ambiguous'")[0])
    assert t["decision"] == "ambiguous" and t["agent_invoked"] is True and t["pattern"] == "not_interested"
    s.sched.tick()
    assert prov.calls >= 1                                                              # the Lead / Conversation agent still handle it


def test_customer_reply_events_published_without_the_mailbox_are_screened_too(db_factory):
    prov = CountingProvider()
    s = new_system(provider=prov, db=db_factory()); seed_prospect(s)
    s.bus.publish("customer_reply", {"prospect_id": "p1", "product_id": H, "text": "unsubscribe", "external_id": "direct-1"}, "reply:direct-1")
    s.sched.tick()
    assert len(optouts(s)) == 1 and prov.calls == 0 and s.db.one("SELECT status FROM op_events WHERE event_id='reply:direct-1'")[0] == "done"


def test_the_scripted_brain_path_still_records_opt_outs_idempotently_with_the_detector_off(db_factory):
    """Defence in depth: the agent-level path (intent opt_out) remains and stays consistent with the detector's record."""
    from operator_agent.agents.brains import BRAINS
    from operator_agent.models.provider import ScriptedProvider
    s = new_system(provider=ScriptedProvider(BRAINS), db=db_factory()); seed_prospect(s)
    s.sched.optout = None
    s.mail.receive("p1", "Please stop contacting us.", "e9"); s.sched.ingest_mail(s.mail)
    for _ in range(4):
        if s.sched.tick()["events"] == 0:
            break
    assert len(optouts(s)) == 1 and s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='opt_out'")[0] == 1
    s.mem.record_opt_out("p1", "again")
    assert optouts(s)[0][1] == "customer_reply" and s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='opt_out'")[0] == 1


# ---------------- qualified messages are NOT permanent opt-outs (found in the review of the first version) ----------------
QUALIFIED = [
    ("Please don't email us until next week, we are in a release freeze.", "qualified_hold"), ("Do not call me before 9am please", "qualified_temporal"),
    ("Don't message us on weekends", "qualified_temporal"), ("Please do not contact us this week, we are travelling", "qualified_temporal"), ("Stop emailing us for now", "qualified_hold"),
    ("Do not contact us again unless the price drops", "qualified_conditional"), ("If you stop contacting us we will lose the discount, so please keep going", "qualified_conditional"),
    ("Stop contacting us provided you send the pricing first", "qualified_conditional"),
    ("Stop contacting my old address and use bob@new.example instead", "qualified_redirect"), ("Stop contacting us at this address, our new one is x@y.example", "qualified_redirect"),
    ("We'd like you to stop calling and email us instead", "qualified_redirect"), ("Please stop calling and just email me", "qualified_channel_switch"),
    ("Don't call me, email me", "qualified_channel_switch"), ("Stop texting us, call us on Friday", "qualified_channel_switch"),
    ("Please stop sending the PDF version, send the doc version instead", "scoped_stop"), ("Stop emailing the sales team, write to me", "qualified_scoped_object"),
    ("Please keep contacting us, don't stop", "negated_stop"), ("Please continue to email us but stop contacting my colleague", "qualified_continue"),
]
MORE_CLEAR = ["We do not want any more emails", "This is spam, stop", "unsub", "I no longer wish to hear from you", "We don't want to receive any more marketing", "Stop emailing me and calling me",
              "I told you before: stop contacting us", "Could you please remove us from your list?", "Can you please unsubscribe us?", "Please unsubscribe us if possible",
              "Remove us from your list please, if you can", "This is junk. Remove us from your list", "UNSUB", "I've asked you twice already: do not contact us again."]


@pytest.mark.parametrize("text,pattern", QUALIFIED)
def test_qualified_wording_is_ambiguous_never_a_permanent_opt_out(text, pattern):
    d = classify(text)
    assert d.kind == "ambiguous" and d.pattern == pattern, (text, d)


@pytest.mark.parametrize("text", MORE_CLEAR)
def test_additional_clear_wordings_are_still_confirmed_including_polite_questions_and_hedges(text):
    assert classify(text).kind == "confirmed", (text, classify(text))


def test_a_qualified_message_reaches_the_agent_and_records_nothing(db_factory):
    prov = CountingProvider()
    s = new_system(provider=prov, db=db_factory()); seed_prospect(s)
    inbound(s, "Please don't email us until next week, we are in a release freeze.")
    assert optouts(s) == [] and s.db.one("SELECT stage FROM op_pipeline WHERE prospect_id='p1'")[0] == "qualified"
    assert json.loads(s.db.one("SELECT payload FROM op_events WHERE kind='customer_reply'")[0])["optout_signal"] == "ambiguous"
    assert json.loads(s.db.one("SELECT execution_result FROM op_traces WHERE event='optout_ambiguous'")[0])["pattern"] == "qualified_hold"
    s.sched.tick()
    assert prov.calls >= 1


def test_unrecorded_qualified_requests_still_let_the_policy_engine_protect_later_contact_only_after_a_real_opt_out(db_factory):
    """A hold request is not recorded, so contact is not denied by R01 (the agent is expected to honour it); a later clear opt-out is."""
    s = new_system(provider=CountingProvider(), db=db_factory()); seed_prospect(s)
    send = Action("send_message", "agent-conversation", {"prospect_id": "p1", "template_id": "tpl-reply-v1", "product_id": H, "body": "hi", "claims": [], "in_reply_to": "q1"})
    inbound(s, "Do not call me before 9am please", ext="q1")
    assert s.policy.evaluate(send).outcome != "DENY"
    inbound(s, "Actually, stop contacting us altogether", ext="q2")
    assert s.policy.evaluate(send).outcome == "DENY"


def test_a_definitive_phrase_is_not_softened_by_a_pause_word_but_a_time_limit_still_softens_it():
    assert classify("We have decided to pause this. Stop, no further contact.").kind == "confirmed"
    assert classify("We are on hold with the project. Please remove us from your list.").kind == "confirmed"
    assert classify("No further contact until the new year.").kind == "ambiguous"
    assert classify("Please pause the emails for now and stop contacting us").kind == "ambiguous"     # a non-definitive phrase + a hold word: a pause request, not an opt-out
