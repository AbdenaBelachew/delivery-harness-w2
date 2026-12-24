"""Service model selection (live or scripted, explicit, no fallback) and the owner-change path (a rule or price changed over HTTP is used by the next decision).
LOCAL tests only: the live provider here talks to a mocked transport, never a network; nothing here is Sim Hours evidence."""
import json
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from operator_agent.api.app import Settings, StartupError, create_app
from operator_agent.db import OpDb
from operator_agent.evals.cases import H, new_system, seed_prospect
from operator_agent.launcher import load_env_file, summary
from operator_agent.policy.engine import Action
from operator_agent.provider_select import ProviderConfigError, resolve_provider
from operator_agent.services.owner_change import OwnerChangeError, apply_owner_change

TOKEN = "t" * 24
KEY = "sk-test-secret-value-1234567890"
LIVE_ENV = {"SIMHOURS_MODEL_OPENAI_BASE_URL": "https://gateway.example.test/v1", "SIMHOURS_MODEL_API_KEY": KEY, "HARNESS_MODEL_CHEAP": "test/model", "OPERATOR_LIVE_RETRIES": "0"}


def auth():
    return {"Authorization": f"Bearer {TOKEN}"}


def set_env(monkeypatch, **kv):
    for k, v in kv.items():
        monkeypatch.setenv(k, v)


def ok_transport(calls):
    def handler(request: httpx.Request):
        calls.append(request)
        body = {"choices": [{"message": {"content": json.dumps({"actions": [], "summary": "nothing to do"})}}], "usage": {"prompt_tokens": 100, "completion_tokens": 10}, "model": "test/model"}
        return httpx.Response(200, json=body)
    return httpx.MockTransport(handler)


# ======================================================== provider selection
def clear_live_env(monkeypatch):
    for k in ("SIMHOURS_MODEL_OPENAI_BASE_URL", "SIMHOURS_MODEL_API_KEY", "HARNESS_MODEL_CHEAP", "OPERATOR_LIVE_MODEL", "OPERATOR_MODEL_PROVIDER"):
        monkeypatch.delenv(k, raising=False)


def test_no_provider_and_no_gateway_settings_refuses_to_start(monkeypatch):
    clear_live_env(monkeypatch)
    with pytest.raises(StartupError, match="OPERATOR_MODEL_PROVIDER is not set and the live gateway settings are incomplete"):
        with TestClient(create_app(Settings(admin_token=TOKEN, model_provider=""), db=OpDb(":memory:"))):
            pass


def test_from_env_has_no_default_provider(monkeypatch):
    monkeypatch.delenv("OPERATOR_MODEL_PROVIDER", raising=False)
    assert Settings.from_env().model_provider == ""


def test_an_unknown_provider_name_refuses_to_start():
    with pytest.raises(StartupError, match="not valid"):
        with TestClient(create_app(Settings(admin_token=TOKEN, model_provider="openai"), db=OpDb(":memory:"))):
            pass


def test_live_without_configuration_refuses_to_start_and_does_not_fall_back_to_scripted(monkeypatch):
    for k in LIVE_ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.delenv("OPERATOR_LIVE_MODEL", raising=False)
    with pytest.raises(StartupError, match="live model not configured"):
        with TestClient(create_app(Settings(admin_token=TOKEN, model_provider="live"), db=OpDb(":memory:"))):
            pass


def test_an_unset_provider_with_complete_gateway_settings_uses_live_and_says_it_was_inferred(monkeypatch):
    set_env(monkeypatch, **LIVE_ENV)
    monkeypatch.delenv("OPERATOR_MODEL_PROVIDER", raising=False)
    calls = []
    app = create_app(Settings(admin_token=TOKEN, model_provider=""), db=OpDb(":memory:"), model_transport=ok_transport(calls))
    with TestClient(app) as c:
        m = c.get("/readyz").json()["model"]
        assert m["provider"] == "live" and m["selected_by"].startswith("inferred") and type(app.state.system.provider).__name__ == "LiveModelProvider"


