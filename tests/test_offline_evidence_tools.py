"""The offline mold reconstruction and the commit trace script."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import mold_from_conversation as mfc  # noqa: E402
import trace_commit  # noqa: E402
from harness.delivery.mold import Mold  # noqa: E402


def conv(name):
    return json.loads((ROOT / "conversations" / f"{name}.json").read_text(encoding="utf-8"))


def test_halden_mold_is_valid_traceable_and_the_change_order_supersedes_only_what_it_changes():
    v1 = mfc.build(conv("halden-order-1"), "returns desk")
    assert v1.validate() == [] and v1.version == 1
    assert all(r.evidence for r in v1.requirements)                     # every requirement cites qa:<n> or the order
    assert {"qa:26"} <= {e for r in v1.requirements for e in r.evidence}
    v2 = mfc.build(conv("halden-change-1"), "holiday change", v1)
    assert v2.validate() == [] and v2.version == 2 and v2.parent_version == 1
    assert len(v1.requirements) < len(v2.requirements)                  # v1 is never mutated
    gone = {i for r in v2.requirements for i in r.supersedes}
    assert gone == {"REQ-rule-R1", "REQ-rule-R2", "REQ-rule-R10"}
    assert "REQ-rule-R5" in {r.id for r in v2.active_requirements()}


def test_committed_molds_round_trip():
    for f in (ROOT / "molds").glob("*.json"):
        assert Mold.from_json(f.read_text(encoding="utf-8")).validate() == []


def test_trace_reports_missing_links_instead_of_inventing_them(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "a").write_text("x")
    msg = "mold v1\n\nProduct-Id: p\nProduct-Version: v1\nIssue: none\nSimHours-Run: r1\nStage: MOLD\n"
    env = ["-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), *env, "commit", "-q", "-m", msg], check=True)
    sha = subprocess.run(["git", "-C", str(tmp_path), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    text = "\n".join(trace_commit.trace(str(tmp_path), sha, None))
    assert "SimHours-Run: r1" in text and "NOT RECORDED" in text
