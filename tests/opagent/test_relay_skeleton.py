"""Relay skeleton: health and probe only. LOCAL tests with a fake relay client (no network, no Sim Hours). They prove what the skeleton does with the items it is given;
they do NOT prove that Sim Hours' contract check (`contract-check@1.0.0`) will accept the reply bodies, which are UNVERIFIED guesses."""
import json
import logging
import time

import pytest
from fastapi.testclient import TestClient

from operator_agent import relay as relay_mod
from operator_agent.api.app import Settings, StartupError, create_app
from operator_agent.db import OpDb
from operator_agent.relay import OperatorRelay

KEY = "swrelay.v1.TOP-SECRET-RELAY-KEY-123456"
TOKEN = "relay-test-admin-token"


class FakeRelayClient:
    def __init__(self, items=None, fail_reply=0, raw=None):
        self.calls, self.queue, self.fail_reply, self.raw = [], list(items or []), fail_reply, raw

    def call_tool(self, name, args=None, **kw):
        self.calls.append((name, dict(args or {})))
        if name == "endpoint_inbox_next":
            if self.raw is not None:
                return self.raw
            return {"items": [self.queue.pop(0)]} if self.queue else {"items": []}
        if name == "endpoint_reply" and self.fail_reply > 0:
            self.fail_reply -= 1
            raise RuntimeError("relay refused the reply " + KEY)           # a hostile error message: it must never reach status or logs
        return {"ok": True}

    def names(self):
        return [c[0] for c in self.calls]

    def replies(self):
        return [c[1] for c in self.calls if c[0] == "endpoint_reply"]


def make(client, health=None):
    n = {"calls": 0}

    def h():
        n["calls"] += 1
        return health() if health else {"status": "ok", "kill_switch_engaged": False}
    r = OperatorRelay("https://relay.example.test/api/mcp/relay", KEY, h, client_factory=lambda: client, sleep=lambda s: None)
    r.n = n
    return r


def item(mid="m1", kind="health", **kw):
    return {"message_id": mid, "kind": kind, **kw}


def test_a_health_item_is_answered_first_and_acknowledged_afterwards_with_no_secret():
    c = FakeRelayClient([item()]); r = make(c)
    assert r.poll_once() == 1
    assert c.names() == ["endpoint_inbox_next", "endpoint_reply", "endpoint_inbox_ack"]                 # reply first: the health window is about 5 s
    rep = c.replies()[0]
    assert rep == {"message_id": "m1", "output": {"contract": "operator", "contract_version": "1", "name": "operator-agent", "version": "1.0.0", "status": "ok"}}          # the contract's `describe` output (OBSERVED to pass Sim Hours' Check health on 2026-12-25; the contract JSON itself is not available)
    assert KEY not in json.dumps(c.calls) and KEY not in json.dumps(r.status())


def test_a_probe_item_is_answered():
    c = FakeRelayClient([item("p1", "probe")]); r = make(c)
    r.poll_once()
    assert c.replies()[0]["output"]["ok"] is True and c.replies()[0]["output"]["probe"] is True and r.stats["probe"] == 1


@pytest.mark.parametrize("kind", ["call", "webhook", "describe", "", "something_new"])
def test_any_other_item_gets_an_explicit_unsupported_error_and_runs_nothing(kind):
    c = FakeRelayClient([item("x1", kind, tool="send_message", arguments={"prospect_id": "p1"})]); r = make(c)
    r.poll_once()
    rep = c.replies()[0]
    assert "output" not in rep and rep["error"]["code"] == "unsupported" and "no tool or agent was run" in rep["error"]["message"] and isinstance(rep["error"], dict)    # an object with a code: a string is discarded by the relay
    assert r.n["calls"] == 0 and r.stats["unsupported"] == 1


def test_an_offered_again_item_gets_the_same_stored_reply_and_is_not_recomputed():
    c = FakeRelayClient([item(), item()]); r = make(c)
    r.poll_once(); r.poll_once()
    assert r.stats["health"] == 1 and len(c.replies()) == 2 and c.replies()[0] == c.replies()[1]


def test_a_failed_reply_is_kept_and_retried_at_the_next_poll_and_sent_once_confirmed():
    c = FakeRelayClient([item()], fail_reply=1); r = make(c)
    r.poll_once()
    assert r.stats["reply_failures"] == 1 and "m1" in r.pending and "endpoint_inbox_ack" not in c.names()   # not acknowledged while unanswered
    r.poll_once()
    assert "m1" not in r.pending and r.replied["m1"]["output"]["name"] == "operator-agent" and c.names().count("endpoint_inbox_ack") == 1 and r.stats["health"] == 1
    assert KEY not in json.dumps(r.status())                                                              # the hostile error text never reaches the status


def test_a_malformed_envelope_and_an_empty_inbox_do_not_reply_or_crash():
    c = FakeRelayClient(raw={"surprise": 1}); r = make(c)
    assert r.poll_once() == 0 and r.last_error.startswith("malformed_envelope") and c.replies() == []
    e = make(FakeRelayClient()); assert e.poll_once() == 0 and e.stats["empty"] == 1 and e.last_error is None


