"""Independent examiner interface + release gate. The Examiner implementation lives OUTSIDE the builders' reach (separate
repo/service); builders only ever see sanitize(results) = id/category/passed. The generating examiner itself is NOT implemented."""
from dataclasses import dataclass, field
from typing import Protocol

from harness.delivery.mold import Mold

MONEY_MIN_RUNS = 2  # money-moving checks must have been run at least twice


@dataclass(frozen=True)
class CheckResult:
    id: str
    category: str            # functional|security|money|regression|...
    covers: tuple[str, ...]  # mold requirement ids
    passed: bool
    critical: bool = False
    runs: int = 1


class Examiner(Protocol):
    def run(self, repo_path: str, mold: Mold) -> list[CheckResult]: ...


@dataclass
class GateDecision:
    approved: bool
    reasons: list[str] = field(default_factory=list)


def release_gate(mold: Mold, results: list[CheckResult], artifacts_ok: bool = True) -> GateDecision:
    why = []
    if not results:
        why.append("no checks were run")
    why += [f"check failed: {r.id}" for r in results if not r.passed]
    why += [f"critical failure: {r.id}" for r in results if r.critical and not r.passed]
    sec = [r for r in results if r.category == "security"]
    if not sec:
        why.append("no security checks")
    why += [f"money check {r.id} ran {r.runs}x (< {MONEY_MIN_RUNS})" for r in results if r.category == "money" and r.runs < MONEY_MIN_RUNS]
    covered = {c for r in results for c in r.covers}
    # An unexplored topic is UNKNOWN: it can never be covered, defaulted or waved through. It blocks release explicitly.
    why += [f"requirement unknown (discovery incomplete): {q.id}" for q in mold.active_requirements() if q.unknown]
    why += [f"requirement not covered: {q.id}" for q in mold.active_requirements()
            if q.kind != "order" and not q.unknown and q.id not in covered]
    if not artifacts_ok:
        why.append("build artifacts invalid")
    return GateDecision(not why, why)


def sanitize(results: list[CheckResult]) -> list[dict]:
    """The ONLY view builders get: no check source, no expected values."""
    return [{"check": r.id, "category": r.category, "passed": r.passed} for r in results]


def assert_isolated(checks_dir: str, builder_dir: str):
    from pathlib import Path
    a, b = Path(checks_dir).resolve(), Path(builder_dir).resolve()
    if a == b or a in b.parents or b in a.parents:
        raise RuntimeError("checks directory overlaps builder workspace")
