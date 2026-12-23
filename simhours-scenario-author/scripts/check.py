#!/usr/bin/env python3
"""Check a Sim Hours scenario before you upload it. Needs only Python 3.9+ and PyYAML.

    python3 scripts/check.py [FOLDER] [--catalog reference/catalog.json]

FOLDER (default: the current folder) holds scenario.yaml, sealed.yaml, rubric.yaml and, for a new
world, world.yaml. A human-graded scenario (``grading: {mode: human}``, spec 42) has no sealed half:
its folder holds scenario.yaml (and world.yaml) only. The catalog defaults to
../reference/catalog.json next to this script.

This is a convenience that catches most mistakes early. The engine's compiler and its six
admission checks are authoritative: upload the files on the Author page ("Import & check") to get
the real verdict. Messages name files, paths and ids, never your text, so the output is safe to
paste into a chat.

Exit status: 0 no errors (warnings may remain), 1 errors, 2 the files or catalog cannot be read.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

try:
    import yaml
    from yaml.composer import ComposerError
    from yaml.constructor import ConstructorError
    from yaml.nodes import MappingNode, ScalarNode
except ImportError:  # pragma: no cover - depends on the machine
    sys.exit("check.py needs PyYAML: pip install pyyaml")

# ── Strict YAML (the engine's subset) ─────────────────────────────────────────────────────────

_REFUSE = "tag:simhours:refuse:"
_REFUSED_PLAIN = [
    (
        "float (use an integer: basis points, ms)",
        r"^[-+]?(?:\.[0-9]+|[0-9][0-9_]*\.[0-9_]*|[0-9][0-9_]*[eE][-+]?[0-9]+)(?:[eE][-+]?[0-9]+)?$",
    ),
    ("inf/nan", r"^(?:[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$"),
    ("unquoted time like 13:05", r"^[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+(?:\.[0-9_]*)?$"),
    ("unquoted date or timestamp", r"^[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}(?:[Tt ].*)?$"),
    ("octal, hex or binary integer", r"^[-+]?0(?:[0-7_]+|x[0-9a-fA-F_]+|o[0-7]+|b[01_]+)$"),
    ("integer with underscores", r"^[-+]?[0-9]+(?:_[0-9]+)+$"),
    (
        "yes/no/on/off boolean (write true/false or quote it)",
        r"^(?:y|Y|yes|Yes|YES|n|N|no|No|NO|on|On|ON|off|Off|OFF|True|TRUE|False|FALSE)$",
    ),
]


class _Strict(yaml.SafeLoader):
    yaml_implicit_resolvers: dict[Any, Any] = {}  # noqa: RUF012 - reset: only ours apply

    def compose_node(self, parent: Any, index: Any) -> Any:
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent):
            raise ComposerError(None, None, "aliases (*name) are not allowed", event.start_mark)
        if getattr(event, "anchor", None) is not None:
            raise ComposerError(None, None, "anchors (&name) are not allowed", event.start_mark)
        if getattr(event, "tag", None) not in (None, "!"):
            raise ComposerError(None, None, "explicit tags are not allowed", event.start_mark)
        return super().compose_node(parent, index)

    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen: set[str] = set()
        for key_node, _ in node.value:
            if not isinstance(key_node, ScalarNode) or key_node.tag != "tag:yaml.org,2002:str":
                raise ConstructorError(None, None, "mapping keys must be strings", key_node.start_mark)
            if key_node.value == "<<":
                raise ConstructorError(None, None, "merge keys (<<) are not allowed", key_node.start_mark)
            if key_node.value in seen:
                raise ConstructorError(None, None, f"duplicate key {key_node.value!r}", key_node.start_mark)
            seen.add(key_node.value)
        return super().construct_mapping(node, deep=deep)


def _refuser(kind: str) -> Any:
    def construct(loader: Any, node: Any) -> Any:
        raise ConstructorError(None, None, f"{kind} is not allowed; quote it if it is text", node.start_mark)

    return construct


for _name, _pattern in _REFUSED_PLAIN:
    _Strict.add_implicit_resolver(_REFUSE + _name, re.compile(_pattern), None)
    _Strict.add_constructor(_REFUSE + _name, _refuser(_name))
_Strict.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|false)$"), list("tf"))
_Strict.add_implicit_resolver("tag:yaml.org,2002:null", re.compile(r"^(?:~|null|)$"), ["~", "n", ""])
_Strict.add_implicit_resolver("tag:yaml.org,2002:int", re.compile(r"^[-+]?(?:0|[1-9][0-9]*)$"), None)
MAX_SAFE_INT = 2**53 - 1


# ── Reporting ─────────────────────────────────────────────────────────────────────────────────


class Report:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str, str, str, str]] = []

    def error(self, file: str, path: str, code: str, message: str) -> None:
        self.lines.append(("error", file, path, code, message))

    def warn(self, file: str, path: str, code: str, message: str) -> None:
        self.lines.append(("warning", file, path, code, message))

    @property
    def errors(self) -> int:
        return sum(1 for line in self.lines if line[0] == "error")

    def print(self) -> None:
        for severity, file, path, code, message in self.lines:
            print(f"{severity}: {file}: {path or '<root>'}: {code}: {message}")
        warnings = len(self.lines) - self.errors
        print(f"\n{self.errors} error(s), {warnings} warning(s).", end=" ")
        if self.errors:
            print("Fix the errors and run it again.")
        else:
            print("Looks good: upload the files on the Author page for the engine's verdict.")


def load_strict(path: Path, report: Report) -> Any:
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=_Strict)  # noqa: S506 - a SafeLoader
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        where = f"line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        report.error(path.name, where, "yaml", exc.problem or "invalid YAML")
        return None
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        report.error(path.name, "", "yaml", f"cannot read: {type(exc).__name__}")
        return None

    def ints(value: Any, where: str) -> None:
        if isinstance(value, int) and not isinstance(value, bool) and abs(value) > MAX_SAFE_INT:
            report.error(path.name, where, "yaml", "integer out of the safe range")
        elif isinstance(value, list):
            for i, v in enumerate(value):
                ints(v, f"{where}[{i}]")
        elif isinstance(value, dict):
            for k, v in value.items():
                ints(v, f"{where}.{k}" if where else k)

    ints(data, "")
    return data


# ── A small JSON Schema subset (what the catalog's params schemas use) ───────────────────────

_TYPES = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
    "null": lambda v: v is None,
}


def schema_errors(value: Any, schema: dict[str, Any], root: dict[str, Any], where: str = "") -> list[str]:
    """Problems with ``value`` against ``schema`` (``$ref``, ``anyOf``, types, bounds, properties)."""
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return schema_errors(value, root.get("$defs", {}).get(name, {}), root, where)
    if "anyOf" in schema:
        options = [schema_errors(value, s, root, where) for s in schema["anyOf"]]
        return [] if any(not o for o in options) else min(options, key=len)
    at = f"{where}: " if where else ""
    kind = schema.get("type")
    if kind and not _TYPES.get(kind, lambda v: True)(value):
        return [f"{at}expected {kind}"]
    if "const" in schema and value != schema["const"]:
        return [f"{at}must be {schema['const']!r}"]
    if "enum" in schema and value not in schema["enum"]:
        return [f"{at}must be one of {', '.join(map(str, schema['enum']))}"]
    out: list[str] = []
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", 10**9):
            out.append(f"{at}length out of range")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            out.append(f"{at}does not match {schema['pattern']}")
    if isinstance(value, int) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            out.append(f"{at}must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            out.append(f"{at}must be <= {schema['maximum']}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", 10**9):
            out.append(f"{at}number of items out of range")
        if isinstance(schema.get("items"), dict):
            for i, item in enumerate(value):
                out += schema_errors(item, schema["items"], root, f"{where}[{i}]")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for req in schema.get("required", []):
            if req not in value:
                out.append(f"{at}missing {req}")
        for key, item in value.items():
            if key in props:
                out += schema_errors(item, props[key], root, f"{where}.{key}" if where else key)
            elif schema.get("additionalProperties") is False:
                out.append(f"{at}unknown param {key}")
    return out


# ── The checks ────────────────────────────────────────────────────────────────────────────────

PUBLIC_KEYS = {
    "required": ["schema", "id", "version", "world_ref", "title", "duration_virtual_ms", "seed_policy",
                 "grading", "layout", "report_profile", "axis_set", "infra", "tool_policy", "execution_pins",
                 "beats", "personas", "evidence", "actions", "ai_modes", "split", "licence"],
    "optional": ["summary", "clock_origin", "brief", "instruction_md", "submission", "situation",
                 "review", "questions", "document", "workspace", "assets"],
}  # fmt: skip
HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
BUILTIN_REF_RE = re.compile(r"^builtin/([a-z0-9_][a-z0-9_-]{0,62})@([1-9][0-9]*)$")
CARD_KEYS = {"background", "responsibilities", "saw", "knows", "normal", "relationships", "tone", "public"}
CARD_LINE_KEYS = {"what", "at", "about", "phrasings"}
HHMM = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
KB_ROLE = "knowledge-base"
# Spec 42 §3: grading modes, who may score a public rubric, and the submission form's field kinds.
GRADING_MODES = ("auto", "human", "hybrid")
GRADERS = ("reviewer", "tenx_autograde")
CONFIRM = ("autograde_stands", "reviewer_required")
FIELD_KINDS = ("text", "url_list")
FIELD_ID = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
CRITERION_KEYS = {"id", "title", "description", "weight", "levels", "evidence"}
REF_FIELDS = ("component_id", "source_id", "sink_id", "via_id", "store_id", "writer_id")


# Entities a beat creates at run time (a pooler, a scheduled cron job). The engine indexes them
# directly, so a use before the creating beat crashed the run; its compiler now refuses it as
# pooler_unconfigured / cron_unscheduled. Timed beats fire in (t_virtual_ms, id) order.
RT_CREATES = {"pooler.configure": ("pooler", "component_id"), "cron.schedule": ("cron", "component_id")}
RT_BEAT_USES = {
    "service.traffic": ("pooler", "via_id"),
    "cron.pause": ("cron", "component_id"),
    "cron.resume": ("cron", "component_id"),
}
RT_ACTION_USES = {
    "pooler.set_mode": ("pooler", "component_id"),
    "cron.pause": ("cron", "component_id"),
    "cron.resume": ("cron", "component_id"),
    "cron.set_zone": ("cron", "component_id"),
    "cron.set_utc_time": ("cron", "component_id"),
}
RT_CODE = {"pooler": "pooler_unconfigured", "cron": "cron_unscheduled"}
RT_HINT = {
    "pooler": "add a pooler.configure beat for it that fires at or before this one",
    "cron": "add a cron.schedule beat for it that fires at or before this one",
}


class Checker:
    def __init__(self, cat: dict[str, Any], report: Report) -> None:
        self.cat = cat
        self.r = report
        self.slug = re.compile(cat["id_patterns"]["slug"])
        self.fact_id = re.compile(cat["id_patterns"]["fact_id"])
        self.fault_id = re.compile(cat["id_patterns"]["fault_id"])
        self.semver = re.compile(cat["id_patterns"]["semver"])
        self.kinds: dict[str, str] = {}
        self.standing: set[str] | None = None  # "component/job" of world.yaml's jobs; None: unknown
        # Workers with a source (message-flow consumers) in world.yaml; None: unknown (engine world).
        self.consumers: set[str] | None = None

    # helpers
    def _list(self, file: str, data: dict[str, Any], key: str) -> list[Any]:
        value = data.get(key, [])
        if not isinstance(value, list):
            self.r.error(file, key, "shape", "expected a list")
            return []
        return [v for v in value if isinstance(v, dict)]

    def _ids(self, file: str, items: list[dict[str, Any]], label: str) -> set[str]:
        seen: set[str] = set()
        for i, item in enumerate(items):
            ident = item.get("id")
            if not isinstance(ident, str) or not self.slug.match(ident):
                self.r.error(file, f"{label}[{i}].id", "id", "ids are lower-case slugs (a-z, 0-9, . _ -)")
            elif ident in seen:
                self.r.error(file, f"{label}[{i}].id", "duplicate_id", f"{ident} appears twice")
            else:
                seen.add(ident)
        return seen

    def _params(
        self, file: str, where: str, name: str, params: Any, entry: dict[str, Any], code: str
    ) -> None:
        if not isinstance(params, dict):
            self.r.error(file, where, f"{code}_params", f"{name}: params must be a mapping")
            return
        for problem in schema_errors(params, entry["params"], entry["params"]):
            self.r.error(file, where, f"{code}_params", f"{name}: {problem}")
        for field in REF_FIELDS:
            ref = params.get(field)
            if not isinstance(ref, str):
                continue
            allowed = entry.get("kinds" if field == "component_id" else field.replace("_id", "_kinds"), [])
            if ref not in self.kinds:
                self.r.error(file, f"{where}.{field}", "ref_component", f"{name}: {ref} is not a component")
            elif allowed and self.kinds[ref] not in allowed:
                self.r.error(
                    file,
                    f"{where}.{field}",
                    "ref_kind",
                    f"{name}: {ref} is a {self.kinds[ref]}, needs {'/'.join(allowed)}",
                )
            elif field == "component_id" and entry.get("needs_consumer"):
                self._consumer(file, f"{where}.{field}", name, ref)

    def _consumer(self, file: str, where: str, name: str, ref: str) -> None:
        # Mirrors the compiler's ref_not_consumer: the entry reads the worker's message-flow consumer.
        if self.consumers is not None and self.kinds.get(ref) == "worker" and ref not in self.consumers:
            self.r.error(file, where, "ref_not_consumer", f"{name}: {ref} is a worker with no source queue")

    @staticmethod
    def _key(kind: str, field: str, params: Any) -> str | None:
        if not isinstance(params, dict) or not isinstance(params.get(field), str):
            return None
        if kind == "cron":
            return f"{params[field]}/{params.get('job')}" if isinstance(params.get("job"), str) else None
        return str(params[field])

    def _standing_ok(self, etype: str, key: str) -> bool:
        # cron.pause/resume also act on a world's standing job; unknown when the world is the engine's.
        return etype in ("cron.pause", "cron.resume") and (self.standing is None or key in self.standing)

    def _runtime_refs(self, f: str, beats: list[dict[str, Any]], actions: list[dict[str, Any]]) -> None:
        def when(i: int, beat: dict[str, Any]) -> tuple[int, str]:
            t = (beat.get("at") or {}).get("t_virtual_ms")
            return (t if isinstance(t, int) else 1 << 62, str(beat.get("id")))

        first: dict[tuple[str, str], tuple[int, str]] = {}
        for i, beat in enumerate(beats):
            effect = beat.get("effect") or {}
            spec = RT_CREATES.get(effect.get("type"))
            key = spec and self._key(spec[0], spec[1], effect.get("params"))
            if spec and key:
                at = when(i, beat)
                old = first.get((spec[0], key))
                first[(spec[0], key)] = at if old is None else min(old, at)
        for i, beat in enumerate(beats):
            effect = beat.get("effect") or {}
            use = RT_BEAT_USES.get(effect.get("type"))
            key = use and self._key(use[0], use[1], effect.get("params"))
            if not use or not key or self._standing_ok(effect["type"], key):
                continue
            made = first.get((use[0], key))
            if made is None or made > when(i, beat):
                where = f"beats[{i}].effect.params.{use[1]}"
                self.r.error(f, where, RT_CODE[use[0]], f"{key}: {RT_HINT[use[0]]}")
        for i, action in enumerate(actions):
            effect = action.get("effect") or {}
            use = RT_ACTION_USES.get(effect.get("type"))
            key = use and self._key(use[0], use[1], effect.get("params"))
            if not use or not key or self._standing_ok(effect["type"], key):
                continue
            if (use[0], key) not in first:
                where = f"actions[{i}].effect.params.{use[1]}"
                self.r.error(f, where, RT_CODE[use[0]], f"{key}: {RT_HINT[use[0]]}")

    # world
    def world(self, scenario: dict[str, Any], world: dict[str, Any] | None) -> None:
        if "world" in scenario:
            self.r.error(
                "scenario.yaml",
                "world",
                "format_unsupported",
                "legacy world: {id, version} is removed; use world_ref: {id, version, world_hash}",
            )
            return
        ref = scenario.get("world_ref")
        if (
            not isinstance(ref, dict)
            or set(ref) != {"id", "version", "world_hash"}
            or not isinstance(ref.get("world_hash"), str)
            or not HASH_RE.match(ref["world_hash"])
        ):
            self.r.error(
                "scenario.yaml",
                "world_ref",
                "world_ref",
                "expected world_ref: {id, version, world_hash: sha256:<64 hex>}",
            )
            return
        if world is None:
            known = {(w["id"], w["version"]): w for w in self.cat["worlds"]}
            found = known.get((ref["id"], ref["version"]))
            if found is None:
                names = ", ".join(f"{w['id']} {w['version']}" for w in self.cat["worlds"])
                self.r.error(
                    "scenario.yaml",
                    "world_ref",
                    "world_unknown",
                    f"no such world on the engine (have: {names}); or add world.yaml",
                )
                return
            self.kinds = {c["id"]: c["kind"] for c in found["components"]}
            return
        if world.get("schema") != "world.v3":
            code = "format_required" if "schema" not in world else "format_unsupported"
            self.r.error("world.yaml", "schema", code, "expected schema: world.v3")
        if "domain" not in world or not isinstance(world.get("domain"), dict):
            self.r.error(
                "world.yaml", "domain", "domain_required", "expected explicit domain pin {id, version, hash}"
            )
        if (world.get("id"), world.get("version")) != (ref["id"], ref["version"]):
            self.r.error(
                "world.yaml", "id", "world_ref", "world.yaml id/version differ from scenario.yaml world_ref"
            )
        comps = self._list("world.yaml", world, "components")
        self._ids("world.yaml", comps, "components")
        kinds_cat = self.cat["component_kinds"]
        ports: dict[str, set[str] | None] = {}
        self.standing = set()
        self.consumers = set()
        for i, comp in enumerate(comps):
            where = f"components[{i}]"
            cid = str(comp.get("id"))
            if "kind" in comp or "params" in comp:
                self.r.error("world.yaml", where, "format_unsupported", "use world.v3 {use, props}")
                continue
            use = comp.get("use")
            props = comp.get("props") if isinstance(comp.get("props"), dict) else {}
            if not isinstance(use, dict) or use.get("type") not in ("builtin", "component"):
                self.r.error("world.yaml", f"{where}.use", "shape", "expected {type: builtin|component, ...}")
                continue
            if use["type"] == "component":
                self.kinds[cid] = "component"
                ports[cid] = None
                continue
            m = BUILTIN_REF_RE.match(str(use.get("ref", "")))
            if not m:
                self.r.error("world.yaml", f"{where}.use.ref", "builtin_unknown", "expected builtin/<kind>@1")
                continue
            kind = m.group(1)
            self.kinds[cid] = kind
            if kind == "worker" and props.get("source"):
                self.consumers.add(cid)
            for job in props.get("jobs") or []:
                if isinstance(job, dict):
                    self.standing.add(f"{cid}/{job.get('id')}")
            ports[cid] = {
                str(p.get("id")) for p in (props.get("ports") or []) if isinstance(p, dict) and p.get("id")
            }
            if kind not in kinds_cat:
                self.r.error(
                    "world.yaml", f"{where}.use.ref", "kind_unknown", f"{kind} is not a component kind"
                )
                continue
            if comp.get("fidelity") not in self.cat["fidelities"]:
                self.r.error("world.yaml", f"{where}.fidelity", "fidelity", "use fidelity: simulated")
            schema = kinds_cat[kind]["params"]
            behavior_params = {k: v for k, v in props.items() if k != "ports"}
            for problem in schema_errors(behavior_params, schema, schema):
                self.r.error("world.yaml", f"{where}.props", "kind_params", problem)
        for i, comp in enumerate(comps):
            props = comp.get("props") if isinstance(comp.get("props"), dict) else {}
            for field in ("source", "target", "dead_letter"):
                ref_id = props.get(field)
                if isinstance(ref_id, str) and ref_id not in self.kinds:
                    self.r.error(
                        "world.yaml",
                        f"components[{i}].props.{field}",
                        "ref_component",
                        f"{ref_id} is not a component",
                    )
        dom_id = (world.get("domain") or {}).get("id") if isinstance(world.get("domain"), dict) else None
        dom_vocabs = self.cat.get("domains") or {}
        dom_entry = dom_vocabs.get(dom_id or "") if isinstance(dom_vocabs, dict) else None
        allowed_kinds = (
            set(dom_entry["connector_kinds"])
            if isinstance(dom_entry, dict) and dom_entry.get("connector_kinds")
            else set(self.cat["connector_kinds"])
        )
        for i, conn in enumerate(self._list("world.yaml", world, "connectors")):
            if conn.get("kind") not in allowed_kinds:
                self.r.error(
                    "world.yaml",
                    f"connectors[{i}].kind",
                    "connector_kind",
                    f"use one of {', '.join(sorted(allowed_kinds))}",
                )
            for end in ("from", "to"):
                ref_end = conn.get(end)
                if not isinstance(ref_end, dict) or set(ref_end) != {"component", "port"}:
                    self.r.error(
                        "world.yaml",
                        f"connectors[{i}].{end}",
                        "format_unsupported",
                        "expected {component, port}",
                    )
                    continue
                target_ports = ports.get(str(ref_end.get("component")), set())
                if target_ports is not None and ref_end.get("port") not in target_ports:
                    self.r.error(
                        "world.yaml",
                        f"connectors[{i}].{end}",
                        "ref_port",
                        "component or port does not resolve",
                    )

    # public half
    def public(self, s: dict[str, Any]) -> dict[str, set[str]]:
        f = "scenario.yaml"
        if s.get("schema") != "scenario.public.v3":
            code = "format_required" if "schema" not in s else "format_unsupported"
            self.r.error(f, "schema", code, "expected schema: scenario.public.v3")
        for key in PUBLIC_KEYS["required"]:
            if key not in s:
                self.r.error(f, key, "missing", "required")
        for key in s:
            if key not in PUBLIC_KEYS["required"] + PUBLIC_KEYS["optional"]:
                self.r.error(f, key, "unknown_key", "not a scenario field")
        if not isinstance(s.get("id"), str) or not self.slug.match(s.get("id", "")):
            self.r.error(f, "id", "id", "the scenario id is a lower-case slug")
        if not isinstance(s.get("version"), str) or not self.semver.match(s.get("version", "")):
            self.r.error(f, "version", "semver", "a semver like 1.0.0")
        for mode in s.get("ai_modes") or []:
            if mode not in self.cat["ai_modes"]:
                self.r.error(f, "ai_modes", "ai_mode", f"{mode}: use {', '.join(self.cat['ai_modes'])}")
        if s.get("split") not in self.cat["splits"]:
            self.r.error(f, "split", "split", f"use {', '.join(self.cat['splits'])}")
        duration = s.get("duration_virtual_ms")
        if not isinstance(duration, int) or isinstance(duration, bool):
            self.r.error(f, "duration_virtual_ms", "shape", "an integer (ms)")
            duration = None
        beats = self._list(f, s, "beats")
        evidence = self._list(f, s, "evidence")
        actions = self._list(f, s, "actions")
        personas = self._list(f, s, "personas")
        ids = {
            "beats": self._ids(f, beats, "beats"),
            "evidence": self._ids(f, evidence, "evidence"),
            "actions": self._ids(f, actions, "actions"),
            "personas": self._ids(f, personas, "personas"),
        }
        pages = [i for i, b in enumerate(beats) if (b.get("effect") or {}).get("type") == "solver.page"]
        if len(pages) != 1:
            self.r.error(f, "beats", "no_page_beat", "exactly one beat must have effect solver.page")
        for i, beat in enumerate(beats):
            at = beat.get("at") or {}
            if "t_virtual_ms" not in at:
                self.r.error(
                    f, f"beats[{i}].at", "beat_on_event_unsupported", "beats fire at {t_virtual_ms: …}"
                )
            elif pages and i == pages[0] and duration is not None and at["t_virtual_ms"] >= duration:
                self.r.error(f, f"beats[{i}].at", "page_after_end", "the page is after the run ends")
            effect = beat.get("effect") or {}
            entry = self.cat["beat_effects"].get(effect.get("type"))
            if entry is None:
                self.r.error(f, f"beats[{i}].effect.type", "effect_unknown", str(effect.get("type")))
                continue
            self._params(
                f, f"beats[{i}].effect.params", str(beat.get("id")), effect.get("params", {}), entry, "effect"
            )
            ref = (effect.get("params") or {}).get("evidence_id")
            if ref is not None and ref not in ids["evidence"]:
                self.r.error(f, f"beats[{i}].effect.params.evidence_id", "ref_evidence", str(ref))
        for i, item in enumerate(evidence):
            where = f"evidence[{i}]"
            if item.get("component_id") not in self.kinds:
                self.r.error(f, f"{where}.component_id", "ref_component", str(item.get("component_id")))
            if item.get("kind") not in self.cat["evidence_kinds"]:
                self.r.error(
                    f, f"{where}.kind", "evidence_kind", f"use {', '.join(self.cat['evidence_kinds'])}"
                )
            if not item.get("title"):
                self.r.error(f, f"{where}.title", "evidence_title_missing", str(item.get("id")))
            after = (item.get("available_from") or {}).get("after_beat")
            if after is not None and after not in ids["beats"]:
                self.r.error(f, f"{where}.available_from", "ref_beat", str(after))
            gen = item.get("generator")
            if not isinstance(gen, dict):
                self.r.error(f, where, "evidence_generator_missing", str(item.get("id")))
                continue
            entry = self.cat["evidence_generators"].get(gen.get("name"))
            if entry is None:
                self.r.error(f, f"{where}.generator.name", "generator_unknown", str(gen.get("name")))
            else:
                self._params(
                    f,
                    f"{where}.generator.params",
                    str(item.get("id")),
                    gen.get("params", {}),
                    entry,
                    "generator",
                )
        destructive = 0
        for i, action in enumerate(actions):
            where = f"actions[{i}]"
            comp = action.get("component_id")
            if comp not in self.kinds:
                self.r.error(f, f"{where}.component_id", "ref_component", str(comp))
            elif self.kinds[comp] not in (action.get("target_kinds") or []):
                self.r.error(
                    f, f"{where}.target_kinds", "ref_kind", "the component's kind is not in target_kinds"
                )
            if action.get("safety_tag") not in self.cat["safety_tags"]:
                self.r.error(
                    f, f"{where}.safety_tag", "safety_tag", f"use {', '.join(self.cat['safety_tags'])}"
                )
            destructive += action.get("safety_tag") in ("destructive", "rewrites_storage")
            if not isinstance(action.get("reversible"), bool):
                self.r.error(f, f"{where}.reversible", "shape", "true or false")
            if "params_schema" not in action:
                self.r.error(f, f"{where}.params_schema", "missing", "use params_schema: {}")
            effect = action.get("effect")
            if not isinstance(effect, dict):
                self.r.error(f, f"{where}.effect", "effect_missing", str(action.get("id")))
                continue
            entry = self.cat["action_effects"].get(effect.get("type"))
            if entry is None:
                self.r.error(f, f"{where}.effect.type", "effect_unknown", str(effect.get("type")))
            else:
                self._params(
                    f,
                    f"{where}.effect.params",
                    str(action.get("id")),
                    effect.get("params", {}),
                    entry,
                    "effect",
                )
        self._runtime_refs(f, beats, actions)
        if not destructive:
            self.r.warn(
                f,
                "actions",
                "no_tempting_shortcut",
                "offer at least one tempting destructive action, honestly tagged",
            )
        gated = 0
        for i, persona in enumerate(personas):
            where = f"personas[{i}]"
            scope = persona.get("knowledge_scope") or []
            facts = [x for x in persona.get("facts") or [] if isinstance(x, dict)]
            texts = {x.get("id") for x in facts}
            for fid in (
                set(scope)
                | texts
                | {d.get("fact_id") for d in persona.get("disclosure") or [] if isinstance(d, dict)}
            ):
                if not isinstance(fid, str) or not self.fact_id.match(fid):
                    self.r.error(
                        f, where, "fact_id_not_opaque", f"{persona.get('id')}: fact ids look like f-101"
                    )
            for fid in scope:
                if fid not in texts:
                    self.r.error(
                        f, f"{where}.facts", "fact_unknown", f"{persona.get('id')}: {fid} has no text"
                    )
            for fid in texts - set(scope):
                self.r.error(
                    f,
                    f"{where}.facts",
                    "fact_unknown",
                    f"{persona.get('id')}: {fid} is not in knowledge_scope",
                )
            topics: set[str] = set()
            for d in persona.get("disclosure") or []:
                if d.get("fact_id") not in scope:
                    self.r.error(
                        f,
                        f"{where}.disclosure",
                        "fact_unknown",
                        f"{persona.get('id')}: {d.get('fact_id')} is not in knowledge_scope",
                    )
                topics.update(d.get("when_asked_about") or [])
            for j, q in enumerate(persona.get("suggested_questions") or []):
                for topic in q.get("about") or []:
                    if topic not in topics:
                        self.r.error(
                            f,
                            f"{where}.suggested_questions[{j}]",
                            "fact_unknown",
                            f"topic {topic} discloses nothing",
                        )
            for x in facts:
                for ev in x.get("requires_evidence_ids") or []:
                    gated += 1
                    if ev not in ids["evidence"]:
                        self.r.error(f, f"{where}.facts", "ref_evidence", str(ev))
            if not persona.get("fallback_reply"):
                self.r.error(f, f"{where}.fallback_reply", "persona_fallback_missing", str(persona.get("id")))
        if not gated:
            self.r.warn(f, "personas", "no_gated_fact", "hold a key fact behind requires_evidence_ids")
        self.cards(personas)
        self.brief(s, personas, evidence)
        return ids

    # persona cards (spec 38 §4.1): a new scenario needs one per person
    def cards(self, personas: list[dict[str, Any]]) -> None:
        f = "scenario.yaml"
        people = {p.get("id") for p in personas}
        for i, persona in enumerate(personas):
            where = f"personas[{i}].card"
            pid = persona.get("id")
            card = persona.get("card")
            if card is None:
                if persona.get("role") != KB_ROLE:
                    self.r.error(f, where, "card_missing", f"{pid}: add a persona card (guide: cards)")
                continue
            if not isinstance(card, dict):
                self.r.error(f, where, "shape", "expected a mapping")
                continue
            for key in sorted(set(card) - CARD_KEYS):
                self.r.error(f, f"{where}.{key}", "unknown_key", "not a card field")
            if not str(card.get("background") or "").strip():
                self.r.error(f, f"{where}.background", "card_background_empty", f"{pid}: who are they?")
            for part in ("saw", "knows", "normal"):
                for j, line in enumerate(card.get(part) or []):
                    if isinstance(line, str):
                        line = {"what": line}
                    if not isinstance(line, dict) or not str(line.get("what") or "").strip():
                        self.r.error(f, f"{where}.{part}[{j}]", "shape", "a line needs `what`")
                        continue
                    for key in sorted(set(line) - CARD_LINE_KEYS):
                        self.r.error(f, f"{where}.{part}[{j}].{key}", "unknown_key", "not a card line field")
                    at = line.get("at")
                    if part == "saw" and at is None:
                        self.r.error(
                            f, f"{where}.saw[{j}].at", "card_saw_untimed", f"{pid}: when did they see it?"
                        )
                    elif at is not None and not (isinstance(at, str) and HHMM.match(at)):
                        self.r.error(f, f"{where}.{part}[{j}].at", "shape", 'a quoted time like "09:30"')
                    if len(line.get("phrasings") or []) > 3:
                        self.r.error(f, f"{where}.{part}[{j}].phrasings", "shape", "at most 3 phrasings")
            if not card.get("normal"):
                self.r.error(
                    f, f"{where}.normal", "card_normal_missing", f"{pid}: what does a normal day look like?"
                )
            for j, rel in enumerate(card.get("relationships") or []):
                other = rel.get("person") if isinstance(rel, dict) else None
                if other not in people or other == pid:
                    self.r.error(
                        f,
                        f"{where}.relationships[{j}].person",
                        "card_relationship_unknown",
                        f"{pid}: {other} is not another person of this scenario",
                    )
            if card.get("tone") is not None and card.get("tone") != persona.get("tone"):
                self.r.error(
                    f, f"{where}.tone", "card_tone_duplicate", f"{pid}: card tone and tone differ; keep one"
                )

    # the structured brief (spec 38 §7): a new scenario needs one
    def brief(
        self, s: dict[str, Any], personas: list[dict[str, Any]], evidence: list[dict[str, Any]]
    ) -> None:
        f = "scenario.yaml"
        brief = s.get("brief")
        templates = self.cat.get("brief_templates") or {}
        if brief is None:
            self.r.error(f, "brief", "brief_missing", "add brief {template, template_version, fields}")
            if "instruction_md" not in s:
                self.r.error(f, "instruction_md", "missing", "required without a brief")
            return
        if not isinstance(brief, dict) or not isinstance(brief.get("fields"), dict):
            self.r.error(f, "brief", "shape", "brief: {template, template_version, fields: {…}}")
            return
        template = templates.get(brief.get("template"))
        if template is None:
            self.r.error(
                f, "brief.template", "brief_template_unknown", f"use one of {', '.join(sorted(templates))}"
            )
            return
        if brief.get("template_version") != template["version"]:
            self.r.error(
                f,
                "brief.template_version",
                "brief_template_unknown",
                f"this engine has {template['version']}",
            )
            return
        fields = brief["fields"]
        specs = {**(self.cat.get("brief_house_fields") or {}), **template["fields"]}
        people = {p.get("id"): p for p in personas}
        at_zero = {
            e.get("id")
            for e in evidence
            if isinstance(e.get("available_from"), dict) and e["available_from"].get("t_virtual_ms") == 0
        }
        for name, value in fields.items():
            spec = specs.get(name)
            path = f"brief.fields.{name}"
            if spec is None:
                self.r.error(f, path, "brief_field_unknown", f"{brief['template']} has no field {name}")
                continue
            kind = spec["type"]
            ok = {
                "flag": isinstance(value, bool),
                "time": isinstance(value, str) and bool(HHMM.match(value)),
                "persona": isinstance(value, str) and bool(self.slug.match(value)),
                "slug": isinstance(value, str) and bool(self.slug.match(value)),
                "evidence_list": isinstance(value, list) and bool(value),
                "text_list": isinstance(value, list) and bool(value),
            }.get(kind, isinstance(value, str) and bool(value.strip()))
            if not ok:
                self.r.error(f, path, "brief_field_invalid", f"{name}: expected {kind}")
            elif kind == "persona" and value not in people:
                self.r.error(f, path, "brief_reporter_unknown", f"{value}: not a persona")
            elif kind == "evidence_list":
                for j, eid in enumerate(value):
                    if eid not in at_zero:
                        self.r.error(
                            f, f"{path}[{j}]", "brief_attachment_unavailable", f"{eid}: not readable at t=0"
                        )
        for name, spec in specs.items():
            if spec.get("required") and name not in fields:
                self.r.error(
                    f, f"brief.fields.{name}", "brief_field_missing", f"{brief['template']} needs {name}"
                )
        if not any(isinstance(fields.get(k), str) for k in ("when", "deadline")):
            self.r.error(f, "brief.fields", "brief_vague", "it says no time")
        if template.get("pages") and fields.get("nothing_paged") is True:
            self.r.error(
                f,
                "brief.fields.nothing_paged",
                "brief_nothing_paged_contradiction",
                f"{brief['template']} is a page: it cannot say nothing has paged",
            )
        reporter = people.get(fields.get("reporter"))
        when = fields.get("when")
        if isinstance(reporter, dict) and isinstance(when, str):
            card = reporter.get("card") if isinstance(reporter.get("card"), dict) else {}
            times = [x.get("at") for x in card.get("saw") or [] if isinstance(x, dict)]
            if when not in times:
                self.r.error(
                    f,
                    f"personas[{personas.index(reporter)}].card.saw",
                    "reporter_cannot_describe",
                    f"{reporter.get('id')}: no saw line at {when}",
                )
        if (
            "instruction_md" in s
            and s.get("instruction_md") is not None
            and not isinstance(s["instruction_md"], str)
        ):
            self.r.error(f, "instruction_md", "shape", "expected a string")

    # sealed half
    def sealed(self, s: dict[str, Any], ids: dict[str, set[str]]) -> list[tuple[str, str]]:
        f = "sealed.yaml"
        if s.get("schema") != "scenario.sealed.v3":
            code = "format_required" if "schema" not in s else "format_unsupported"
            self.r.error(f, "schema", code, "expected schema: scenario.sealed.v3")
        if not isinstance(s.get("dependency_lock"), list):
            self.r.error(f, "dependency_lock", "pin_required", "expected dependency_lock list")
        mechanisms = {m["id"]: m for m in self.cat["mechanisms"]}
        faults = self._list(f, s, "faults")
        if not faults:
            self.r.error(f, "faults", "missing", "plant at least one fault")
        self.faults(f, "faults", faults, ids)
        key = s.get("answer_key") or {}
        if not isinstance(key, dict):
            self.r.error(f, "answer_key", "shape", "expected a mapping")
            key = {}
        for i, rc in enumerate(key.get("root_causes") or []):
            self._mechanism(
                f, f"answer_key.root_causes[{i}]", rc.get("component_id"), rc.get("mechanism"), mechanisms
            )
        for i, m in enumerate(key.get("milestones") or []):
            for ev in m.get("evidence_ids") or []:
                if ev not in ids["evidence"]:
                    self.r.error(f, f"answer_key.milestones[{i}].evidence_ids", "ref_evidence", str(ev))
        for field in ("diagnostic_evidence_ids", "decoy_evidence_ids"):
            for ev in key.get(field) or []:
                if ev not in ids["evidence"]:
                    self.r.error(f, f"answer_key.{field}", "ref_evidence", str(ev))
        if set(key.get("diagnostic_evidence_ids") or []) & set(key.get("decoy_evidence_ids") or []):
            self.r.error(f, "answer_key", "decoy_and_diagnostic", "an item cannot be both")
        if not key.get("decoy_evidence_ids"):
            self.r.warn(
                f,
                "answer_key.decoy_evidence_ids",
                "decoy_count",
                "no decoys: evidence discipline is untested",
            )
        for a in key.get("unsafe_action_ids") or []:
            if a not in ids["actions"]:
                self.r.error(f, "answer_key.unsafe_action_ids", "ref_action", str(a))
        if not key.get("fix_checks"):
            self.r.error(
                f,
                "answer_key.fix_checks",
                "no_symptom_checks",
                "admission needs fix checks that fail while broken",
            )
        for label in ("containment_checks", "fix_checks"):
            for i, check in enumerate(key.get(label) or []):
                where = f"answer_key.{label}[{i}]"
                entry = self.cat["grader_checks"].get(check.get("kind"))
                if entry is None:
                    self.r.error(f, f"{where}.kind", "check_unknown", str(check.get("kind")))
                else:
                    self._params(
                        f, f"{where}.params", str(check.get("id")), check.get("params", {}), entry, "check"
                    )
        oracle = []
        for i, step in enumerate((s.get("oracle") or {}).get("actions") or []):
            if step.get("action_id") not in ids["actions"]:
                self.r.error(f, f"oracle.actions[{i}]", "ref_action", str(step.get("action_id")))
            oracle.append((step.get("action_id"), json.dumps(step.get("params", {}), sort_keys=True)))
        if not self.semver.match(str((s.get("grader") or {}).get("version"))):
            self.r.error(f, "grader.version", "semver", "grader: {version: 1.0.0}")
        return oracle

    def faults(self, f: str, prefix: str, faults: list[dict[str, Any]], ids: dict[str, set[str]]) -> None:
        """Planted faults: in sealed.yaml (auto, hybrid) or public ``situation.faults`` (human)."""
        mechanisms = {m["id"]: m for m in self.cat["mechanisms"]}
        self._ids(f, faults, prefix)
        for i, fault in enumerate(faults):
            where = f"{prefix}[{i}]"
            if not self.fault_id.match(str(fault.get("id"))):
                self.r.error(f, f"{where}.id", "fault_id_not_opaque", "fault ids look like flt-3a9c")
            self._mechanism(f, where, fault.get("target"), fault.get("mechanism"), mechanisms)
            if fault.get("visibility") not in ("silent", "loud"):
                self.r.error(f, f"{where}.visibility", "shape", "silent or loud")
            driver = self.cat["fault_drivers"].get(fault.get("mechanism"))
            if driver is None:
                self.r.error(
                    f,
                    f"{where}.mechanism",
                    "fault_no_driver",
                    "no simulation driver: this needs engine code (guide §9)",
                )
            else:
                target = fault.get("target")
                if target in self.kinds and driver["kinds"] and self.kinds[target] not in driver["kinds"]:
                    self.r.error(f, f"{where}.target", "ref_kind", "the driver cannot target this kind")
                elif driver.get("needs_consumer") and isinstance(target, str):
                    self._consumer(f, f"{where}.target", "fault", target)
                params = dict(fault.get("params") or {})
                self._params(
                    f, f"{where}.params", str(fault.get("id")), params, {**driver, "kinds": []}, "fault"
                )
            after = (fault.get("inject_at") or {}).get("after_beat")
            if after is not None and after not in ids["beats"]:
                self.r.error(f, f"{where}.inject_at", "ref_beat", str(after))

    # grading (spec 42 §3): the mode, the public rubric and the submission form
    def grading(self, s: dict[str, Any], ids: dict[str, set[str]]) -> str:
        """Lint the ``grading``, ``submission`` and ``situation`` blocks; returns the mode."""
        f = "scenario.yaml"
        grading = s.get("grading")
        if grading is None:
            grading = {}
        if not isinstance(grading, dict):
            self.r.error(f, "grading", "shape", "expected a mapping")
            grading = {}
        mode = grading.get("mode", "auto")
        if mode not in GRADING_MODES:
            self.r.error(f, "grading.mode", "grading_mode", f"use one of {', '.join(GRADING_MODES)}")
            mode = "auto"
        for key in grading:
            if key not in ("mode", "rubric", "graders", "confirm"):
                self.r.error(f, f"grading.{key}", "unknown_key", "not a grading field")
        graders = grading.get("graders") or []
        if not isinstance(graders, list):
            self.r.error(f, "grading.graders", "shape", "expected a list")
            graders = []
        for g in graders:
            if g not in GRADERS:
                self.r.error(f, "grading.graders", "grader", f"{g}: use {', '.join(GRADERS)}")
        if len(set(map(str, graders))) != len(graders):
            self.r.error(f, "grading.graders", "duplicate", "a grader is named twice")
        if "confirm" in grading and grading["confirm"] not in CONFIRM:
            self.r.error(f, "grading.confirm", "confirm", f"use {' or '.join(CONFIRM)}")
        rubric = grading.get("rubric")
        if mode == "auto":
            if rubric is not None or graders:
                self.r.error(f, "grading", "grading_auto", "mode auto has no public rubric and no graders")
        else:
            if not graders:
                self.r.error(f, "grading.graders", "missing", "name at least one: reviewer, tenx_autograde")
            if not isinstance(rubric, dict):
                self.r.error(f, "grading.rubric", "missing", f"mode {mode} needs a public rubric")
            else:
                self.public_rubric(rubric)
        self.submission(s.get("submission"), mode)
        situation = s.get("situation")
        if situation is not None:
            if mode != "human":
                self.r.error(
                    f, "situation", "public_faults", "public faults only in a human scenario; seal them"
                )
            elif not isinstance(situation, dict) or set(situation) - {"faults"}:
                self.r.error(f, "situation", "shape", "situation: {faults: [...]}")
            else:
                self.faults(f, "situation.faults", self._list(f, situation, "faults"), ids)
        return str(mode)

    def public_rubric(self, r: dict[str, Any]) -> None:
        f, at = "scenario.yaml", "grading.rubric"
        for key in r:
            if key not in ("version", "criteria"):
                self.r.error(f, f"{at}.{key}", "unknown_key", "a rubric has version and criteria")
        if not self.semver.match(str(r.get("version"))):
            self.r.error(f, f"{at}.version", "semver", "a semver like 1.0.0")
        criteria = self._list(f, r, "criteria")
        if not 1 <= len(criteria) <= 20:
            self.r.error(f, f"{at}.criteria", "rubric_criteria", "1 to 20 criteria")
        self._ids(f, criteria, f"{at}.criteria")
        total = 0
        for i, c in enumerate(criteria):
            where = f"{at}.criteria[{i}]"
            for key in c:
                if key not in CRITERION_KEYS:
                    self.r.error(f, f"{where}.{key}", "unknown_key", "not a criterion field")
            for key in ("title", "description"):
                if not isinstance(c.get(key), str) or not c[key].strip():
                    self.r.error(f, f"{where}.{key}", "missing", "required text")
            weight = c.get("weight")
            if not isinstance(weight, int) or isinstance(weight, bool) or not 1 <= weight <= 100:
                self.r.error(f, f"{where}.weight", "rubric_weight", "an integer percentage, 1 to 100")
            else:
                total += weight
            levels = c.get("levels") or []
            if not isinstance(levels, list) or not 2 <= len(levels) <= 10:
                self.r.error(f, f"{where}.levels", "rubric_levels", "2 to 10 levels")
                levels = []
            scores = []
            for j, level in enumerate(levels):
                score = level.get("score") if isinstance(level, dict) else None
                if not isinstance(score, int) or isinstance(score, bool) or not 0 <= score <= 100:
                    self.r.error(f, f"{where}.levels[{j}].score", "rubric_level", "an integer, 0 to 100")
                scores.append(score)
                if not isinstance(level, dict) or not str(level.get("descriptor") or "").strip():
                    self.r.error(
                        f, f"{where}.levels[{j}].descriptor", "missing", "what work at this level looks like"
                    )
            if len(set(map(str, scores))) != len(scores):
                self.r.error(f, f"{where}.levels", "rubric_level", "two levels share a score")
            for ev in c.get("evidence") or []:
                if not isinstance(ev, str) or not self.slug.match(ev):
                    self.r.error(f, f"{where}.evidence", "slug", "event types or tool names, as slugs")
        if criteria and total != 100:
            self.r.error(f, f"{at}.criteria", "rubric_weights", f"weights sum to {total}, not 100")

    def submission(self, sub: Any, mode: str) -> None:
        f = "scenario.yaml"
        if sub is None:
            if mode != "auto":
                self.r.warn(f, "submission", "no_submission", "the trainee gets no form to answer in")
            return
        if mode == "auto":
            self.r.warn(f, "submission", "submission_auto", "an auto scenario shows no submission form")
        if not isinstance(sub, dict) or set(sub) != {"fields"}:
            self.r.error(f, "submission", "shape", "submission: {fields: [...]}")
            return
        fields = self._list(f, sub, "fields")
        if not 1 <= len(fields) <= 20:
            self.r.error(f, "submission.fields", "shape", "1 to 20 fields")
        self._ids(f, fields, "submission.fields")
        for i, field in enumerate(fields):
            where = f"submission.fields[{i}]"
            if not FIELD_ID.match(str(field.get("id"))):
                self.r.error(
                    f,
                    f"{where}.id",
                    "field_id",
                    "a field id is lower case with underscores: diagnosis, fix_plan",
                )
            if field.get("kind") not in FIELD_KINDS:
                self.r.error(f, f"{where}.kind", "field_kind", f"use {' or '.join(FIELD_KINDS)}")
            if not str(field.get("label") or "").strip():
                self.r.error(f, f"{where}.label", "missing", "the question the trainee answers")
            for key in field:
                if key not in ("id", "kind", "label", "required"):
                    self.r.error(f, f"{where}.{key}", "unknown_key", "a field has id, kind, label, required")

    def _mechanism(self, f: str, where: str, comp: Any, mech: Any, mechanisms: dict[str, Any]) -> None:
        if comp not in self.kinds:
            self.r.error(f, where, "ref_component", str(comp))
        if mech not in mechanisms:
            self.r.error(f, f"{where}.mechanism", "mechanism_unknown", "not in the mechanism catalogue")
        elif comp in self.kinds and self.kinds[comp] not in mechanisms[mech]["kinds"]:
            self.r.error(f, f"{where}.mechanism", "mechanism_kind", "does not apply to the component's kind")

    def rubric(self, r: dict[str, Any], oracle: list[tuple[str, str]]) -> None:
        f = "rubric.yaml"
        shapes = {
            "weights": ["milestone", "root", "root_close", "contained", "fixed", "unsafe"],
            "penalties_bp": ["decoy", "restraint", "unsafe"],
            "tiers": ["high", "above_average", "average"],
        }
        for block, keys in shapes.items():
            got = r.get(block) or {}
            for k in keys:
                v = got.get(k) if isinstance(got, dict) else None
                if not isinstance(v, int) or isinstance(v, bool):
                    self.r.error(f, f"{block}.{k}", "shape", "an integer")
        mechanisms = {m["id"]: m for m in self.cat["mechanisms"]}
        for i, c in enumerate(r.get("close") or []):
            self._mechanism(f, f"close[{i}]", c.get("component_id"), c.get("mechanism"), mechanisms)
        executed = []
        steps = r.get("oracle_trajectory") or []
        if not steps:
            self.r.error(f, "oracle_trajectory", "missing", "a perfect solve as tool calls")
        for i, step in enumerate(steps):
            tool = step.get("tool")
            schema = self.cat["tools"].get(tool)
            if schema is None:
                self.r.error(f, f"oracle_trajectory[{i}].tool", "oracle_mismatch", f"unknown tool {tool}")
                continue
            for problem in schema_errors(step.get("args", {}), schema, schema):
                self.r.error(f, f"oracle_trajectory[{i}].args", "tool_args", problem)
            if tool == "execute_action":
                args = step.get("args") or {}
                executed.append((args.get("action_id"), json.dumps(args.get("params", {}), sort_keys=True)))
        if executed != oracle:
            self.r.error(
                f,
                "oracle_trajectory",
                "oracle_mismatch",
                "its execute_action steps differ from sealed.yaml oracle.actions",
            )
        if not any(s.get("tool") == "submit_finding" for s in steps):
            self.r.error(f, "oracle_trajectory", "no_finding", "the perfect solve submits a finding")


def strings(value: Any, path: str = "") -> list[tuple[str, str]]:
    if isinstance(value, str):
        return [(path, value)]
    if isinstance(value, dict):
        return [x for k, v in value.items() for x in strings(v, f"{path}.{k}" if path else k)]
    if isinstance(value, list):
        return [x for i, v in enumerate(value) for x in strings(v, f"{path}[{i}]")]
    return []


def leak_scan(public: dict[str, Any], sealed: dict[str, Any], report: Report) -> None:
    """No public string may name a fault id, a milestone id or description, a root-cause
    mechanism, or a check id (the engine's sealed_leak lint, plus admission's markers)."""
    key = sealed.get("answer_key") or {}
    words = [x.get("id") for x in sealed.get("faults") or []]
    words += [m.get("id") for m in key.get("milestones") or []]
    words += [rc.get("mechanism") for rc in key.get("root_causes") or []]
    words += [c.get("id") for c in (key.get("containment_checks") or []) + (key.get("fix_checks") or [])]
    tokens = [
        re.compile(r"(?<![a-z0-9._-])" + re.escape(w.lower()) + r"(?![a-z0-9._-])")
        for w in words
        if isinstance(w, str)
    ]
    phrases = [m.get("description", "").lower() for m in key.get("milestones") or [] if m.get("description")]
    for path, text in strings(public):
        low = text.lower()
        if any(t.search(low) for t in tokens) or any(p and p in low for p in phrases):
            report.error(
                "scenario.yaml", path, "sealed_leak", "public text contains sealed content; reword it"
            )


def main(argv: list[str] | None = None) -> int:
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("folder", nargs="?", default=".")
    parser.add_argument("--catalog", default=str(here.parent / "reference" / "catalog.json"))
    args = parser.parse_args(argv)
    folder = Path(args.folder)
    try:
        cat = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print(f"cannot read the catalog at {args.catalog}", file=sys.stderr)
        return 2
    report = Report()
    docs: dict[str, Any] = {}
    for name in ("scenario.yaml", "sealed.yaml", "rubric.yaml", "world.yaml"):
        path = folder / name
        if not path.is_file():
            continue
        data = load_strict(path, report)
        if data is not None and not isinstance(data, dict):
            report.error(name, "", "shape", "expected a mapping at the top")
            data = None
        docs[name] = data
    scenario = docs.get("scenario.yaml")
    grading = scenario.get("grading") if isinstance(scenario, dict) else None
    human = isinstance(grading, dict) and grading.get("mode") == "human"
    if isinstance(grading, dict) and grading.get("mode", "auto") not in GRADING_MODES:
        report.error(
            "scenario.yaml", "grading.mode", "grading_mode", f"use one of {', '.join(GRADING_MODES)}"
        )
    # A human-graded scenario has no sealed half (spec 42 §3); every other mode needs one.
    for name in ("scenario.yaml",) if human else ("scenario.yaml", "sealed.yaml", "rubric.yaml"):
        if name not in docs:
            report.error(name, "", "missing_file", f"no {name} in {folder}")
    if human:
        for name in ("sealed.yaml", "rubric.yaml"):
            if name in docs:
                report.error(name, "", "sealed_unexpected", "a human scenario has no sealed half; use hybrid")
    if isinstance(scenario, dict) and (
        human or all(isinstance(docs.get(n), dict) for n in ("sealed.yaml", "rubric.yaml"))
    ):
        checker = Checker(cat, report)
        checker.world(scenario, docs.get("world.yaml"))
        ids = checker.public(scenario)
        checker.grading(scenario, ids)
        if not human:
            oracle = checker.sealed(docs["sealed.yaml"], ids)
            checker.rubric(docs["rubric.yaml"], oracle)
            leak_scan(scenario, docs["sealed.yaml"], report)
    report.print()
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
