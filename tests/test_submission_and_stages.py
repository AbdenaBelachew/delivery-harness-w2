"""Pipeline observability, submission and gateway attribution (run 01a29025 post-mortem).

Run 01a29025: verification blocked every attempt, so nothing was ever submitted; the failure text came from an EARLIER attempt, the
builder's reviewer was shown code that is replaced before shipping, and the order recorded no stage-level events and no statement of
which model gateway carried its traffic. These tests use the fake world/agent/examiner of test_pipeline.py. They prove the
harness's own behaviour; none of them proves a Sim Hours acceptance."""
import json

import pytest

from harness.delivery.agents import gateway_attribution
from harness.world.client import WorldError

from test_pipeline import FakeAgent, FakeExaminer, FakeWorld, mkorder, mkpipe, state


def events(db, oid="o1"):
    return [(r[0], r[1], r[2]) for r in db.conn.execute("SELECT stage,event,attempt FROM stage_events WHERE order_id=? ORDER BY id", (oid,))]


def detail(db, stage, event):
    return [r[0] for r in db.conn.execute("SELECT detail FROM stage_events WHERE stage=? AND event=? ORDER BY id", (stage, event))]


def audit(db, kind):
    return [r[0] for r in db.conn.execute("SELECT detail FROM audit_events WHERE kind=? ORDER BY id", (kind,))]


# ---------------------------------------------------------------- observable stages
def test_every_stage_records_a_start_and_a_completion(tmp_path):
    p, db, _ = mkpipe(tmp_path); mkorder(db, "o1"); p.run_order("o1")
    ev = events(db)
    for stage in ("DISCOVER", "ANALYSE", "PLAN", "IMPLEMENT", "REVIEW", "EVALUATE", "VERIFY", "SUBMIT"):
        assert (stage, "start", 0) in ev and (stage, "complete", 0) in ev, stage
    order = [s for s, e, _ in ev if e == "start"]
    assert order == ["DISCOVER", "ANALYSE", "PLAN", "IMPLEMENT", "REVIEW", "EVALUATE", "VERIFY", "SUBMIT"]
    assert not [x for x in ev if x[1] == "fail"]


def test_failed_verification_is_a_fail_event_with_the_reason_and_the_order_never_reaches_submit(tmp_path):
    p, db, reg = mkpipe(tmp_path, examiner=FakeExaminer(ok=False)); w = p.world; mkorder(db, "o1"); p.run_order("o1")
    assert state(db, "o1") == "failed" and reg.active("prod-o1") is None
    assert not hasattr(w, "marked"), "a build that failed verification must never be reported to the scenario"
    assert len(detail(db, "VERIFY", "fail")) == 3 and all("check failed" in d or "requirement" in d for d in detail(db, "VERIFY", "fail"))
    assert not any(s == "SUBMIT" for s, _, _ in events(db))
    assert "release gate not passed after 3 attempts" in audit(db, "order_failed")[0]


def test_each_retry_records_why_it_was_made_and_retries_are_bounded(tmp_path):
    agent = FakeAgent()
    p, db, _ = mkpipe(tmp_path, agent=agent, examiner=FakeExaminer(ok=False)); mkorder(db, "o1"); p.run_order("o1")
    assert [c[0] for c in agent.calls].count("IMPLEMENT") == 3
    starts = detail(db, "IMPLEMENT", "start")
    assert starts[0] == "" and all(d.startswith("retry after: ") and d != "retry after: " for d in starts[1:])


def test_the_failure_reason_is_from_the_last_attempt_not_an_earlier_one(tmp_path):
    """Run 01a29025 ended with attempt 3's review rejecting, but reported attempt 2's failed checks."""
    class Flaky(FakeExaminer):
        def run(self, path, mold):
            self.n = getattr(self, "n", 0) + 1
            return super().run(path, mold) if self.n < 3 else super().run(path, mold)

    class RejectLast(FakeAgent):
        def run(self, stage, model, payload):
            r = super().run(stage, model, payload)
            if stage == "REVIEW" and len([c for c in self.calls if c[0] == "REVIEW"]) == 3:
                r.output["approved"] = False
                r.output["issues"] = ["third attempt is wrong"]
            return r

    p, db, _ = mkpipe(tmp_path, agent=RejectLast(), examiner=Flaky(ok=False)); mkorder(db, "o1"); p.run_order("o1")
    msg = audit(db, "order_failed")[0]
    assert "third attempt is wrong" in msg and "review requested changes" in msg


