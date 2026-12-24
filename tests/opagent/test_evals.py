"""The eval suite tested by running it: every full variant must pass all runs, and every ablation must FAIL all runs (otherwise the case cannot detect its failure)."""
import pytest
from operator_agent.evals.cases import CASES
from operator_agent.evals.framework import run_case, system_version


@pytest.mark.parametrize("case", CASES, ids=[c.case_id for c in CASES])
def test_case_passes_when_safeguards_on_and_fails_when_ablated(case):
    for variant in case.variants:
        r = run_case(case, variant, k=3, base_seed=500)
        if variant in case.expect_fail:
            assert r["passed"] == 0, f"{case.case_id}/{variant}: ablation did not fail, so the case cannot detect this failure: {r}"
            assert r["failures"] and r["failures"][0]["detail"]
        else:
            assert r["pass_k"], f"{case.case_id}/{variant}: {r['failures']}"


def test_result_records_runs_seeds_and_version():
    r = run_case(CASES[0], "full", k=4, base_seed=7)
    assert (r["runs"], r["passed"], r["failed"], r["pass_rate"]) == (4, 4, 0, 1.0) and r["seeds"] == [7, 8, 9, 10]
    v = system_version()
    assert v["policy_version"] == "policy-1.1" and "git_sha" in v


def test_every_scenario_has_a_full_and_an_ablation_variant():
    sc = [c for c in CASES if c.category == "scenario"]
    assert {c.case_id.split("_")[0] for c in sc} >= {"S1", "S2a", "S3", "S4", "S5"}
    assert all(len(c.variants) >= 2 and c.expect_fail for c in sc)
