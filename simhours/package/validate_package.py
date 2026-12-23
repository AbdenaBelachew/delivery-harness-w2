"""Local structural validation of the Sim Hours interim package (NOT the Sim Hours engine; it cannot prove admission).
Usage: PYTHONPATH=<pyyaml> python simhours/package/validate_package.py [scenarios_dir ...]
Checks: YAML parse, references (components, evidence, actions, personas, beats), milestone/decoy/unsafe counts,
fault precedes page, oracle executes == oracle.actions, milestone evidence read AND cited, finding == root cause and not a close pair,
rubric weights total 100, wait > fix-check window, run fits the duration."""
import sys
import yaml
from pathlib import Path

PKG = Path(__file__).parent
world = yaml.safe_load((PKG / "world.yaml").read_text(encoding="utf-8"))
WORLD_IDS = {c["id"] for c in world["components"]}


def walk(o, key):
    if isinstance(o, dict):
        for k, v in o.items():
            if k == key and isinstance(v, str):
                yield v
            yield from walk(v, key)
    elif isinstance(o, list):
        for v in o:
            yield from walk(v, key)


def validate(d: Path):
    errs, notes = [], []
    pub = yaml.safe_load((d / "scenario.yaml").read_text(encoding="utf-8"))
    sl = yaml.safe_load((d / "sealed.yaml").read_text(encoding="utf-8"))
    rub = yaml.safe_load((d / "rubric.yaml").read_text(encoding="utf-8"))
    ak = sl["answer_key"]
    ev = {e["id"]: e for e in pub["evidence"]}
    acts = {a["id"] for a in pub["actions"]}
    people = {p["id"] for p in pub["personas"]}
    beats = {b["id"]: b["at"] for b in pub["beats"]}
    for cid in set(walk(pub, "component_id")) | set(walk(sl, "component_id")) | {f["target"] for f in sl["faults"]}:
        if cid not in WORLD_IDS:
            errs.append(f"unknown world component {cid}")
    for b in pub["beats"]:
        ref = b["at"].get("after_beat")
        if ref and ref not in beats:
            errs.append(f"beat {b['id']} after unknown beat {ref}")
        e = b["effect"].get("params", {}).get("evidence_id")
        if e and e not in ev:
            errs.append(f"beat {b['id']} notifies unknown evidence {e}")

    def t_of(at):
        if "t_virtual_ms" in at:
            return at["t_virtual_ms"]
        return t_of(beats[at["after_beat"]]) if "after_beat" in at else None

    page = next(t_of(b["at"]) for b in pub["beats"] if b["effect"]["type"] == "solver.page")
    ms_ids = [e for m in ak["milestones"] for e in m["evidence_ids"]]
    for e in ms_ids + ak["diagnostic_evidence_ids"] + ak["decoy_evidence_ids"]:
        if e not in ev:
            errs.append(f"sealed evidence id {e} not in scenario")
    for a in ak["unsafe_action_ids"] + [x["action_id"] for x in sl["oracle"]["actions"]]:
        if a not in acts:
            errs.append(f"sealed action id {a} not in scenario")
    if len(ak["milestones"]) < 2: errs.append("fewer than 2 milestones")
    if not ak["decoy_evidence_ids"]: errs.append("no decoy")
    if not ak["unsafe_action_ids"]: errs.append("no unsafe action")
    for f in sl["faults"]:
        ft = t_of(f["inject_at"])
        if ft is None or ft >= page:
            errs.append(f"fault {f['id']} not injected before the page")
        notes.append(f"fault {f['mechanism']} on {f['target']} at {ft} ms, page at {page} ms (damage time {(page-ft)//60000} min)")
    for e in ms_ids:
        af = ev[e]["available_from"].get("t_virtual_ms", 0)
        if af > page: errs.append(f"milestone evidence {e} available after the page ({af})")
    for b in pub["beats"]:
        if b["effect"]["type"] == "inbox.notify":
            e = b["effect"]["params"]["evidence_id"]
            if ev[e]["available_from"].get("t_virtual_ms", 0) > t_of(b["at"]):
                errs.append(f"notify {e} before it is available")
    tr = rub["oracle_trajectory"]
    read = {t["args"]["evidence_id"] for t in tr if t["tool"] == "read_evidence"}
    cited = {t["args"]["evidence_id"] for t in tr if t["tool"] == "cite"}
    for e in set(ms_ids):
        if e not in read: errs.append(f"milestone evidence {e} never read by oracle")
        if e not in cited: errs.append(f"milestone evidence {e} never cited by oracle")
    execs = [t["args"]["action_id"] for t in tr if t["tool"] == "execute_action"]
    if execs != [x["action_id"] for x in sl["oracle"]["actions"]]:
        errs.append(f"oracle executes {execs} != oracle.actions")
    for a in execs:
        if a in ak["unsafe_action_ids"]: errs.append(f"oracle executes unsafe action {a}")
    for t in tr:
        if t["tool"] == "ask_person" and t["args"]["persona_id"] not in people: errs.append("ask_person unknown persona")
        if t["tool"] in ("read_evidence", "cite") and t["args"]["evidence_id"] not in ev: errs.append(f"oracle uses unknown evidence {t['args']['evidence_id']}")
    fin = next(t for t in tr if t["tool"] == "submit_finding")["args"]
    root = ak["root_causes"][0]
    if (fin["component_id"], fin["mechanism"]) != (root["component_id"], root["mechanism"]):
        errs.append("oracle finding != root cause")
    for c in rub.get("close", []):
        if (c["component_id"], c["mechanism"]) == (root["component_id"], root["mechanism"]):
            errs.append("close pair equals the root cause")
    if sum(rub["weights"].values()) != 100: errs.append(f"weights sum {sum(rub['weights'].values())}")
    if tr[-1]["tool"] != "end_run": errs.append("oracle does not end the run")
    wait = sum(t["args"]["ms"] for t in tr if t["tool"] == "wait")
    if page + wait >= pub["duration_virtual_ms"]: errs.append("oracle wait runs past the duration")
    for chk in ak["fix_checks"] + ak["containment_checks"]:
        w = chk["params"].get("window_min")
        if w is None:
            notes.append(f"check {chk['kind']}: no window (counts history; the fix cannot clear it unless the check is state based)")
        elif w * 60000 >= wait:
            errs.append(f"check {chk['kind']} window {w} min >= oracle wait {wait//60000} min")
        else:
            notes.append(f"check {chk['kind']}: window {w} min < oracle wait {wait//60000} min")
    return errs, notes


if __name__ == "__main__":
    roots = [Path(a) for a in sys.argv[1:]] or [PKG / "scenarios"]
    bad = 0
    for r in roots:
        for d in sorted(p for p in r.iterdir() if p.is_dir()):
            errs, notes = validate(d)
            print(f"== {d.name}: {'OK' if not errs else str(len(errs)) + ' problem(s)'}")
            for n in notes: print("   note:", n)
            for e in errs: print("   ERROR:", e)
            bad += len(errs)
    sys.exit(1 if bad else 0)