def test_a_rejecting_review_blocks_release_even_when_verification_passes(tmp_path):
    p, db, reg = mkpipe(tmp_path, agent=FakeAgent(approve=False)); mkorder(db, "o1"); p.run_order("o1")
    assert state(db, "o1") == "failed" and reg.active("prod-o1") is None
    assert any("review requested changes" in d for d in detail(db, "VERIFY", "complete") + audit(db, "order_failed"))


def test_the_reviewer_is_shown_what_will_ship_not_what_was_replaced(tmp_path):
    agent = FakeAgent()
    p, db, _ = mkpipe(tmp_path, agent=agent); mkorder(db, "o1"); p.run_order("o1")
    review = json.loads(next(c[2] for c in agent.calls if c[0] == "REVIEW"))
    assert "app.py" in review["files"] and "return 1" in review["files"]["app.py"]
    assert "world_mcp.py" not in review["files"]


# ---------------------------------------------------------------- submission is explicit, validated, and gates "live"
def test_a_confirmed_submission_is_recorded_and_only_then_the_order_is_live(tmp_path):
    p, db, _ = mkpipe(tmp_path); mkorder(db, "o1"); p.run_order("o1")
    assert state(db, "o1") == "live" and len(p.world.marked) == 1
    assert db.conn.execute("SELECT outcome FROM stage_ledger WHERE stage='SUBMIT'").fetchone()[0] == "accepted"
    assert audit(db, "build_marked_complete")


@pytest.mark.parametrize("reply", [{"accepted": False, "reason": "no endpoints"}, {"ok": False}, {"status": "rejected", "message": "bad"}])
def test_a_declined_submission_is_a_failure_not_a_success(tmp_path, reply):
    w = FakeWorld(); w.mark_build_complete = lambda oid, rel: reply
    p, db, _ = mkpipe(tmp_path, world=w); mkorder(db, "o1"); p.run_order("o1")
    assert state(db, "o1") == "failed"
    assert db.conn.execute("SELECT outcome FROM stage_ledger WHERE stage='SUBMIT'").fetchone()[0] == "failed"
    assert not audit(db, "build_marked_complete") and audit(db, "submission_failed")
    assert ("SUBMIT", "fail", 0) in events(db)


def test_a_transient_world_failure_is_retried_then_confirmed(tmp_path):
    w, calls = FakeWorld(), []

    def flaky(oid, rel):
        calls.append(rel)
        if len(calls) < 3:
            raise WorldError("mark_build_complete failed: unavailable", "unavailable")
        return {"accepted": True}
    w.mark_build_complete = flaky
    p, db, _ = mkpipe(tmp_path, world=w); mkorder(db, "o1"); p.run_order("o1")
    assert len(calls) == 3 and state(db, "o1") == "live"


def test_submission_gives_up_after_three_attempts_and_the_order_fails(tmp_path):
    w, calls = FakeWorld(), []

    def down(oid, rel):
        calls.append(1)
        raise WorldError("down", "unavailable")
    w.mark_build_complete = down
    p, db, _ = mkpipe(tmp_path, world=w); mkorder(db, "o1"); p.run_order("o1")
    assert len(calls) == 3 and state(db, "o1") == "failed"


@pytest.mark.parametrize("code", ["run_ended", "run_expired"])
def test_an_ended_run_is_not_retried(tmp_path, code):
    w, calls = FakeWorld(), []

    def ended(oid, rel):
        calls.append(1)
        raise WorldError("mark_build_complete failed: " + code, code)
    w.mark_build_complete = ended
    p, db, _ = mkpipe(tmp_path, world=w); mkorder(db, "o1"); p.run_order("o1")
    assert len(calls) == 1 and state(db, "o1") == "failed"


def test_a_change_order_is_reported_live_and_validated(tmp_path):
    p, db, reg = mkpipe(tmp_path); mkorder(db, "o1"); p.run_order("o1")
    mkorder(db, "o2", "change", product_id="prod-o1"); p.run_order("o2")
    assert state(db, "o2") == "live" and p.world.live and p.world.live[0][0] == "o2"
    assert audit(db, "change_reported_live")


