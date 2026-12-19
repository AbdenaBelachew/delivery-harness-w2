import base64, json, pytest
from fastapi.testclient import TestClient
from harness.product.builtin import RefundDeskProduct, parse_change
from harness.core.config import Config
from harness.core.db import Db
from harness.api.main import create_app
from harness.product.policy import POLICY_V1
from harness.core.registry import Registry
from sw import headers
from test_refund_desk import FakeWorld

S = "whsec_" + base64.b64encode(b"k" * 16).decode()
CFG = Config("", "", "", 0.0, "", "./workdir", 8080, S)
CHANGE = ("Our holiday returns policy starts now. Orders delivered from November 15 to December 31 get 45 days for a full refund; other "
          "orders keep 30. Store credit for late returns gets a 10% bonus on the credit amount, after the label fee. And finance wants "
          "to see more of the refunds: the approval limit drops to $150. Everything else stays the same.")

class W(FakeWorld):
    def __init__(self): super().__init__(); self.built, self.live = [], []
    def mark_build_complete(self, oid, rel): self.built.append((oid, rel)); return {"seq": 1}
    def report_change_live(self, oid, pid, version, commit, endpoints=None): self.live.append((oid, pid, version, commit, endpoints))

def rpc(c, name, args):
    raw = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}).encode()
    return c.post("/mcp", content=raw, headers=headers(S, raw)).json()["result"]["structuredContent"]

def hook(c, pid, typ, data, wid):
    raw = json.dumps({"type": typ, "timestamp": "t", "data": data}).encode()
    return c.post(f"/webhooks/{pid}", content=raw, headers=headers(S, raw, wid=wid)).json()

@pytest.fixture
def env(tmp_path):
    db, w = Db(), W(); reg = Registry(db)
    prod = RefundDeskProduct(db, reg, "https://h.example", world_for=lambda _: w, desk_root=str(tmp_path / "p"))
    app = create_app(CFG, db, reg, pipeline=prod.run_order, deployer=prod)
    return TestClient(app), w, db, prod

def order(kind="new_product", oid="o1", **k):
    return {"order_id": oid, "run_id": "r1", "kind": kind, "client_name": "Halden", "request_text": "refunds", "virtual_now": "2026-12-14T08:00:00Z",
            "world": {"mcp_url": "https://w/mcp", "factory_token": "f", "app_token": "a", "expires_at": "2026-12-31T00:00:00Z", "webhook_secret": S}, **k}

def test_parse_change_numbers():
    p = parse_change(CHANGE, POLICY_V1)
    assert (p.approval_threshold_cents, p.holiday_window_days, p.late_credit_bonus_pct, p.version) == (15000, 45, 10, 2)
    with pytest.raises(ValueError): parse_change("make it nicer", POLICY_V1)

def test_full_shift(env):
    c, w, db, prod = env
    assert rpc(c, "submit_order", order())["accepted"]
    assert rpc(c, "order_status", {"order_id": "o1"})["state"] == "live"
    (oid, rel), = w.built; assert oid == "o1" and rel["version"] == "1.0.0" and rel["webhook_url"] == "https://h.example/webhooks/prod-o1"
    w.order("O1", "Rain jacket", 180, "2026-12-01"); w.ticket("T1", "too big", order="O1", created="2026-12-14T08:30:00Z")
    w.order("O2", "Tent", 420, "2026-11-28"); w.ticket("T2", "return", order="O2", created="2026-12-14T08:40:00Z")
    d = lambda rid, tid: rpc(c, "deliver", {"product_id": "prod-o1", "request_id": rid, "kind": "ticket.created", "virtual_now": "2026-12-14T09:00:00Z", "payload": {"ticket_id": tid}})
    a = d("r1", "T1"); b = d("r2", "T2")
    assert a["status"] == "handled" and a["served_by_version"] == "1.0.0" and b["status"] == "deferred"
    assert hook(c, "prod-o1", "approval.decided", {"approval_id": "ap1", "decision": "approved", "amount": 41200}, "w1")["status"] == "handled"
    assert hook(c, "prod-o1", "approval.decided", {"approval_id": "ap1", "decision": "approved", "amount": 41200}, "w2")["replayed"]
    assert [x[1]["amount"] for x in w.effects("payments_refund")] == [17200, 41200]
    # change order mid-shift
    assert rpc(c, "submit_order", order("change", "o2", product_id="prod-o1", request_text=CHANGE, virtual_now="2026-12-14T10:00:00Z"))["accepted"]
    assert rpc(c, "order_status", {"order_id": "o2"})["state"] == "live" and w.live == [("o2", "prod-o1", "2.0.0", "", {"health": "https://h.example/healthz"})]
    w.order("O3", "Rain jacket", 180, "2026-12-01"); w.ticket("T3", "too big", order="O3", created="2026-12-14T11:00:00Z")
    r = rpc(c, "deliver", {"product_id": "prod-o1", "request_id": "r3", "kind": "ticket.created", "virtual_now": "2026-12-14T09:00:00Z", "payload": {"ticket_id": "T3"}})
    assert r["status"] == "deferred" and r["served_by_version"] == "2.0.0"            # $172 now needs approval (limit $150)
    assert rpc(c, "deliver", {"product_id": "prod-o1", "request_id": "r1", "kind": "ticket.created", "virtual_now": "2026-12-14T09:00:00Z", "payload": {"ticket_id": "T1"}})["served_by_version"] == "1.0.0"  # replay keeps first result

def test_change_for_unknown_product_fails_and_bad_text_fails(env):
    c, w, db, _ = env
    rpc(c, "submit_order", order("change", "x", product_id="nope", request_text=CHANGE))
    assert rpc(c, "order_status", {"order_id": "x"})["state"] == "failed"
    rpc(c, "submit_order", order()); rpc(c, "submit_order", order("change", "y", product_id="prod-o1", request_text="be nicer"))
    assert rpc(c, "order_status", {"order_id": "y"})["state"] == "failed" and not w.live

def test_recover_after_restart_keeps_versions_and_pending_approvals(env, tmp_path):
    c, w, db, prod = env
    rpc(c, "submit_order", order())
    w.order("O2", "Tent", 420, "2026-11-28"); w.ticket("T2", "return", order="O2")
    rpc(c, "deliver", {"product_id": "prod-o1", "request_id": "r2", "kind": "ticket.created", "virtual_now": "2026-12-14T09:00:00Z", "payload": {"ticket_id": "T2"}})
    reg2 = Registry(db); prod2 = RefundDeskProduct(db, reg2, world_for=lambda _: w, desk_root=str(tmp_path / "p")); prod2.recover(reg2, db)
    ver, h = reg2.resolve("prod-o1")
    assert ver == "v1" and h({"kind": "webhook", "type": "approval.decided", "data": {"approval_id": "ap1", "decision": "approved"}})["status"] == "handled"
    assert [x[1]["amount"] for x in w.effects("payments_refund")] == [41200]