def test_an_explicit_scripted_is_never_overridden_by_gateway_settings_that_happen_to_be_present(monkeypatch):
    set_env(monkeypatch, **LIVE_ENV)
    with TestClient(create_app(Settings(admin_token=TOKEN, model_provider="scripted"), db=OpDb(":memory:"))) as c:
        m = c.get("/readyz").json()["model"]
        assert m["provider"] == "scripted" and m["selected_by"] == "OPERATOR_MODEL_PROVIDER"


def test_an_unset_provider_with_incomplete_gateway_settings_still_refuses(monkeypatch):
    clear_live_env(monkeypatch)
    set_env(monkeypatch, SIMHOURS_MODEL_OPENAI_BASE_URL="https://gateway.example.test/v1", SIMHOURS_MODEL_API_KEY=KEY)     # no model id
    with pytest.raises(ProviderConfigError, match="incomplete"):
        resolve_provider("")


def test_live_with_bad_hard_limits_refuses_to_start():
    with pytest.raises(ProviderConfigError, match="must be a number"):
        resolve_provider("live", {**LIVE_ENV, "OPERATOR_LIVE_HARD_MAX_USD": "lots"})
    with pytest.raises(ProviderConfigError, match="must not be negative"):
        resolve_provider("live", {**LIVE_ENV, "OPERATOR_LIVE_HARD_MAX_CALLS": "-5"})


def test_hard_limits_are_off_unless_set_and_the_owner_budgets_remain_the_cap():
    prov, info = resolve_provider("live", LIVE_ENV)
    assert info["process_hard_limits"] == {"calls": None, "usd": None} and prov.budget.max_calls == float("inf") and prov.budget.max_usd == float("inf")
    prov0, info0 = resolve_provider("live", {**LIVE_ENV, "OPERATOR_LIVE_HARD_MAX_CALLS": "0", "OPERATOR_LIVE_HARD_MAX_USD": ""})
    assert info0["process_hard_limits"] == {"calls": None, "usd": None}
    _, info2 = resolve_provider("live", {**LIVE_ENV, "OPERATOR_LIVE_HARD_MAX_CALLS": "3", "OPERATOR_LIVE_HARD_MAX_USD": "1.5"})
    assert info2["process_hard_limits"] == {"calls": 3, "usd": 1.5}


def test_reaching_an_opt_in_hard_limit_is_loud_in_readyz_and_in_the_traces(monkeypatch):
    set_env(monkeypatch, **LIVE_ENV, OPERATOR_LIVE_HARD_MAX_CALLS="1")
    calls = []
    app = create_app(Settings(admin_token=TOKEN, model_provider="live"), db=OpDb(":memory:"), model_transport=ok_transport(calls))
    with TestClient(app) as c:
        sysm = app.state.system
        assert c.get("/readyz").json()["model"]["usage"] == {"calls": 0, "usd": 0.0, "hard_limit_reached": False}
        assert sysm.executor.run("agent-lead", {"product_id": H}, "heartbeat", task={"events": []})["status"] == "ok"
        u = c.get("/readyz").json()["model"]["usage"]
        assert u["calls"] == 1 and u["hard_limit_reached"] is True
        r = sysm.executor.run("agent-lead", {"product_id": H}, "heartbeat", task={"events": []})
        assert r["status"] == "model_error" and r["reason"] == "budget" and len(calls) == 1


def test_scripted_is_reported_as_a_test_double():
    with TestClient(create_app(Settings(admin_token=TOKEN, model_provider="scripted"), db=OpDb(":memory:"))) as c:
        m = c.get("/readyz").json()["checks"]["model"]
        assert m["provider"] == "scripted" and m["language_model"] is False and "TEST DOUBLE" in m["warning"]


