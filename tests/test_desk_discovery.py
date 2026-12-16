import json
from harness.core.db import Db
from harness.product import desk_discovery as dd


def mkdb(tmp_path, *orders):
    db = Db(str(tmp_path / "d.sqlite3"))
    for o in orders:
        db.conn.execute("INSERT INTO orders (order_id,kind,state,payload,created_at,updated_at) VALUES (?,?,?,?,?,?)", (o, "new", "discovering", "{}", "t", "t"))
    db.conn.commit()
    return db


class W:
    def __init__(self, answers=None, fail=False):
        self.asked, self.answers, self.fail = [], answers or {}, fail
    def brief(self, oid):
        return {"client": "Halden Trail", "summary": "", "people": [{"id": "maya", "role": "owner"}, {"id": "sam", "role": "finance approver"}]}
    def ask(self, oid, pid, q):
        if self.fail: raise RuntimeError("down")
        self.asked.append((pid, q))
        for k, v in self.answers.items():
            if k in q: return v
        return "We follow the written policy for that and handle it case by case here."
    def call_tool(self, name, a=None):
        if name == "policy_list": return {"pages": [{"id": "returns", "title": "Returns"}]}
        if name == "policy_read": return {"title": "Returns", "body": "Refund approvals are posted in #returns-approvals by the desk."}
        raise KeyError(name)


def test_asks_every_rule_area_logs_it_and_finds_the_channel(tmp_path):
    db = mkdb(tmp_path, "o1"); w = W({"team chat channel": "Please post them in the #finance-signoff channel; Sam answers."})
    hints = dd.run(db, w, "o1", "new_product", "refund desk", conv_dir=str(tmp_path / "conv"), sleep=lambda s: None)
    assert hints[0] == "#finance-signoff" and "#returns-approvals" in hints
    topics = {r[0] for r in db.conn.execute("select topic from discovery_log where order_id='o1'")}
    assert {"approval_channel", "approval_limit", "return_window", "late_returns", "defects", "final_sale", "shipping_fees", "refund_cap",
            "incomplete_returns", "gifts", "identification", "escalation", "kits", "policy_page"} <= topics
    assert len(w.asked) >= 20 and json.loads((tmp_path / "conv" / "o1.json").read_text())["qa"]
    assert dd.hints_from_db(db, ["o1"]) == hints

def test_rerun_does_not_ask_again(tmp_path):
    db = mkdb(tmp_path, "o1"); w = W()
    dd.run(db, w, "o1", "new_product", "x", sleep=lambda s: None); n = len(w.asked)
    dd.run(db, w, "o1", "new_product", "x", sleep=lambda s: None); assert len(w.asked) == n

def test_change_order_round_is_short_and_world_failures_never_raise(tmp_path):
    db = mkdb(tmp_path, "c1", "o9"); w = W()
    dd.run(db, w, "c1", "change", "approval limit drops to $150", sleep=lambda s: None)
    assert 4 <= len(w.asked) <= 12
    assert dd.run(db, W(fail=True), "o9", "new_product", "x", sleep=lambda s: None) == ["#returns-approvals"]  # people down: policy page still helps