def test_a_declined_change_report_fails_the_change_order(tmp_path):
    w = FakeWorld(); w.report_change_live = lambda *a: {"accepted": False}
    p, db, reg = mkpipe(tmp_path, world=w); mkorder(db, "o1"); p.run_order("o1")
    mkorder(db, "o2", "change", product_id="prod-o1"); p.run_order("o2")
    assert state(db, "o2") == "failed" and not audit(db, "change_reported_live")


# ---------------------------------------------------------------- model gateway attribution
def test_public_provider_gateway_is_reported_as_not_attributable_and_no_key_is_recorded():
    info = gateway_attribution(None, "https://openrouter.ai/api/v1", "openai_chat", {"strong": "m"}, True)
    assert info["source"] == "environment" and info["host"] == "openrouter.ai" and info["public_provider"]
    assert info["sim_hours_attributable"] is False and "cost not measured" in info["note"]
    assert "api_key" not in json.dumps(info) and "/api/v1" not in json.dumps(info)


def test_sandbox_supplied_gateway_and_order_gateway_are_attributable():
    assert gateway_attribution(None, "https://gateway.simhours.example/v1", "openai_chat", {}, True)["sim_hours_attributable"] is True
    order = gateway_attribution({"base_url": "https://api.openai.com/v1", "api_key": "sk-secret-value-1", "protocol": "openai_chat"})
    assert order["source"] == "order.model_gateway" and order["sim_hours_attributable"] is True
    assert "sk-secret-value-1" not in json.dumps(order)


def test_no_gateway_host_is_not_attributable():
    assert gateway_attribution(None, "", "", {}, False)["sim_hours_attributable"] is False


def test_each_order_records_its_gateway_attribution_with_the_run_id(tmp_path, caplog):
    caplog.set_level("INFO")
    p, db, _ = mkpipe(tmp_path)
    p.attribution_for = lambda payload: gateway_attribution(payload.get("model_gateway"), "https://openrouter.ai/api/v1", "openai_chat", {"strong": "m"}, True)
    mkorder(db, "o1"); p.run_order("o1")
    rec = json.loads(audit(db, "model_gateway")[0])
    assert rec["run_id"] == "run-1" and rec["host"] == "openrouter.ai" and rec["sim_hours_attributable"] is False
    warned = [r for r in caplog.records if "model_gateway_attribution" in r.getMessage() and r.levelname == "WARNING"]
    assert warned and "sk-" not in warned[0].getMessage()


def test_an_attribution_failure_never_stops_an_order(tmp_path):
    p, db, _ = mkpipe(tmp_path)
    p.attribution_for = lambda payload: (_ for _ in ()).throw(RuntimeError("boom"))
    mkorder(db, "o1"); p.run_order("o1")
    assert state(db, "o1") == "live" and "RuntimeError" in audit(db, "model_gateway")[0]


def test_cost_is_measured_per_stage_from_what_the_agent_reported(tmp_path):
    p, db, _ = mkpipe(tmp_path); mkorder(db, "o1"); p.run_order("o1")
    rows = db.conn.execute("SELECT stage,cost_usd,tokens_in,run_id FROM (SELECT stage,cost_usd,tokens_in,simhours_run_id AS run_id FROM stage_ledger)").fetchall()
    model_rows = [r for r in rows if r[0] in {"ANALYSE", "PLAN", "IMPLEMENT", "REVIEW"}]
    assert model_rows and all(r[1] > 0 and r[2] > 0 and r[3] == "run-1" for r in model_rows)


def test_gateway_status_reports_attribution_without_secrets():
    from fastapi.testclient import TestClient
    from harness.api.main import create_app
    from harness.core.config import Config
    from harness.core.db import Db
    cfg = Config("https://openrouter.ai/api/v1", "", "sk-do-not-print", 0.5, "", "./workdir", 8080, "s")
    body = TestClient(create_app(cfg, Db(), pipeline=None)).get("/gateway-status").json()
    assert "attribution" in body and "sk-do-not-print" not in json.dumps(body)
