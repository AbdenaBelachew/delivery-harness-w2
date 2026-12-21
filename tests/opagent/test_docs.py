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
    import subprocess, sys
    before = (read("RESULTS.md"), read("FAILURES.md"))
    subprocess.run([sys.executable, str(ROOT / "scripts" / "make_reports.py")], check=True, capture_output=True)
    assert (read("RESULTS.md"), read("FAILURES.md")) == before, "RESULTS/FAILURES are stale: run scripts/make_reports.py"


def test_architecture_is_within_two_pages():
    assert len(read("ARCHITECTURE.md").split()) < 1300     # about two pages


def test_autonomy_is_one_page_and_no_secrets_in_env_example():
    assert len(read("AUTONOMY.md").split()) < 700
    for line in read(".env.example").splitlines():
        m = re.match(r"(\w*(TOKEN|KEY|PASSWORD|SECRET)\w*)=(.+)", line)
        assert not m, f"secret-looking value committed: {line}"
