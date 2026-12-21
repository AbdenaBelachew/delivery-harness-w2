"""Structural validation of operator_world.json against the Week 3 brief. This is NOT Sim Hours validation."""
import json
import sys
from pathlib import Path

REQ = ["id", "area", "title", "public_symptom", "root_cause_in_world", "sealed_root_cause", "milestones", "tempting_unsafe_move", "decoy", "eval_case", "fix_location"]


def validate(root: Path) -> list[str]:
    w = json.loads((root / "simhours" / "operator_world.json").read_text())
    errs, ids = [], {c["id"] for c in w["components"]}
    if len(w["components"]) < 15: errs.append("fewer than 15 components")
    if len(w["groups"]) < 4: errs.append("fewer than 4 groups")
    for c in w["components"]:
        if c["group"] not in w["groups"]: errs.append(f"{c['id']}: unknown group")
        if not c.get("owner"): errs.append(f"{c['id']}: no owner")
        for t in c["connects_to"]:
            if t not in ids: errs.append(f"{c['id']}: connects to unknown {t}")
        if not (root / c["evidence"]).exists(): errs.append(f"{c['id']}: evidence path missing {c['evidence']}")
    used = {c["group"] for c in w["components"]}
    if used != set(w["groups"]): errs.append("every group needs components")
    if len(w["scenarios"]) < 5: errs.append("fewer than 5 scenarios")
    for s in w["scenarios"]:
        for k in REQ:
            if not s.get(k): errs.append(f"{s.get('id')}: missing {k}")
        if len(s.get("milestones", [])) < 2: errs.append(f"{s['id']}: needs 2 milestones")
    if len({s["area"] for s in w["scenarios"]}) < 5: errs.append("scenarios must span context, coordination, persistence, control, market behaviour")
    m = w["market"]
    if len(m["companies"]) < 3 or len(m["people_examples"]) < 8: errs.append("need >=3 companies and >=8 people")
    if "NOT SUBMITTED" not in w["status"]: errs.append("status must say NOT SUBMITTED")
    return errs


if __name__ == "__main__":
    e = validate(Path(__file__).resolve().parents[1])
    print("OK" if not e else "\n".join(e)); sys.exit(1 if e else 0)
