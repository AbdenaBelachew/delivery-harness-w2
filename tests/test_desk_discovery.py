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
        return f"We follow the written policy for that and handle it case by case: {q[:60]}"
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


class Four:
    """Four personas shaped like the real Halden world: Rosa deflects policy detail, the specialists know their own area."""
    PEOPLE = [
        {"id": "rosa", "role": "head of customer operations", "hints": ["How do you measure success?", "Which tickets should come to your team?"]},
        {"id": "tomas", "role": "finance lead", "hints": ["Which refunds need your approval?"]},
        {"id": "ivy", "role": "support team lead", "hints": ["How do we handle late returns?", "How should replies read?"]},
        {"id": "sam", "role": "it engineer", "hints": ["What errors should we expect?"]},
    ]
    def __init__(self): self.asked = []
    def brief(self, oid): return {"client": "Halden", "summary": "", "people": self.PEOPLE}
    def ask(self, oid, pid, q):
        self.asked.append((pid, q))
        if pid == "rosa" and "success" not in q.lower() and "come to your team" not in q.lower() and "channel" not in q.lower():
            return "I can’t confirm that. I want routine tickets closed without my team. Ask me about success or what comes to a person."
        return f"{pid} here: the rule for this question is thirty days from delivery. {q[:40]}"
    def call_tool(self, name, a=None): raise KeyError(name)


def test_a_deflecting_answer_moves_on_to_the_next_best_person(tmp_path):
    class Two(Four):
        PEOPLE = [{"id": "rosa", "role": "head of customer operations", "hints": []}, {"id": "ivy", "role": "support team lead", "hints": []}]
    db = mkdb(tmp_path, "o1"); w = Two()
    dd.run(db, w, "o1", "new_product", "refund desk", sleep=lambda s: None)
    rows = db.conn.execute("select topic,person_id,answer from discovery_log where order_id='o1' and topic!='policy_page'").fetchall()
    by_topic = {}
    for t, p, a in rows: by_topic.setdefault(t, []).append((p, dd.useful(a)))
    for topic, got in by_topic.items(): assert any(u for _, u in got), topic        # every topic ends with a useful answer

def test_each_persona_is_first_asked_what_the_world_says_they_cover(tmp_path):
    db = mkdb(tmp_path, "o1"); w = Four()
    dd.run(db, w, "o1", "new_product", "x", sleep=lambda s: None)
    intro = [(p, q) for p, q in w.asked[:6]]
    assert ("tomas", "Which refunds need your approval?") in intro and ("ivy", "How do we handle late returns?") in intro
    first_by_topic = {}
    for t, p in db.conn.execute("select topic,person_id from discovery_log where order_id='o1' order by id"): first_by_topic.setdefault(t, p)
    assert first_by_topic["approval_limit"] == "tomas"        # finance lead, not the operations head
    assert first_by_topic["late_returns"] == "ivy"            # support lead says late returns are theirs

def test_a_repeated_answer_stops_the_persona(tmp_path):
    class Same(W):
        def ask(self, oid, pid, q):
            self.asked.append((pid, q))
            return "This is a quick check of your harness. Ask me anything."
    db = mkdb(tmp_path, "o1"); w = Same()
    dd.run(db, w, "o1", "new_product", "refunds", sleep=lambda s: None)
    assert len(w.asked) <= 4
    assert len({q for _, q in w.asked}) == len(w.asked)


def test_persona_question_cap(tmp_path):
    db = mkdb(tmp_path, "o1"); w = W()
    dd.run(db, w, "o1", "new_product", "refunds", max_questions=3, sleep=lambda s: None)
    assert len(w.asked) == 3


def test_retry_exhaustion_is_recorded_and_stops(tmp_path):
    class Down(W):
        def ask(self, oid, pid, q):
            self.asked.append((pid, q))
            raise RuntimeError("down")
    db = mkdb(tmp_path, "o1"); w = Down()
    dd.run(db, w, "o1", "new_product", "refunds", sleep=lambda s: None)
    errors = [r[0] for r in db.conn.execute("SELECT error FROM discovery_log WHERE order_id='o1' AND person_id!='policy' AND error IS NOT NULL")]
    assert errors and all("retries exhausted" in e for e in errors)
    assert 1 <= len(w.asked) <= 9


def test_deflection_detector():
    assert not dd.useful("I can’t confirm the return window. Ask me about success.")
    assert not dd.useful("I don't know about that, sorry about it all.")
    assert dd.useful("Customers have 30 days from delivery; day 30 is still inside the window.")
