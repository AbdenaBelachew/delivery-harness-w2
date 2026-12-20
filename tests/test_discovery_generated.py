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
    assert not useful("This is a quick check of your harness. Ask me anything.")
    assert useful("Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer.")


def test_contract_check_chatter_is_not_stored_as_a_requirement():
    class CheckWorld:
        def brief(self, oid):
            return {"client": "Contract check shop", "summary": "quick check",
                    "people": [{"id": "sam", "name": "Sam", "role": "owner"}]}

        def ask(self, oid, pid, q):
            return "This is a quick check of your harness. Ask me anything."

    db, w = Db(), CheckWorld(); mkorder(db)
    mold = discover(db, w, "o1", "p", "Build an app that refunds what each ticket asks for.", topics=["business_policies"], max_questions=8)
    texts = " ".join(r.text for r in mold.requirements)
    assert "quick check of your harness" not in texts
    assert any(r.default for r in mold.requirements)


def test_repeated_off_topic_line_is_not_recorded():
    rows = [
        (1, "financial_limits", "tomas", "What monetary limits apply?", "About twenty office customers order every week."),
        (2, "success_criteria", "tomas", "How will you judge success?", "About twenty office customers order every week."),
    ]
    assert not recorded(rows[0][3], rows[0][4], "tomas", rows)


def test_status_line_with_shared_words_is_not_recorded():
    question = "When a customer asks to pause, what exactly changes, until when, and what must stay the same?"
    answer = "Most tickets are skips, pauses and address changes; a few are complaints."
    assert useful(answer)
    assert not recorded(question, answer, "roisin", [])


def test_persona_hints_and_order_cues_are_asked_before_generic_topics():
    db, w = Db(), PantryWorld(); mkorder(db)
    mold = discover(db, w, "o1", "p", REQUEST, max_questions=40)
    questions = [q for _, q in w.asked]
    # every support-desk concern is put to somebody, each as its own focused question
    assert any("skip" in q.lower() for q in questions) and any("cutoff" in q.lower() for q in questions)
    assert any("swap" in q.lower() for q in questions)
    assert not any(REQUEST[:40] in q for q in questions)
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


def test_policy_pages_and_hint_keys_become_requirements():
    class PolicyWorld(PantryWorld):
        def brief(self, oid):
            brief = super().brief(oid)
            for person in brief["people"]:
                person["suggested_questions"] = person.pop("hints")
            return brief

        def call_tool(self, name, args=None):
            if name == "policy_list":
                return {"pages": [{"page_id": "swaps"}]}
            if name == "policy_read":
                return {"page_id": "swaps", "text": "A swap must keep the declared allergen list unchanged."}
            raise AssertionError(name)

    db, w = Db(), PolicyWorld(); mkorder(db)
    mold = discover(db, w, "o1", "p", REQUEST, max_questions=40)
    texts = " ".join(r.text for r in mold.requirements)
    assert "allergen list unchanged" in texts
    assert any(r.kind == "policy_page" for r in mold.requirements)


def test_order_cue_deflections_do_not_skip_topic_questions():
    class LiveLikeWorld:
        def __init__(self):
            self.asked = []

        def brief(self, oid):
            return {
                "client": "Larkspur Pantry",
                "summary": "box desk",
                "people": [
                    {"id": "roisin", "name": "Roisin", "role": "Customer support"},
                    {"id": "declan", "name": "Declan", "role": "Kitchen lead"},
                    {"id": "aoife", "name": "Aoife", "role": "Accounts"},
                    {"id": "tomas", "name": "Tomas", "role": "Office"},
                ],
            }

        def ask(self, oid, pid, q):
            self.asked.append((pid, q))
            ql = q.lower()
            if "business policies" in ql or "monetary limits" in ql or "approval" in ql:
                return "You can skip, pause or change a box up to 48 hours before delivery. Missing items are refunded within 7 days."
            if pid == "aoife" and ("refund" in ql or "credit" in ql or "invoice" in ql or "missing" in ql or "damaged" in ql):
                return "Missing or damaged items are refunded to the card within 7 days. A credit cannot exceed the price paid."
            if pid == "declan" and ("kitchen" in ql or "cutoff" in ql or "box" in ql or "allergen" in ql):
                return "Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer."
            if pid == "roisin" and ("skip" in ql or "pause" in ql or "address" in ql or "cancel" in ql):
                return "You can skip, pause or change a box up to 48 hours before delivery. A skip lasts until the next box unless the customer names a date."
            if pid == "roisin":
                return "Most tickets are skips, pauses and address changes; a few are complaints."
            if pid == "declan":
                return "At 09:00: The packing list for Monday changed late twice this month."
            if pid == "aoife":
                return "Ask me about refunds, credits or invoices."
            return "About twenty office customers order every week."

        def call_tool(self, name, args=None):
            if name == "policy_list":
                return {"pages": [{"page_id": "changes"}]}
            if name == "policy_read":
                return {"page": {"title": "Changing your box", "text": "You can skip, pause or change your box up to 48 hours before your delivery day."}}
            raise AssertionError(name)

    db, w = Db(), LiveLikeWorld(); mkorder(db)
    mold = discover(db, w, "o1", "p", REQUEST, max_questions=60)
    questions = [q.lower() for _, q in w.asked]
    assert any("missing" in q for q in questions) and any("approval" in q for q in questions)
    texts = " ".join(r.text for r in mold.requirements)
    assert "Most tickets are skips" not in texts
    assert "48 hours" in texts
    assert any("refunds, credits" in q.lower() or "refund" in q.lower() for q in questions)
    assert "refunded to the card" in texts or "within 7 days" in texts
    assert not mold.validate()


def test_empty_client_uses_order_client_name_not_the_request_text():
    class Nameless(PantryWorld):
        def brief(self, oid):
            brief = super().brief(oid)
            brief["client"] = ""
            brief["summary"] = REQUEST
            return brief

    db, w = Db(), Nameless(); mkorder(db)
    discover(db, w, "o1", "p", REQUEST, client="Larkspur Pantry", topics=["success_criteria"], max_questions=40)
    asked = [q for _, q in w.asked]
    assert asked and not any(REQUEST[:40] in q for q in asked), "the request prose must never be pasted into a question"


def test_requirement_ledger_keeps_evidence_refs():
    db, w = Db(), PantryWorld(); mkorder(db)
    mold = discover(db, w, "o1", "p", REQUEST, conv_dir=None)
    ids = {r.id for r in mold.requirements}
    assert "REQ-ORDER" in ids
    stated = [r for r in mold.requirements if r.id != "REQ-ORDER" and not r.default]
    assert stated and all(e.startswith("qa:") for r in stated for e in r.evidence)
