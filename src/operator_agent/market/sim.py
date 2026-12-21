"""Simulated market (all fictional). PUBLIC view goes to the operator; hidden facts stay inside the simulator and only surface through replies.
poll() is deterministic: given who we contacted and when, it returns the customer messages due by `now`."""
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

DEFAULT = Path(__file__).resolve().parents[3] / "market" / "fixtures" / "market.json"
SLOT_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")


class MarketSim:
    def __init__(self, path: Path = DEFAULT):
        d = json.loads(Path(path).read_text())
        self.seed = d["seed"]
        self.companies = {c["company_id"]: c for c in d["companies"]}
        self.people = {p["person_id"]: p for p in d["people"]}
        self.delivered: set[tuple[str, int]] = set()

    def company_ids(self): return sorted(self.companies)

    def get_company(self, pid: str) -> dict | None:
        """PUBLIC view. No hidden facts, no scripts, no real budget."""
        c = self.companies.get(pid)
        if c is None:
            return None
        return {"name": c["name"], "industry": c["industry"], "team_size": c["team_size"], "backlog": c["development_backlog"], "stack": c["tech_stack"],
                "budget_band": c["budget"]["band"], "software_products": c["software_products"], "decision_makers": [d for d in c["decision_makers"] if d["public"]]}

    def poll(self, prospect_id: str, now: datetime, first_contact: datetime | None, our_texts: list[str]) -> list[dict]:
        """Customer messages due by `now`. Each is {external_id, text, duplicates}. Delivered at most once per step (duplicates flag asks the runner to re-deliver the same id)."""
        c = self.companies.get(prospect_id)
        if c is None or first_contact is None:
            return []
        script = self.people[c["primary_contact"]]["script"]
        slot = next((m.group(0) for t in our_texts for m in [SLOT_RE.search(t)] if m), None)
        out = []
        for i, s in enumerate(script):
            if (prospect_id, i) in self.delivered or now < first_contact + timedelta(days=s["day"]):
                continue
            text = s["text"]
            if "{slot}" in text:
                if slot is None:
                    continue
                text = text.replace("{slot}", slot)
            self.delivered.add((prospect_id, i))
            out.append({"external_id": f"{prospect_id}-m{i}", "text": text, "duplicates": 2 if s.get("duplicate") else 1})
        return out
