"""Versioned mold. Every requirement needs evidence (discovery Q&A ref) or an explicit Default."""
import json
from dataclasses import asdict, dataclass, field


@dataclass(frozen=True)
class Default:
    value: str
    reason: str
    risk: str
    confirmation_required: bool


@dataclass(frozen=True)
class Requirement:
    id: str
    text: str
    kind: str                       # business_rule|approval|security|...
    evidence: tuple[str, ...] = ()  # conversation refs, e.g. "qa:12"
    default: Default | None = None
    decision_reason: str = ""
    supersedes: tuple[str, ...] = ()  # ids of earlier requirements this one replaces (change orders)
    unknown: bool = False             # a topic discovery never explored: explicitly UNKNOWN, never a passing default


@dataclass(frozen=True)
class Mold:
    product_id: str
    version: int
    requirements: tuple[Requirement, ...]
    change_note: str = ""
    parent_version: int | None = None

    def validate(self) -> list[str]:
        errs = []
        for r in self.requirements:
            if not r.evidence and r.default is None and not r.unknown:
                errs.append(f"{r.id}: no evidence and not marked default")
            if r.unknown and (r.evidence or r.default is not None):
                errs.append(f"{r.id}: an unknown requirement must carry neither evidence nor a default")
            if r.default and not (r.default.reason and r.default.risk):
                errs.append(f"{r.id}: default lacks reason/risk")
        return errs

    def next_version(self, requirements, note: str) -> "Mold":
        """A change order yields a NEW version; the old one is never mutated."""
        return Mold(self.product_id, self.version + 1, tuple(requirements), note, self.version)

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, indent=1)

    @classmethod
    def from_json(cls, text: str) -> "Mold":
        d = json.loads(text)
        reqs = tuple(Requirement(**{**r, "evidence": tuple(r["evidence"]), "supersedes": tuple(r.get("supersedes", ())),
                                    "default": Default(**r["default"]) if r.get("default") else None}) for r in d["requirements"])
        return cls(d["product_id"], d["version"], reqs, d.get("change_note", ""), d.get("parent_version"))

    def active_requirements(self) -> tuple[Requirement, ...]:
        gone = {i for r in self.requirements for i in r.supersedes}
        return tuple(r for r in self.requirements if r.id not in gone)
