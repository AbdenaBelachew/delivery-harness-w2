"""Verifies the harness' use of the World MCP tools against the schemas the world itself publishes (`tools/list`).
The tool names are the REAL ones observed from the Sim Hours world (view, ask_person, mark_build_complete, report_change_live,
practice_reset, policy_*, helpdesk_*, payments_*, teamchat_*); the older doc names world_brief / world_ask / world_clock do not exist there."""
import re

REQUIRED_FACTORY_TOOLS = ("view", "ask_person", "mark_build_complete", "report_change_live")
OPTIONAL_TOOLS = ("practice_reset", "policy_list", "policy_read")


def _props(tool: dict) -> tuple[dict, list]:
    s = tool.get("inputSchema") or {}
    return s.get("properties") or {}, s.get("required") or []


def check_tools(tools: list[dict], required=REQUIRED_FACTORY_TOOLS) -> list[str]:
    """-> list of problems (empty = every required tool is present)."""
    have = {t.get("name") for t in tools}
    return [f"required tool missing: {n}" for n in required if n not in have]


def validate_args(tool: dict, args: dict) -> list[str]:
    """Minimal JSON-schema check: required keys, no unknown keys, type string, pattern / length. -> problems."""
    props, req = _props(tool)
    bad = [f"missing required {k}" for k in req if k not in args]
    for k, v in args.items():
        sch = props.get(k)
        if sch is None:
            bad.append(f"unknown argument {k}")
            continue
        if "$ref" in sch:      # nested object schema: presence only
            continue
        alts = sch.get("anyOf") or [sch]
        if v is None:
            if not any(a.get("type") == "null" for a in alts):
                bad.append(f"{k} may not be null")
            continue
        if isinstance(v, str):
            ok = False
            for a in alts:
                if a.get("type") not in (None, "string"):
                    continue
                if "pattern" in a and not re.search(a["pattern"], v):
                    continue
                if len(v) > a.get("maxLength", 10 ** 9) or len(v) < a.get("minLength", 0):
                    continue
                ok = True
            if not ok:
                bad.append(f"{k} violates its schema")
    return bad
