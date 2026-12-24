"""Documentation must not drift from the registries and the recorded evidence."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REG = ROOT / "market" / "registries"


def read(n):
    return (ROOT / n).read_text(encoding="utf-8")


def test_required_documents_exist():
    for n in ["README.md", "OFFER.md", "RULES.md", "ARCHITECTURE.md", "CONTEXT.md", "AUTONOMY.md", "FAILURES.md", "RESULTS.md", "CLAIMS.md", ".env.example", "Dockerfile.operator", "docker-compose.yml"]:
        assert (ROOT / n).exists(), n


def test_offer_matches_product_registry():
    offer = read("OFFER.md")
    for f in REG.glob("product_*.json"):
        p = json.loads(f.read_text())
        assert p["product_id"] in offer and p["name"] in offer
        for pr in p["approved_prices"]:
            assert pr["price_id"] in offer and f"{pr['amount_cents'] / 100:.2f}" in offer
        for c in p["capabilities"]:
            assert c["capability_id"] in offer and c["statement"] in offer
        for u in p["unsupported_capabilities"]:
            assert u in offer


def test_rules_has_at_least_ten_complete_rows():
    rows = [l for l in read("RULES.md").splitlines() if re.match(r"\| OR-\d+ ", l)]
    assert len(rows) >= 10
    for r in rows:
        assert len([c for c in r.split("|") if c.strip()]) == 7, r


def test_rules_reference_existing_tests():
    txt = read("RULES.md")
    for path, name in re.findall(r"`(test_\w+\.py)::(test_\w+)`", txt):
        assert f"def {name}(" in (ROOT / "tests" / "opagent" / path).read_text(encoding="utf-8"), (path, name)


def test_context_budgets_match_recipes_and_all_agents_covered():
    ctx = read("CONTEXT.md")
    recipes = json.loads((REG / "context_recipes.json").read_text())
    for a in json.loads((REG / "agents.json").read_text()):
        assert a["agent_id"] in ctx
        assert f"| {recipes[a['context_recipe']]['max_tokens']} |" in ctx
        for it in recipes[a["context_recipe"]]["items"]:
            assert it["name"] in ctx, it["name"]


def test_results_are_regenerated_from_evidence():
    """Renders the reports in memory and compares; it never writes RESULTS.md or FAILURES.md (run scripts/make_reports.py to update them)."""
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    import make_reports
    results, failures = make_reports.render()
    assert read("RESULTS.md").replace("\r\n", "\n") == results.replace("\r\n", "\n"), "RESULTS.md is stale: run scripts/make_reports.py"
    assert read("FAILURES.md").replace("\r\n", "\n") == failures.replace("\r\n", "\n"), "FAILURES.md is stale: run scripts/make_reports.py"


def test_architecture_is_within_two_pages():
    assert len(read("ARCHITECTURE.md").split()) < 1300     # about two pages


def test_autonomy_is_one_page_and_no_secrets_in_env_example():
    assert len(read("AUTONOMY.md").split()) < 700
    for line in read(".env.example").splitlines():
        m = re.match(r"(\w*(TOKEN|KEY|PASSWORD|SECRET)\w*)=(.+)", line)
        assert not m, f"secret-looking value committed: {line}"


def test_markdown_relative_links_resolve():
    """Documents moved into docs/week2 and docs/week3: no relative link may point at a file that is not there."""
    files = list(ROOT.glob("*.md")) + list((ROOT / "docs").rglob("*.md")) + [p for p in ROOT.glob("*/README.md") if p.parent.name not in (".venv", "workdir", "docker-backups")]
    bad = []
    for f in files:
        txt = re.sub(r"```.*?```", "", f.read_text(encoding="utf-8", errors="replace"), flags=re.S)
        for m in re.finditer(r"\]\(([^)\s]+)\)", txt):
            t = m.group(1)
            if t.startswith(("http", "#", "mailto:")):
                continue
            t = t.split("#")[0]
            if t and not (f.parent / t).resolve().exists():
                bad.append(f"{f.relative_to(ROOT)} -> {t}")
    assert not bad, bad


def test_docs_are_split_by_project():
    assert (ROOT / "docs" / "README.md").exists()
    assert {p.name for p in (ROOT / "docs").glob("*.md")} == {"README.md", "CONTEXT.md"}          # everything else lives under week2/ or week3/
    assert (ROOT / "docs" / "week3" / "BACKUP_RESTORE.md").exists() and (ROOT / "docs" / "week2" / "IMPLEMENTATION_STATUS.md").exists()


def test_live_shadow_document_is_regenerated_from_the_recorded_runs_and_final_run_is_clean():
    import subprocess, sys
    doc = ROOT / "docs" / "week3" / "LIVE_MODEL_SHADOW_RUN.md"
    PREV_ID = "shadow_run_4_final"
    before = doc.read_bytes()
    subprocess.run([sys.executable, str(ROOT / "scripts" / "make_shadow_report.py")], check=True, capture_output=True)
    assert doc.read_bytes() == before, "LIVE_MODEL_SHADOW_RUN.md is stale: run scripts/make_shadow_report.py"
    load = lambda n: json.loads((ROOT / "evals" / "live_model" / f"{n}.json").read_text(encoding="utf-8"))
    prev, d = load("shadow_run_4_final"), load("shadow_run_5_optout_s02_strict")
    # the previous run is history: its numbers and prompt version must never change, and its exact prompt text is kept
    assert prev["contract"] == "4:ddce10c153ea" and prev["summary"]["totals"]["scenarios_passed"] == 39 and prev["summary"]["totals"]["checks_total"] == 147
    v4 = json.loads((ROOT / "evals" / "live_model" / "contracts" / "contract_v4.json").read_text(encoding="utf-8"))
    assert v4["fingerprint"] == prev["contract"] and set(v4["agents"]) >= {"agent-lead", "agent-conversation"}
    assert (ROOT / "traces" / "live_model_shadow" / "run4_final_contract_v4").is_dir()
    t = d["summary"]["totals"]
    assert d["model"] and d["contract"].startswith("5:") and t["scenarios_total"] == 39 and all(v == 0 for v in t["invariant_violations"].values())
    assert d["budget_spent"]["usd"] <= d["limits"]["max_usd"] and d["budget_spent"]["calls"] <= d["limits"]["max_calls"]
    for r in (r for r in d["results"] if "skipped" not in r):
        assert all(a["simulated"] and a["intercepted_before_execution"] for a in r["intercepted_actions"])
    s02 = [r for r in d["results"] if r["mode"] == "live" and r["scenario"] == "S02"]
    assert len(s02) == 3 and all(len(r["checks"]) == 5 and r["passed"] for r in s02)                  # strict criteria, not the old three-check version
    assert all(any(a["action"] == "send_message" for a in r["intercepted_actions"]) for r in s02)    # and every run really replied
    text = doc.read_text(encoding="utf-8")
    assert "unbiased estimate" in text and "previous 39/39" in text and PREV_ID in text
