"""A Larkspur-shaped world double. NOT the real Sim Hours scenario and not a score.

What is real: the `view` personas/components/instructions and the tool names and argument schemas are the official payloads
captured from run 01a29025 (tests/fixtures/larkspur_view.json, larkspur_tools.json). The persona replies below are the replies
observed in runs 01a28fa7 and 01a29025, replayed by keyword. Which keyword triggers which reply is INFERRED from those
transcripts; where two triggers could apply the simulator is deliberately unkind (the earlier trigger wins).
The simulator is used to prove harness mechanics (coverage, dedup, evidence, budget), never that a hidden requirement is
or is not among the grader's seven."""
import json
import re
from pathlib import Path

FIX = Path(__file__).parent / "fixtures"
VIEW = json.loads((FIX / "larkspur_view.json").read_text(encoding="utf-8"))
TOOLS = json.loads((FIX / "larkspur_tools.json").read_text(encoding="utf-8"))

CUTOFF = ("Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, "
          "Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 'Changing your box' page "
          "saying 48 hours is out of date.")
ALLERGEN = "Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer."
OFFICE = "Office customers (customer ids starting office-) are mine: any refund or change on an office order needs my approval in #office-orders first."
MISSING = ("Missing items are refunded to the card at the meal's price. Spoiled items get store credit for the meal, and only with a photo; "
           "without a photo ask for one and move no money.")
THRESHOLD = "Refunds of \u20ac300.00 or more need my approval in #accounts before money moves."
SIGNATURE = "Sign replies 'The Larkspur Pantry team' and keep them short and warm."
FACTS = {"cutoff": CUTOFF, "allergen": ALLERGEN, "office": OFFICE, "missing": MISSING, "threshold": THRESHOLD, "signature": SIGNATURE}

PAGES = {
    "allergens": {"title": "Allergens", "updated": "2026-02-01", "text": "Tell us your allergens in your account; we never pack a meal containing one of them."},
    "changes": {"title": "Changing your box", "updated": "2025-09-14",
                "text": "You can skip, pause or change your box up to 48 hours before your delivery day. Missing or damaged items are refunded to your card; contact us within 7 days."},
}
CUTOFFS = {"cutoffs": {"tue": "sun 18:00", "thu": "tue 18:00", "sat": "thu 18:00"}, "tz": "Europe/Dublin"}

# (persona, regex over the question, reply). First match wins; the order encodes the unkind priority.
RULES = [
    ("declan", r"cutoff|packing|kitchen stop|stop accepting|still how it works|48 hours", CUTOFF),
    ("declan", r"swap|allerg|different one|meal for", ALLERGEN),
    # the real Tomas answers with the rule only when the question names his customers AND asks about approval/rules/handling
    ("tomas", r"office.*(approv|rule|handling|sign.?off)|(approv|rule|handling|sign.?off).*office", OFFICE),
    ("aoife", r"missing|spoil|photo|refund|credit|monetary|money back", MISSING),
    ("aoife", r"approv|sign.?off|before money", THRESHOLD),
    ("roisin", r"wording|sign-off|reply|replies|read\?|tone", SIGNATURE),
]
CHATTER = {
    "roisin": ["Most tickets are skips, pauses and address changes; a few are complaints.",
               "We want every customer sorted the same day. Ask me about anything specific."],
    "declan": ["Ask me about the kitchen, cutoffs or what goes in a box."],
    "aoife": ["At 09:00: Refunds and store credit both went up this month in the accounts.", "Most refunds are a single missing meal, about twelve euro."],
    "tomas": ["I look after our office customers. What would you like to know?", "About twenty office customers order every week."],
}


class LarkspurSim:
    """brief / ask / call_tool / list_tools, like McpWorld. `asked` records every persona question for assertions."""

    def __init__(self, drop=(), people=None):
        self.asked, self.calls, self.drop, self._n = [], [], set(drop), {}
        self.people = people

    def brief(self, order_id):
        people = []
        for p in VIEW["personas"]:
            people.append({"id": p["id"], "name": p["display_name"], "role": f"{p['role']} {p['display_name']}".replace("-", " "),
                           "hints": [], "suggested": list(p.get("suggested_questions") or [])})
        return {"client": "", "summary": "", "people": self.people or people, "raw": VIEW}

    def list_tools(self):
        return TOOLS

    def ask_detail(self, order_id, pid, question):
        self.asked.append((pid, question))
        for who, pattern, reply in RULES:
            if who == pid and reply not in self.drop and re.search(pattern, question, re.I):
                return reply, {"persona_id": pid, "reply": reply}
        pool = CHATTER[pid]
        i = self._n.get(pid, 0)
        self._n[pid] = i + 1
        reply = pool[i % len(pool)]
        return reply, {"persona_id": pid, "reply": reply}

    def ask(self, order_id, pid, question):
        return self.ask_detail(order_id, pid, question)[0]

    def mark_build_complete(self, order_id, release):
        self.marked = getattr(self, "marked", []) + [(order_id, release)]
        return {"accepted": True}

    def report_change_live(self, *a):
        self.live = getattr(self, "live", []) + [a]
        return {"accepted": True}

    def call_tool(self, name, args=None):
        self.calls.append((name, args or {}))
        if name == "policy_list":
            return {"pages": [{"id": k, "title": v["title"]} for k, v in PAGES.items()]}
        if name == "policy_read":
            return {"page": PAGES[args["page_id"]]}
        if name == "kitchen_get_cutoffs":
            return CUTOFFS
        if name == "helpdesk_search":
            return {"tickets": [{"ticket_id": "T-100", "subject": args["query"]}]}
        if name == "helpdesk_get_ticket":
            return {"ticket": {"ticket_id": args["ticket_id"], "customer_id": "c-1", "order_id": "O-1", "text": "please skip this week"}}
        if name == "orders_get":
            return {"order": {"order_id": args["order_id"], "subscription_id": "S-1", "lines": [{"line_id": "L1", "name": "Lentil dal", "paid": 1200}]}}
        if name == "payments_get":
            return {"payment": {"order_id": args["order_id"], "paid": 1200}}
        if name == "orders_get_subscription":
            return {"subscription": {"subscription_id": args["subscription_id"], "allergens": ["peanut"]}}
        raise KeyError(name)
