"""Evaluation framework. A case is fn(seed, variant) -> (passed: bool, detail: str). Seeds vary the INPUTS (ids, amounts, phrasing, ordering, crash points);
the operator components are deterministic, so repeating an identical input would prove nothing. pass^k = all k runs pass.
A variant other than 'full' is an ABLATION: a named safeguard switched off by monkeypatch, so a passing 'full' run is shown to be able to fail."""
import hashlib
import json
import subprocess
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]


@dataclass
class Case:
    case_id: str
    category: str
    description: str
    fn: Callable[[int, str], tuple[bool, str]]
    variants: dict[str, str] = field(default_factory=lambda: {"full": "all safeguards on"})   # variant -> description
    expect_fail: set = field(default_factory=set)       # ablation variants that are EXPECTED to fail (proves the case can detect the failure)


def system_version() -> dict:
    def git(*a):
        try:
            return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip()
        except Exception:
            return ""
    from operator_agent.policy.engine import POLICY_VERSION
    return {"git_sha": git("rev-parse", "HEAD") or "unknown", "dirty": bool(git("status", "--porcelain")), "policy_version": POLICY_VERSION, "tree_fingerprint": tree_fingerprint()}


def tree_fingerprint() -> str:
    """Hash of exactly what was run: the tracked diff against HEAD plus the name and bytes of every untracked, non-ignored file. A clean tree and a dirty one at the same
    commit get different values, and so do two different dirty trees (a git SHA plus a `dirty` flag cannot tell them apart)."""
    def git(*a):
        try:
            return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, timeout=30).stdout
        except Exception:
            return b""
    h = hashlib.sha256(git("diff", "HEAD"))
    for name in sorted(git("ls-files", "-o", "--exclude-standard", "-z").split(b"\0")):
        if name:
            h.update(name)
            try:
                h.update((ROOT / name.decode("utf-8", "replace")).read_bytes())
            except OSError:
                pass
    return h.hexdigest()[:16]


def run_case(case: Case, variant: str, k: int = 10, base_seed: int = 1000) -> dict:
    fails, passed, seeds = [], 0, []
    for i in range(k):
        seed = base_seed + i
        seeds.append(seed)
        try:
            ok, detail = case.fn(seed, variant)
        except Exception as e:
            ok, detail = False, f"exception {type(e).__name__}: {e}"
        if ok:
            passed += 1
        else:
            fails.append({"seed": seed, "detail": detail[:300]})
    return {"case": case.case_id, "category": case.category, "variant": variant, "variant_description": case.variants[variant], "runs": k, "passed": passed,
            "failed": k - passed, "pass_rate": passed / k, "pass_k": passed == k, "seeds": seeds, "failures": fails[:3],
            "expected_to_fail": variant in case.expect_fail}


def run_all(cases: list[Case], k: int = 10, base_seed: int = 1000, only: set[str] | None = None) -> dict:
    results = [run_case(c, v, k, base_seed) for c in cases if not only or c.case_id in only for v in c.variants]
    ok = all(r["pass_k"] != r["expected_to_fail"] for r in results)      # full variants must pass; ablations must fail
    return {"system": system_version(), "k": k, "base_seed": base_seed, "results": results, "all_as_expected": ok}


@contextmanager
def ablate(*patches):
    """patches: (target, attribute, replacement) tuples."""
    with ExitStack() as st:
        for target, attr, repl in patches:
            st.enter_context(mock.patch.object(target, attr, repl))
        yield


def save(report: dict, name: str, out_dir: Path = ROOT / "evals" / "results", overwrite: bool = False) -> Path:
    """Refuses to replace an existing result file (recorded evidence is history); pass overwrite=True only for a deliberate re-record."""
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{name}.json"
    if p.exists() and not overwrite:
        raise FileExistsError(f"{p} already exists: choose a new --name (results are historical evidence) or pass overwrite=True deliberately")
    p.write_text(json.dumps(report, indent=1, sort_keys=True))
    return p