def test_live_is_wired_into_the_service_calls_the_gateway_and_never_shows_the_key(monkeypatch):
    set_env(monkeypatch, **LIVE_ENV)
    calls = []
    app = create_app(Settings(admin_token=TOKEN, model_provider="live"), db=OpDb(":memory:"), model_transport=ok_transport(calls))
    with TestClient(app) as c:
        r = c.get("/readyz")
        m = r.json()["checks"]["model"]
        assert m["provider"] == "live" and m["language_model"] is True and m["gateway_host"] == "gateway.example.test" and m["model"] == "test/model"
        assert KEY not in r.text
        sysm = app.state.system
        assert type(sysm.provider).__name__ == "LiveModelProvider" and sysm.provider.agents is sysm.agents
        res = sysm.executor.run("agent-lead", {"product_id": H}, "heartbeat", task={"events": []})
        assert res["status"] == "ok" and len(calls) == 1
        assert calls[0].url.host == "gateway.example.test" and calls[0].headers["authorization"] == f"Bearer {KEY}"
        t = sysm.db.one("SELECT provider, model FROM op_traces WHERE event='model_call' ORDER BY rowid DESC LIMIT 1")
        assert t[0] in ("openai-compatible", "openrouter") and t[1] == "test/model"
        assert KEY not in json.dumps(c.get("/admin/reports", headers=auth()).json())
        assert KEY not in json.dumps(sysm.db.all("SELECT * FROM op_traces"), default=str)


def test_a_failing_gateway_is_a_traced_error_with_no_action_and_no_scripted_fallback(monkeypatch):
    set_env(monkeypatch, **LIVE_ENV)
    app = create_app(Settings(admin_token=TOKEN, model_provider="live"), db=OpDb(":memory:"),
                     model_transport=httpx.MockTransport(lambda req: httpx.Response(500, json={"error": "down"})))
    with TestClient(app) as c:
        sysm = app.state.system
        sysm.provider.sleep = lambda s: None
        before = sysm.db.one("SELECT COUNT(*) FROM op_messages")[0]
        res = sysm.executor.run("agent-conversation", {"prospect_id": "p1", "product_id": H}, "customer_reply", task={"task_id": "x", "kind": "customer_reply", "payload": {"prospect_id": "p1", "text": "hi"}})
        assert res["status"] == "model_error" and res["results"] == []
        assert sysm.db.one("SELECT COUNT(*) FROM op_traces WHERE event='model_error'")[0] == 1
        assert sysm.db.one("SELECT COUNT(*) FROM op_messages")[0] == before


def test_the_launcher_reads_the_model_keys_from_the_file_only_when_live_is_selected(tmp_path):
    f = tmp_path / ".env"
    body = f"SIMHOURS_MODEL_API_KEY={KEY}\nSIMHOURS_MODEL_OPENAI_BASE_URL=https://g.example.test/v1\nHARNESS_MODEL_CHEAP=m\nHARNESS_REGISTRATION_SECRET=x\n"
    f.write_text("OPERATOR_MODEL_PROVIDER=scripted\n" + body, encoding="utf-8")
    assert load_env_file(f) == {"OPERATOR_MODEL_PROVIDER": "scripted"}
    f.write_text("OPERATOR_MODEL_PROVIDER=live\n" + body, encoding="utf-8")
    v = load_env_file(f)
    assert v["SIMHOURS_MODEL_API_KEY"] == KEY and v["HARNESS_MODEL_CHEAP"] == "m" and "HARNESS_REGISTRATION_SECRET" not in v


def test_the_launcher_summary_names_the_model_choice_and_hides_the_key(monkeypatch):
    monkeypatch.delenv("OPERATOR_MODEL_PROVIDER", raising=False)
    assert any("NOT CHOSEN" in l for l in summary())
    set_env(monkeypatch, OPERATOR_MODEL_PROVIDER="live", SIMHOURS_MODEL_API_KEY=KEY)
    text = "\n".join(summary())
    assert "live" in text and "key set" in text and KEY not in text
    monkeypatch.setenv("OPERATOR_MODEL_PROVIDER", "scripted")
    assert any("TEST DOUBLE" in l for l in summary())


# ======================================================== owner change
@pytest.fixture
def svc():
    app = create_app(Settings(admin_token=TOKEN, model_provider="scripted", loop_interval_s=0), db=OpDb(":memory:"))
    with TestClient(app) as c:
        yield c, app.state.system, app


def change(c, **body):
    return c.post("/admin/owner-change", json={"reason": "owner decision", **body}, headers=auth())


def intro(sysm):
    return sysm.policy.evaluate(Action("send_message", "agent-outreach", {"prospect_id": "p1", "template_id": "tpl-intro-v1", "product_id": H, "body": "Hello", "claims": []}))


