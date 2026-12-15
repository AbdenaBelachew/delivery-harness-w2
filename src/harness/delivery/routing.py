"""Configurable model routing + stage ledger with sum validation. Model names are config, not hardcoded in logic."""
import json
from dataclasses import dataclass, field

DETERMINISTIC = {"money_arithmetic", "date_calc", "dedup", "rule_enforcement"}

DEFAULT_ROUTES = [  # ordered; first match wins. Models are ASSUMPTIONS to be tuned from measured results.
    {"when": {"criticality": "high"}, "model": "strong"},
    {"when": {"stage": "PLAN"}, "model": "strong"},
    {"when": {"retries_gte": 2}, "model": "strong"},
    {"when": {}, "model": "cheap"},
]


@dataclass
class Router:
    routes: list = field(default_factory=lambda: list(DEFAULT_ROUTES))
    changes: list = field(default_factory=list)
    _saved: int = 0

    def route(self, task_kind: str, stage: str, criticality: str = "low", retries: int = 0) -> str | None:
        if task_kind in DETERMINISTIC:
            return None  # no model: deterministic code
        for r in self.routes:
            w = r["when"]
            if all([w.get("criticality", criticality) == criticality, w.get("stage", stage) == stage,
                    retries >= w.get("retries_gte", 0)]):
                return r["model"]
        raise LookupError("no route")

    def change_route(self, index: int, new_model: str, reason: str, cost_effect=None, time_effect=None, quality_impact=None):
        old = self.routes[index]["model"]
        self.routes[index] = {**self.routes[index], "model": new_model}
        self.changes.append({"index": index, "previous": old, "new": new_model, "reason": reason, "cost_effect": cost_effect,
                             "time_effect": time_effect, "quality_impact": quality_impact})


def _persist(self, db) -> int:
    """Store routing changes not yet saved. Returns how many were written."""
    from harness.core.db import utcnow
    new = self.changes[self._saved:]
    with db.lock:
        for c in new:
            db.conn.execute("INSERT INTO routing_changes (route_index,previous_model,new_model,reason,cost_effect,time_effect,quality_impact,created_at) VALUES (?,?,?,?,?,?,?,?)",
                            (c.get("index"), c["previous"], c["new"], c["reason"], c["cost_effect"], c["time_effect"], c["quality_impact"], utcnow()))
    self._saved = len(self.changes)
    return len(new)


Router.persist = _persist


class Ledger:
    def __init__(self):
        self.rows: list[dict] = []

    def record(self, **row):
        self.rows.append(row)

    def totals(self) -> dict:
        t: dict = {}
        for r in self.rows:
            t[r["stage"]] = round(t.get(r["stage"], 0) + r["cost_usd"], 10)
        return t

    def validate(self, reported_total: float, budget: float | None = None) -> list[str]:
        errs, s = [], sum(r["cost_usd"] for r in self.rows)
        if abs(s - reported_total) > 1e-9:
            errs.append(f"stage rows sum {s} != reported {reported_total}")
        if budget is not None and s > budget:
            errs.append(f"over budget {s} > {budget}")
        return errs

    def dump(self, path: str):
        with open(path, "w") as f:
            json.dump(self.rows, f, indent=1)
