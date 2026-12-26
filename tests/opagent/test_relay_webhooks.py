"""World webhooks over the relay (Sim Hours factory contract v1, sections 4a and 9): `{}` once stored, one action per webhook_id. LOCAL tests with a fake relay client."""
import threading
import time

from operator_agent.db import OpDb
from operator_agent.relay import OperatorRelay
from operator_agent.services.webhook_inbox import accept_webhook


class Client:
    def __init__(self, items=()):
        self.calls, self.queue, self.lock = [], list(items), threading.Lock()

    def call_tool(self, name, args=None, **kw):
        with self.lock:
            self.calls.append((name, dict(args or {})))
            if name == "endpoint_inbox_next":
                if self.queue:
                    return {"items": [self.queue.pop(0)]}
                return {"items": []}
            return {"ok": True}

    def close(self):
        pass

    def replies(self):
        with self.lock:
            return [a for n, a in self.calls if n == "endpoint_reply"]


def hook(mid="m1", wid="msg_run_evt_1", stage="accepted", **kw):
    return {"message_id": mid, "kind": "webhook", "webhook_id": wid, "run_id": "r1", "target": "webhook_url", "delivery": 1,
            "body": {"type": "delivery.updated", "timestamp": "2026-12-23T09:00:00Z", "data": {"lead_id": "p1", "order_id": "o1", "stage": stage}}, **kw}


def make(client, db, store=None, handlers=None):
    return OperatorRelay("https://relay.example.test/x", "k", lambda: {}, client_factory=lambda: client, sleep=lambda s: None, handlers=handlers,
                         webhook_store=store or (lambda wid, rec: accept_webhook(db, wid, rec)))


def rows(db):
    return db.all("SELECT idem_key, state, request FROM op_operations WHERE kind='webhook' ORDER BY rowid")


def test_a_webhook_is_answered_with_an_empty_object_after_it_is_stored_with_its_payload(db_factory):
    db = db_factory(); c = Client([hook()]); r = make(c, db)
    r.poll_once()
    assert c.replies() == [{"message_id": "m1", "output": {}}] and [n for n, _ in c.calls][-1] == "endpoint_inbox_ack"
    [(key, state, request)] = rows(db)
    assert key == "webhook:msg_run_evt_1" and state == "complete" and '"stage": "accepted"' in request and '"target": "webhook_url"' in request


def test_a_repeated_webhook_id_is_acknowledged_without_being_taken_again(db_factory):
    db = db_factory(); c = Client([hook("m1"), hook("m2"), hook("m1")]); r = make(c, db)
    for _ in range(3):
        r.poll_once()
    assert [x.get("output") for x in c.replies()] == [{}, {}, {}] and len(rows(db)) == 1
    assert r.stats["webhooks"] == 1 and r.stats["webhook_duplicates"] == 1


def test_concurrent_copies_of_one_webhook_are_stored_once(db_factory):
    db = db_factory()
    relays = [make(Client(), db) for _ in range(8)]
    gate, out = threading.Barrier(8), []

    def run(i):
        gate.wait()
        out.append(relays[i].build_reply(hook(f"m{i}")))
    threads = [threading.Thread(target=run, args=(i,)) for i in range(8)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert [x["output"] for x in out] == [{}] * 8 and len(rows(db)) == 1
    assert sum(r.stats["webhooks"] for r in relays) == 1 and sum(r.stats["webhook_duplicates"] for r in relays) == 7


def test_stages_that_arrive_out_of_order_and_repeated_are_each_taken_once(db_factory):
    db = db_factory()
    seq = [("e3", "live"), ("e3", "live"), ("e1", "accepted"), ("e2", "building"), ("e3", "live"), ("e1", "accepted")]
    c = Client([hook(f"m{i}", w, s) for i, (w, s) in enumerate(seq)]); r = make(c, db)
    before = db.one("SELECT COUNT(*) FROM op_operations WHERE kind<>'webhook'")[0]
    for _ in seq:
        r.poll_once()
    assert [x.get("output") for x in c.replies()] == [{}] * 6
    assert [k for k, _, _ in rows(db)] == ["webhook:e3", "webhook:e1", "webhook:e2"]
    assert db.one("SELECT COUNT(*) FROM op_operations WHERE kind<>'webhook'")[0] == before


def test_a_webhook_taken_before_a_restart_is_not_taken_again(db_factory):
    first = db_factory(); make(Client([hook()]), first).poll_once()
    db = db_factory(); c = Client([hook()]); r = make(c, db)
    r.poll_once()
    assert c.replies()[0]["output"] == {} and len(rows(db)) == 1 and r.stats["webhooks"] == 0 and r.stats["webhook_duplicates"] == 1


def test_a_webhook_that_could_not_be_stored_is_not_acknowledged_and_its_retry_is_processed_afresh(db_factory):
    db = db_factory(); broken = [True]

    def store(wid, rec):
        if broken.pop() if broken else False:
            raise RuntimeError("disk full")
        return accept_webhook(db, wid, rec)
    c = Client([hook(), hook()]); r = make(c, db, store)
    r.poll_once()
    assert "output" not in c.replies()[0] and c.replies()[0]["error"]["code"] == "internal_error" and rows(db) == []
    assert "m1" not in r.replied and "m1" not in r.pending and "endpoint_inbox_ack" not in [n for n, _ in c.calls]
    r.poll_once()                                                                   # the same message_id again
    assert c.replies()[1] == {"message_id": "m1", "output": {}} and len(rows(db)) == 1


def test_a_webhook_without_an_id_or_a_body_is_not_acknowledged(db_factory):
    db = db_factory(); c = Client([hook("m1", wid=""), {**hook("m2"), "body": None}]); r = make(c, db)
    r.poll_once(); r.poll_once()
    assert [x["error"]["code"] for x in c.replies()] == ["invalid_input", "invalid_input"] and rows(db) == []


def test_a_slow_delivery_does_not_hold_up_a_webhook_and_an_item_offered_again_is_not_run_twice():
    db = OpDb(":memory:"); release, ran = threading.Event(), []

    def deliver(args):
        ran.append(args["event_id"]); release.wait(10)
        return {"event_id": args["event_id"]}
    call = {"message_id": "d1", "kind": "call", "tool": "deliver", "args": {"event_id": "p1"}}
    c = Client([call, hook("w1"), dict(call), {**call, "message_id": "d2", "args": {"event_id": "p2"}}]); r = make(c, db, handlers={"deliver": deliver}); r.wait_s = 0
    r.start()
    try:
        for _ in range(200):
            if c.replies() and not c.queue:
                break
            time.sleep(0.02)
        assert c.replies() == [{"message_id": "w1", "output": {}}] and ran == ["p1"]     # the webhook was answered while the delivery was still running
        release.set()
        for _ in range(200):
            if len(c.replies()) >= 3:
                break
            time.sleep(0.02)
    finally:
        release.set(); r.stop()
    assert ran == ["p1", "p2"]                                                           # in arrival order, each once
    assert [x["message_id"] for x in c.replies()] == ["w1", "d1", "d2"]