def test_a_call_item_for_describe_gets_the_same_describe_output():
    c = FakeRelayClient([item("d1", "call", tool="describe", args={})]); r = make(c)
    r.poll_once()
    assert c.replies()[0]["output"] == {"contract": "operator", "contract_version": "1", "name": "operator-agent", "version": "1.0.0", "status": "ok"}


def test_the_background_loop_survives_poll_errors_logs_no_key_and_stops(caplog):
    class Flaky(FakeRelayClient):
        n = 0
        def call_tool(self, name, args=None, **kw):
            if name == "endpoint_inbox_next":
                Flaky.n += 1
                if Flaky.n <= 2:
                    raise RuntimeError("connection reset " + KEY)
            return super().call_tool(name, args, **kw)
    c = Flaky([item()]); r = make(c); r.wait_s = 0
    with caplog.at_level(logging.INFO, logger="operator_agent.relay"):
        r.start()
        for _ in range(100):
            if c.replies(): break
            time.sleep(0.02)
        r.stop()
    assert c.replies() and r.stats["errors"] >= 2 and r.status()["poller_alive"] is False
    assert KEY not in caplog.text and KEY not in json.dumps(r.status())


def test_url_and_key_are_both_required():
    with pytest.raises(ValueError):
        OperatorRelay("", KEY, lambda: {}); 
    with pytest.raises(ValueError):
        OperatorRelay("https://x.test", "", lambda: {})


# ============================================================ in the service
@pytest.fixture
def served(monkeypatch):
    c = FakeRelayClient()
    monkeypatch.setattr(relay_mod, "_default_client", lambda url, key, wait: c)
    monkeypatch.setattr(relay_mod, "_parse", relay_mod._parse)
    return c


def wait(c, n=1):
    for _ in range(200):
        if len(c.replies()) >= n: return
        time.sleep(0.02)


def test_the_service_answers_health_with_the_kill_switch_state_and_probe_and_reports_the_relay(served):
    served.queue = [item("h1", "health")]
    app = create_app(Settings(admin_token=TOKEN, model_provider="scripted", relay_url="https://relay.example.test/api/mcp/relay", relay_key=KEY), db=OpDb(":memory:"))
    with TestClient(app) as http:
        wait(served)
        assert served.replies()[0]["output"] == {"contract": "operator", "contract_version": "1", "name": "operator-agent", "version": "1.0.0", "status": "ok"}
        http.post("/admin/kill-switch", json={"engaged": True, "reason": "test"}, headers={"Authorization": f"Bearer {TOKEN}"})
        served.queue.append(item("h2", "health")); wait(served, 2)
        assert served.replies()[1]["output"]["name"] == "operator-agent"                                      # health is read-only and still answered under the kill switch
        r = http.get("/readyz").json()["relay"]
        assert r["enabled"] is True and r["supported_kinds"] == ["health", "probe", "webhook"] and r["contract"] == "unverified" and KEY not in json.dumps(r)


def test_a_call_item_through_the_service_never_reaches_the_executor_or_changes_state(served, monkeypatch):
    served.queue = [item("c1", "call", tool="send_message", arguments={"prospect_id": "p1", "body": "hi"})]
    app = create_app(Settings(admin_token=TOKEN, model_provider="scripted", relay_url="https://relay.example.test/api/mcp/relay", relay_key=KEY), db=OpDb(":memory:"))
    with TestClient(app):
        s = app.state.system
        monkeypatch.setattr(s.executor, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("executor must not run")))
        before = s.db.one("SELECT COUNT(*) FROM op_audit")[0], s.db.one("SELECT COUNT(*) FROM op_messages")[0]
        wait(served)
        assert served.replies()[0]["error"]["code"] == "unsupported"
        assert (s.db.one("SELECT COUNT(*) FROM op_audit")[0], s.db.one("SELECT COUNT(*) FROM op_messages")[0]) == before


def test_without_relay_settings_there_is_no_relay_and_half_a_setting_refuses_to_start(monkeypatch):
    with TestClient(create_app(Settings(admin_token=TOKEN, model_provider="scripted"), db=OpDb(":memory:"))) as http:
        assert http.get("/readyz").json()["relay"] == {"enabled": False}
    for kw in ({"relay_url": "https://relay.example.test/x"}, {"relay_key": KEY}):
        with pytest.raises(StartupError, match="together"):
            with TestClient(create_app(Settings(admin_token=TOKEN, model_provider="scripted", **kw), db=OpDb(":memory:"))):
                pass


def test_settings_read_only_the_operator_relay_variables_never_the_week_2_ones(monkeypatch):
    monkeypatch.setenv("SIMHOURS_RELAY_URL", "https://week2.example.test"); monkeypatch.setenv("SIMHOURS_RELAY_KEY", "week2-key")
    monkeypatch.delenv("OPERATOR_RELAY_URL", raising=False); monkeypatch.delenv("OPERATOR_RELAY_KEY", raising=False)
    monkeypatch.setenv("OPERATOR_MODEL_PROVIDER", "scripted")
    s = Settings.from_env()
    assert s.relay_url == "" and s.relay_key == "" and "week2-key" not in repr(s)
    monkeypatch.setenv("OPERATOR_RELAY_URL", "https://op.example.test"); monkeypatch.setenv("OPERATOR_RELAY_KEY", KEY)
    s = Settings.from_env()
    assert s.relay_url == "https://op.example.test" and s.relay_key == KEY and KEY not in repr(s)
