import json
import time

import pytest
from fastapi.testclient import TestClient

from harness.api.main import create_app
from harness.core import auth
from harness.core.config import Config
from harness.core.db import Db

WSEC = "whsec_" + __import__("base64").b64encode(b"world-webhook-secret-bytes!!").decode()
CFG = Config("", "", "", 0.0, "", "./workdir", 8080, "reg-secret")


def test_signature_matches_the_published_standard_webhooks_vector():
    # vector from the Standard Webhooks reference implementation
    sec = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
    assert auth.sign(sec, "msg_p5jXN8AQM9LWM0D4loKWxJek", 1614265330, b'{"test": 2432232314}') == "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="


@pytest.fixture
def env():
    db = Db(); app = create_app(CFG, db, pipeline=None); reg = app.state.registry
    calls, mode = [], {"r": {"status": "handled"}}
    reg.register("prod-o1", "v1", lambda p: (calls.append(p), mode["r"])[1], lambda: True); reg.activate("prod-o1", "v1")
    with db.lock:
        db.conn.execute("INSERT INTO orders VALUES (?,?,?,?,?,?)", ("o1", "new", "live",
                        json.dumps({"order_id": "o1", "world": {"webhook_secret": WSEC}}), "t", "t"))
    return TestClient(app), calls, mode, db


def send(c, body, *, wid="msg_1", ts=None, secret=WSEC, sig=None, product="prod-o1"):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode(); ts = int(time.time()) if ts is None else ts
    return c.post(f"/webhooks/{product}", content=raw, headers={"webhook-id": wid, "webhook-timestamp": str(ts),
                                                                "webhook-signature": sig or auth.sign(secret, wid, ts, raw)})


EV = {"type": "approval.decided", "data": {"approval_id": "ap1", "decision": "approved"}}


def test_valid_event_is_delivered_once(env):
    c, calls, _, _ = env
    r = send(c, EV); assert r.status_code == 200 and r.json()["received"] and len(calls) == 1
    assert calls[0]["kind"] == "webhook" and calls[0]["data"]["approval_id"] == "ap1"


@pytest.mark.parametrize("mut", ["bad_sig", "tampered", "stale", "future", "wrong_secret", "unknown_product", "unicode_sig", "no_headers"])
def test_unauthenticated_events_rejected_and_never_reach_the_product(env, mut):
    c, calls, _, _ = env
    raw = json.dumps(EV).encode()
    if mut == "bad_sig": r = send(c, EV, sig="v1,AAAA")
    elif mut == "tampered": r = c.post("/webhooks/prod-o1", content=raw.replace(b"approved", b"rejected"), headers={"webhook-id": "m", "webhook-timestamp": str(int(time.time())), "webhook-signature": auth.sign(WSEC, "m", int(time.time()), raw)})
    elif mut == "stale": r = send(c, EV, ts=int(time.time()) - 301)
    elif mut == "future": r = send(c, EV, ts=int(time.time()) + 301)
    elif mut == "wrong_secret": r = send(c, EV, secret="whsec_" + __import__("base64").b64encode(b"other-secret-other").decode())
    elif mut == "unknown_product": r = send(c, EV, product="prod-none")
    elif mut == "unicode_sig": r = send(c, EV, sig=b"v1,\xe9\xff")   # latin-1 bytes on the wire; used to raise TypeError -> HTTP 500
    else: r = c.post("/webhooks/prod-o1", content=raw)
    assert r.status_code == 401 and calls == []


def test_verify_rejects_non_ascii_signature_cleanly():
    with pytest.raises(auth.AuthError): auth.verify("s", "i", str(int(time.time())), "v1,é€", b"x")


def test_timestamp_edge_is_inclusive_of_five_minutes(env):
    c, calls, _, _ = env
    assert send(c, EV, wid="a", ts=int(time.time()) - 290).status_code == 200


def test_replay_of_same_webhook_id_and_same_logical_event_do_nothing_twice(env):
    c, calls, _, _ = env
    assert send(c, EV, wid="m1").status_code == 200
    r2 = send(c, EV, wid="m1"); r3 = send(c, EV, wid="m2")             # exact replay; same event under a new webhook-id
    assert r2.json()["replayed"] and r3.json()["replayed"] and len(calls) == 1


@pytest.mark.parametrize("body", [b"not json", b"[]", b'"x"', b"null", b"{}", b'{"type": 5}', b'{"type": "x", "data": "str"}', b'{"data": {}}'])
def test_malformed_events_rejected_with_400(env, body):
    c, calls, _, _ = env
    assert send(c, body).status_code == 400 and calls == []


def test_event_the_product_could_not_apply_is_retried_not_cached(env):
    c, calls, mode, _ = env
    mode["r"] = {"status": "deferred", "body": {"reason": "service unavailable: world down"}}
    assert send(c, EV, wid="m1").status_code == 503                      # sender is told to retry
    mode["r"] = {"status": "handled"}
    r = send(c, EV, wid="m1")                                            # the retry is applied, not answered from cache
    assert r.status_code == 200 and not r.json()["replayed"] and len(calls) == 2
    assert send(c, EV, wid="m1").json()["replayed"] and len(calls) == 2  # and only once it has really been applied is it final


def test_auth_failures_are_audited_without_secret(env):
    c, _, _, db = env
    send(c, EV, sig="v1,AAAA")
    rows = db.conn.execute("SELECT kind,detail FROM audit_events WHERE kind='webhook_auth_failed'").fetchall()
    assert rows and WSEC not in json.dumps(rows)
