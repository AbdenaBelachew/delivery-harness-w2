"""Generated-mode discovery: deflections, clock chatter, persona hints, and order cues.
These tests use a fake world. They do not prove a live Sim Hours discovery score."""
from harness.core.db import Db
from harness.delivery.discovery import discover, recorded, useful


REQUEST = (
    "Customers write to us to skip, pause, cancel, change addresses, swap meals and complain "
    "about missing or spoiled items. Build a box desk that handles these tickets end to end "
    "in our systems and keeps the kitchen and accounts right. Talk to the team."
)


class PantryWorld:
    def __init__(self):
        self.asked = []

    def brief(self, oid):
        return {
            "client": "Larkspur Pantry",
            "summary": "box desk for skips, pauses, swaps and complaints",
            "people": [
                {"id": "declan", "name": "Declan", "role": "Kitchen lead",
                 "hints": ["Ask me about the kitchen, cutoffs or what goes in a box."]},
                {"id": "tomas", "name": "Tomas", "role": "Accounts",
                 "hints": ["Ask me about billing and office accounts."]},
                {"id": "roisin", "name": "Roisin", "role": "Customer support",
                 "hints": ["Ask me about skips, pauses and address changes."]},
            ],
        }

    def ask(self, oid, pid, q):
        self.asked.append((pid, q))
        ql = q.lower()
        if pid == "declan" and ("kitchen" in ql or "cutoff" in ql or "box" in ql or "swap" in ql or "allergen" in ql or "meal" in ql):
            return "Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer."
        if pid == "roisin" and ("skip" in ql or "pause" in ql or "address" in ql or "communication" in ql or "tone" in ql or "wording" in ql):
            return "Sign replies 'The Larkspur Pantry team' and keep them short and warm. A skip lasts until the next box unless the customer names a date."
        if pid == "tomas" and ("bill" in ql or "account" in ql or "money" in ql or "fee" in ql or "refund" in ql or "credit" in ql):
            return "Office accounts are invoiced weekly. A missing-item credit cannot exceed the price paid for that item."
        if pid == "declan":
            return "Ask me about the kitchen, cutoffs or what goes in a box."
        if pid == "tomas":
            return "About twenty office customers order every week."
        if "09:00" in q:
            return "At 09:00: Sunday evenings bring the most tickets."
        return "At 09:00: Sunday evenings bring the most tickets, mostly about Monday deliveries and subscriptions."


def mkorder(db, oid="o1"):
    with db.lock:
        db.conn.execute(
            "INSERT INTO orders VALUES (?,?,?,?,?,?)",
            (oid, "new", "queued", '{"order_id":"%s"}' % oid, "t", "t"),
        )


def test_useful_rejects_deflections_and_clock_chatter():
    assert not useful("Ask me about the kitchen, cutoffs or what goes in a box.")
    assert not useful("At 09:00: Subscription numbers grew again after the spring menu went out.")
    assert not useful("We want every customer sorted the same day. Ask me about anything specific.")
    assert useful("Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer.")


def test_repeated_off_topic_line_is_not_recorded():
    rows = [
        (1, "financial_limits", "tomas", "What monetary limits apply?", "About twenty office customers order every week."),
        (2, "success_criteria", "tomas", "How will you judge success?", "About twenty office customers order every week."),
    ]
    assert not recorded(rows[0][3], rows[0][4], "tomas", rows)


def test_persona_hints_and_order_cues_are_asked_before_generic_topics():
    db, w = Db(), PantryWorld(); mkorder(db)
    mold = discover(db, w, "o1", "p", REQUEST, max_questions=40)
    questions = [q for _, q in w.asked]
    assert any("kitchen, cutoffs" in q for q in questions)
    assert any("skip" in q.lower() and "what exactly changes" in q.lower() for q in questions)
    texts = " ".join(r.text for r in mold.requirements)
    assert "allergen" in texts
    assert "Larkspur Pantry team" in texts
    assert "Ask me about the kitchen" not in texts
    assert "At 09:00" not in texts
    assert "About twenty office customers" not in texts
    assert all(r.evidence or r.default for r in mold.requirements)
    assert not mold.validate()


def test_deflection_moves_to_the_next_person():
    db, w = Db(), PantryWorld(); mkorder(db)
    discover(db, w, "o1", "p", REQUEST, topics=["business_policies"], max_questions=20)
    people_for_policy = [pid for pid, q in w.asked if "business policies" in q.lower() or q.endswith(" ") or "  " in q]
    # A kitchen deflection on a generic policy question must not stop the topic.
    assert any(pid != "declan" for pid, _ in w.asked)


def test_requirement_ledger_keeps_evidence_refs():
    db, w = Db(), PantryWorld(); mkorder(db)
    mold = discover(db, w, "o1", "p", REQUEST, conv_dir=None)
    ids = {r.id for r in mold.requirements}
    assert "REQ-ORDER" in ids
    hinted = [r for r in mold.requirements if r.kind == "persona_hint"]
    assert hinted and all(e.startswith("qa:") for r in hinted for e in r.evidence)
