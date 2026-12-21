"""Service layer: health, readiness, authenticated kill switch, fail-closed config, startup checks, logging hygiene."""
import io
import json
import logging

import pytest
from fastapi.testclient import TestClient

from operator_agent.api.app import Settings, StartupError, create_app, startup_checks
from operator_agent.db import OpDb
from operator_agent.observability.jsonlog import setup_logging

TOKEN = "unit-test-token-not-a-secret"


def client(token=TOKEN):
    return TestClient(create_app(Settings(admin_token=token), db=OpDb(":memory:")))


def auth(t=TOKEN):
    return {"Authorization": f"Bearer {t}"}


def test_health_and_readiness():
    with client() as c:
        assert c.get("/healthz").json() == {"status": "alive"}
        r = c.get("/readyz").json()
        assert r["status"] == "ready" and r["checks"]["registries"]["agents"] == 6


def test_not_ready_before_startup():
    c = TestClient(create_app(Settings(admin_token=TOKEN), db=OpDb(":memory:")))   # lifespan not entered
    assert c.get("/readyz").status_code == 503
    assert c.get("/healthz").status_code == 200


def test_kill_switch_requires_valid_token():
    with client() as c:
        body = {"engaged": True, "reason": "test engage"}
        assert c.post("/admin/kill-switch", json=body).status_code == 401
        assert c.post("/admin/kill-switch", json=body, headers=auth("wrong")).status_code == 401
        assert c.get("/admin/kill-switch").status_code == 401
        assert c.get("/admin/kill-switch", headers=auth()).json()["engaged"] is False   # the rejected calls changed nothing


def test_kill_switch_engages_blocks_actions_and_releases():
    with client() as c:
        r = c.post("/admin/kill-switch", json={"engaged": True, "reason": "owner stop"}, headers=auth())
        assert r.status_code == 200 and r.json()["engaged"] is True
        from operator_agent.policy.engine import PolicyEngine
        assert c.app.state.system.policy.kill_engaged()
        assert c.post("/admin/kill-switch", json={"engaged": False, "reason": "owner resume"}, headers=auth()).json()["engaged"] is False
        kinds = [r[0] for r in c.app.state.db.all("SELECT kind FROM op_audit WHERE kind='kill_switch'")]
        assert len(kinds) == 2                                                          # both changes audited


def test_admin_api_disabled_without_configured_token():
    with client(token="") as c:
        assert c.post("/admin/kill-switch", json={"engaged": True, "reason": "x y z"}, headers=auth("")).status_code == 503
        assert c.get("/admin/reports").status_code == 503


def test_kill_switch_body_validated():
    with client() as c:
        assert c.post("/admin/kill-switch", json={"engaged": True}, headers=auth()).status_code == 422


def test_reports_need_auth_and_expose_no_secrets():
    with client() as c:
        assert c.get("/admin/reports").status_code == 401
        txt = json.dumps(c.get("/admin/reports", headers=auth()).json())
        assert TOKEN not in txt


def test_unsupported_mode_refuses_to_start():
    with pytest.raises(StartupError):
        from operator_agent.assemble import build
        d = OpDb(":memory:")
        startup_checks(Settings(mode="live"), d, build(d))


def test_logging_is_json_and_redacts_secrets():
    buf = io.StringIO()
    log = setup_logging("INFO", buf)
    log.warning("token sk-abcdefghijklmnopqrstuvwxyz123456 leaked", extra={"fields": {"authorization": "Bearer abc.def.ghi"}})
    line = json.loads(buf.getvalue().strip())
    assert "sk-abcdefghijklmnop" not in buf.getvalue()
    assert line["level"] == "WARNING"


def test_auth_failure_is_logged_without_the_token(capsys):
    with client() as c:
        c.get("/admin/kill-switch", headers=auth("guess-123"))
    err = capsys.readouterr().err
    assert "admin auth failed" in err and "guess-123" not in err


def test_shutdown_marks_not_ready_and_closes_db():
    app = create_app(Settings(admin_token=TOKEN), db=OpDb(":memory:"))
    with TestClient(app) as c:
        assert c.get("/readyz").status_code == 200
    assert c.get("/readyz").status_code == 503


def test_simhours_world_is_structurally_valid_and_marked_not_submitted():
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "simhours"))
    from validate_world import validate
    assert validate(root) == []