def test_owner_change_needs_the_admin_token(svc):
    c, _, _ = svc
    assert c.post("/admin/owner-change", json={"kind": "owner", "changes": {}, "reason": "abc"}).status_code == 401
    assert c.get(f"/admin/registry/owner/x").status_code == 401


def test_a_rule_change_over_http_is_used_by_the_very_next_decision(svc):
    c, sysm, _ = svc
    sysm.db.execute("INSERT INTO op_pipeline VALUES (?,?,?,?,?)", ("p1", "qualified", 85, sysm.policy.now().isoformat(), "t"))
    assert intro(sysm).permitted                                                    # tpl-intro-v1 is an approved template today
    v0 = c.get(f"/admin/registry/owner/{sysm.owner.owner_id}", headers=auth()).json()["version"]
    keep = [t for t in sysm.owner.approved_templates if t != "tpl-intro-v1"]
    r = change(c, kind="owner", changes={"approved_templates": keep})
    assert r.status_code == 200 and r.json()["version"] == v0 + 1 and r.json()["event"] == "policy_change"
    assert not intro(sysm).permitted                                                # same action, same service, no restart
    got = c.get(f"/admin/registry/owner/{sysm.owner.owner_id}", headers=auth()).json()
    assert got["version"] == v0 + 1 and "tpl-intro-v1" not in got["entry"]["approved_templates"]
    assert sysm.db.one("SELECT COUNT(*) FROM op_events WHERE kind='policy_change'")[0] == 1
    assert sysm.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='owner_change_applied'")[0] == 1


def test_a_limit_a_budget_and_a_goal_change_reach_every_holder_of_the_owner(svc):
    c, sysm, _ = svc
    r = change(c, kind="owner", changes={"contact_limits": {"max_total_messages_per_day": 7}, "budget": {"daily_model_usd": 3.5}, "goals": [{"goal": "Book qualified calls", "target": 9, "period_days": 28}]})
    assert r.status_code == 200
    for holder in (sysm, sysm.policy, sysm.builder, sysm.executor, sysm.memsync):
        assert holder.owner.contact_limits.max_total_messages_per_day == 7 and holder.owner.budget.daily_model_usd == 3.5 and holder.owner.goals[0].target == 9
    assert sysm.owner.contact_limits.min_hours_between_messages == 72                # unchanged fields keep their values (objects merge)
    goals = sysm.builder.src_goals({})
    assert goals[0]["target"] == 9                                                    # the Lead's context shows the new goal


def test_business_memory_shows_the_new_rule_with_its_source_and_version(svc):
    c, sysm, _ = svc
    r = change(c, kind="owner", changes={"contact_limits": {"max_total_messages_per_day": 11}}).json()
    rows = sysm.db.all("SELECT source, content, validity FROM op_memory WHERE scope='business' AND source LIKE ?", (f"registry:owner:{sysm.owner.owner_id}@v{r['version']}",))
    assert rows and any("11" in x[1] for x in rows) and all(x[2] == "valid" for x in rows)
    old = sysm.db.all("SELECT COUNT(*) FROM op_memory WHERE scope='business' AND validity='valid' AND content LIKE '%max_total_messages_per_day%' AND content NOT LIKE '%11%'")
    assert old[0][0] == 0                                                              # the old fact was superseded, never left valid beside the new one


def test_a_price_change_replaces_the_approved_price_and_publishes_a_price_event(svc):
    c, sysm, _ = svc
    prices = [dict(p) for p in sysm.products[H].model_dump()["approved_prices"]]
    prices[0]["amount_cents"] = 199000
    r = change(c, kind="product", entry_id=H, changes={"approved_prices": prices})
    assert r.status_code == 200 and r.json()["event"] == "price_change"
    assert sysm.products[H].approved_prices[0].amount_cents == 199000
    assert sysm.builder.products[H].approved_prices[0].amount_cents == 199000      # the context builder shares the product registry
    assert "199000" in json.dumps(sysm.builder.src_pricing({"product_id": H}), default=str)                  # the Lead's and Conversation's context shows the new price
    assert sysm.db.one("SELECT COUNT(*) FROM op_events WHERE kind='price_change'")[0] == 1


