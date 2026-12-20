"""Rebuild a versioned mold from a LOGGED discovery conversation, offline and deterministically (no model, no network).

    python scripts/mold_from_conversation.py conversations/halden-order-1.json [conversations/halden-change-1.json ...]

Honesty: this is an offline reconstruction from a recorded transcript. The Halden run itself used the built-in RefundDesk, so
no `molds` row was written by that run. Every requirement here carries `qa:<n>` evidence from the transcript, or an explicit
Default (persona deflected) - `Mold.validate()` must return no errors or the script exits non-zero.
"""
import json
import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from harness.delivery.coverage import is_rule  # noqa: E402
from harness.delivery.mold import Default, Mold, Requirement  # noqa: E402

RULE = re.compile(r"\b(R\d{1,2})\s+([^.]+)\.\s*(.*?)(?=\bR\d{1,2}\s+[A-Z]|\Z)", re.S)


def request_text(db_path: str, order_id: str) -> str:
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    row = c.execute("SELECT payload FROM orders WHERE order_id=?", (order_id,)).fetchone()
    return json.loads(row[0]).get("request_text", "") if row else ""


def page_text(answer: str) -> str:
    try:
        return json.loads(answer)["page"]["text"]
    except (ValueError, KeyError, TypeError):
        return answer


def build(conv: dict, text: str, prior: Mold | None = None) -> Mold:
    oid, tag = conv["order_id"], (f"-v{prior.version + 1}" if prior else "")
    reqs = [Requirement(f"REQ-ORDER{tag}", text, "order", evidence=(f"order:{oid}",), decision_reason="client's stated request (untrusted text)")]
    if prior:
        reqs[0] = Requirement(f"REQ-change_order{tag}", text, "change_management", evidence=(f"order:{oid}",),
                              decision_reason="client's change order",
                              supersedes=tuple(r.id for r in prior.requirements if r.kind == "policy_rule" and r.id.split("-")[2] in ("R1", "R2", "R10")))
    for qa in conv["qa"]:
        ref, topic, ans = qa["ref"], qa["topic"], qa.get("answer") or ""
        if topic == "policy_page":
            for rid, title, body in RULE.findall(page_text(ans)):
                reqs.append(Requirement(f"REQ-rule-{rid}{tag}", f"{rid} {title}. {body.strip()}", "policy_rule", evidence=(ref,),
                                        decision_reason="stated on the client's returns policy page"))
        elif is_rule(ans):
            reqs.append(Requirement(f"REQ-{topic}{tag}", ans.strip(), topic, evidence=(ref,), decision_reason=f"answered by {qa['person']}"))
        else:
            reqs.append(Requirement(f"REQ-{topic}-DEFAULT{tag}", f"{topic}: no usable answer; follow the policy page, escalate if it is silent.", topic,
                                    evidence=(ref,), default=Default("Follow the policy page where it speaks; otherwise hand the ticket to a person.",
                                                                    f"persona deflected ({ref})", "the client's real practice may differ", True),
                                    decision_reason="asked, deflected, default recorded"))
    if prior:
        return prior.next_version([*prior.requirements, *reqs], f"change order {oid}")
    return Mold(f"prod-{oid}", 1, tuple(reqs), f"initial mold from order {oid} (offline reconstruction from the logged transcript)")


def main(argv: list[str]) -> int:
    db = str(Path(__file__).resolve().parents[1] / "workdir_run6" / "harness.sqlite3")
    mold, out = None, Path(__file__).resolve().parents[1] / "molds"
    out.mkdir(exist_ok=True)
    for f in argv:
        conv = json.loads(Path(f).read_text(encoding="utf-8"))
        mold = build(conv, request_text(db, conv["order_id"]), mold)
        errs = mold.validate()
        if errs:
            print("INVALID", errs)
            return 1
        dest = out / f"{mold.product_id}.v{mold.version}.json"
        dest.write_text(mold.to_json(), encoding="utf-8")
        facts = [r for r in mold.active_requirements() if r.evidence and r.default is None and r.kind != "order"]
        print(f"{dest.name}: {len(mold.requirements)} requirements, {len(facts)} evidenced, "
              f"{sum(1 for r in mold.requirements if r.default)} defaults, superseded={sum(len(r.supersedes) for r in mold.requirements)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