def test_an_invalid_change_changes_nothing(svc):
    c, sysm, _ = svc
    oid = sysm.owner.owner_id
    v0 = sysm.reg.version("owner", oid)
    before = sysm.owner.contact_limits.max_total_messages_per_day
    r = change(c, kind="owner", changes={"contact_limits": {"max_total_messages_per_day": "many"}})
    assert r.status_code == 422 and sysm.reg.version("owner", oid) == v0 and sysm.owner.contact_limits.max_total_messages_per_day == before
    assert sysm.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='registry_rejected'")[0] == 1                 # the rejection is audited; nothing was published
    assert sysm.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='owner_change_applied'")[0] == 0


def test_request_shape_errors_are_refused(svc):
    c, sysm, _ = svc
    assert change(c, kind="agent", changes={"x": 1}).status_code == 422                       # agent entries (tools, memory scopes) cannot be changed here
    assert change(c, kind="owner").status_code == 422                                          # neither entry nor changes
    assert change(c, kind="owner", entry={"a": 1}, changes={"b": 2}).status_code == 422        # both
    assert change(c, kind="owner", changes={"owner_id": "someone-else"}).status_code == 422    # the owner id cannot be changed
    assert change(c, kind="product", entry={"product_id": "p-other"}, entry_id=H).status_code == 422
    assert change(c, kind="product", entry_id="prod-unknown", changes={"x": 1}).status_code == 404
    assert c.post("/admin/owner-change", json={"kind": "owner", "changes": {}, "reason": "x"}, headers=auth()).status_code == 422   # reason too short
    assert c.get("/admin/registry/owner/nope", headers=auth()).status_code == 404
    assert c.get("/admin/registry/agent/agent-lead", headers=auth()).status_code == 422


def test_a_new_product_can_be_added_with_a_whole_entry_and_changes_need_an_existing_one(svc):
    c, sysm, _ = svc
    entry = sysm.products[H].model_dump(); entry["product_id"] = "prod-added-by-owner"
    assert change(c, kind="product", entry=entry).status_code == 200
    assert "prod-added-by-owner" in sysm.products and "prod-added-by-owner" in sysm.builder.products


def hold_cycle(worker):
    """Simulate a long running cycle: hold the cycle lock from another thread until released."""
    release, started = threading.Event(), threading.Event()
    th = threading.Thread(target=lambda: worker.request(lambda: (started.set(), release.wait(10)), 5))
    th.start(); started.wait(2)
    return release, th


def test_a_change_during_a_running_cycle_is_published_at_once_reported_pending_and_applied_at_the_next_cycle(svc):
    c, sysm, app = svc
    worker = app.state.worker
    oid = sysm.owner.owner_id
    v0 = sysm.reg.version("owner", oid)
    release, th = hold_cycle(worker)
    try:
        t0 = time.time()
        r = change(c, kind="owner", changes={"contact_limits": {"max_total_messages_per_day": 3}})
        assert r.status_code == 202 and r.json()["status"] == "pending" and r.json()["version"] == v0 + 1 and time.time() - t0 < 6
        assert sysm.reg.version("owner", oid) == v0 + 1                                          # durable at once
        assert sysm.owner.contact_limits.max_total_messages_per_day != 3                         # but the running objects are untouched inside a run
        g = c.get(f"/admin/registry/owner/{oid}", headers=auth()).json()
        assert g["version"] == v0 + 1 and g["in_force_version"] == v0
        assert c.get("/readyz").json()["loop"]["pending_owner_changes"] == 1
    finally:
        release.set(); th.join()
    worker.run_once()                                                                             # the next cycle applies it first
    assert sysm.owner.contact_limits.max_total_messages_per_day == 3 and sysm.policy.owner.contact_limits.max_total_messages_per_day == 3
    g = c.get(f"/admin/registry/owner/{oid}", headers=auth()).json()
    assert g["in_force_version"] == v0 + 1 and c.get("/readyz").json()["loop"]["pending_owner_changes"] == 0
    assert sysm.db.one("SELECT COUNT(*) FROM op_events WHERE kind='policy_change'")[0] == 1
    assert sysm.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='owner_change_applied'")[0] == 1


def test_a_pending_change_is_applied_between_runs_inside_a_cycle_not_only_at_the_start_of_the_next(svc):
    """The change arrives while a cycle is running; the cycle applies it before its next run (plan or task), so the next decision already uses it."""
    c, sysm, app = svc
    worker = app.state.worker
    seen = []
    real_run = sysm.executor.run
    sysm.executor.run = lambda agent_id, *a, **kw: (seen.append((agent_id, sysm.policy.owner.contact_limits.max_total_messages_per_day)), real_run(agent_id, *a, **kw))[1]   # what each run starts with
    sysm.db.execute("INSERT INTO op_pipeline VALUES (?,?,?,?,?)", ("p1", "new", 0, sysm.policy.now().isoformat(), "t"))
    sysm.bus.publish("new_prospect", {"prospect_id": "p1", "product_id": H}, "e-new-p1")
    release, th = hold_cycle(worker)
    try:
        assert change(c, kind="owner", changes={"contact_limits": {"max_total_messages_per_day": 2}}).status_code == 202
    finally:
        release.set(); th.join()
    sysm.sched.tick()                                                                             # a tick runs without the worker's cycle start; only the task boundary can apply it
    assert seen and all(limit == 2 for _, limit in seen), seen                                    # applied before the very first run of the tick, and every later one
    assert worker.pending_count() == 0


def test_a_change_that_cannot_refresh_the_running_service_is_audited_and_does_not_break_the_cycle(svc, monkeypatch):
    c, sysm, app = svc
    worker = app.state.worker
    release, th = hold_cycle(worker)
    monkeypatch.setattr("operator_agent.services.owner_change.refresh", lambda s: (_ for _ in ()).throw(RuntimeError("boom")))
    try:
        assert change(c, kind="owner", changes={"contact_limits": {"max_total_messages_per_day": 6}}).status_code == 202
    finally:
        release.set(); th.join()
    out = worker.run_once()
    assert "error" not in out and worker.status["last_error"] is None
    assert sysm.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='owner_change_refresh_failed'")[0] >= 1
    assert sysm.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='owner_change_applied'")[0] == 0


def test_two_changes_in_a_row_each_merge_onto_the_latest_version(svc):
    c, sysm, app = svc
    worker = app.state.worker
    release, th = hold_cycle(worker)
    try:
        assert change(c, kind="owner", changes={"contact_limits": {"max_total_messages_per_day": 9}}).status_code == 202
        assert change(c, kind="owner", changes={"contact_limits": {"min_hours_between_messages": 48}}).status_code == 202
    finally:
        release.set(); th.join()
    worker.run_once()
    cl = sysm.policy.owner.contact_limits
    assert cl.max_total_messages_per_day == 9 and cl.min_hours_between_messages == 48            # the second did not undo the first


def test_a_change_while_the_loop_is_running_does_not_disturb_it():
    app = create_app(Settings(admin_token=TOKEN, model_provider="scripted", loop_interval_s=0.02), db=OpDb(":memory:"))
    with TestClient(app) as c:
        sysm = app.state.system
        for n in (5, 6, 7, 8):
            assert change(c, kind="owner", changes={"contact_limits": {"max_total_messages_per_day": n}}).status_code == 200
            time.sleep(0.05)
        r = c.get("/readyz").json()["loop"]
        assert r["last_error"] is None and r["cycles"] >= 2 and sysm.policy.owner.contact_limits.max_total_messages_per_day == 8


def test_the_change_survives_a_restart():
    db = OpDb(":memory:")
    with TestClient(create_app(Settings(admin_token=TOKEN, model_provider="scripted"), db=db)) as c:
        assert change(c, kind="owner", changes={"contact_limits": {"max_total_messages_per_day": 4}}).status_code == 200
    app2 = create_app(Settings(admin_token=TOKEN, model_provider="scripted"), db=db)
    with TestClient(app2):
        assert app2.state.system.owner.contact_limits.max_total_messages_per_day == 4
