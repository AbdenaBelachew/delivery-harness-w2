"""Which model runs the agents in the SERVICE. Chosen by OPERATOR_MODEL_PROVIDER (or inferred when it is unset and the live gateway settings are all present); never a silent fallback.

  (unset)   if the live gateway settings below are ALL present, `live` is used and /readyz says it was inferred; otherwise the service refuses to start. An explicit
            `scripted` is never overridden by gateway settings that happen to be present.
  live      the real model gateway (LiveModelProvider: egress allow-list, retries, format repair). Needs SIMHOURS_MODEL_OPENAI_BASE_URL, SIMHOURS_MODEL_API_KEY and
            HARNESS_MODEL_CHEAP (or OPERATOR_LIVE_MODEL). Missing or invalid configuration refuses to start. A failing model call is a traced `model_error` with no action:
            it never falls back to the scripted agents.
  scripted  the deterministic TEST DOUBLE (agents/brains.py). No language model is called. For local simulation and tests only; /readyz says so.

Nothing here makes a network call; the key is never returned, logged or put in /readyz."""
import math
import os

from operator_agent.models.live import LiveConfig, LiveModelProvider, RunBudget
from operator_agent.models.provider import ScriptedProvider

PROVIDERS = ("live", "scripted")


class ProviderConfigError(RuntimeError):
    pass


def format_check(content: str):
    """None if the reply parses as the agent output schema, else the field locations the validator rejected (never the values)."""
    from pydantic import ValidationError
    from operator_agent.agents.executor import AgentOutput
    try:
        AgentOutput.model_validate_json(content)
        return None
    except ValidationError as e:
        return "; ".join(f"{'.'.join(str(x) for x in err['loc'])} [{err['type']}]" for err in e.errors()[:4])


def _limit(environ, name, cast):
    """Optional process-lifetime hard stop. Unset, empty or 0 means NO hard stop (the owner's per-run, per-agent and daily budgets always apply)."""
    raw = str(environ.get(name, "") or "").strip()
    if not raw:
        return None
    try:
        v = cast(raw)
    except ValueError:
        raise ProviderConfigError(f"{name} must be a number") from None
    if v < 0:
        raise ProviderConfigError(f"{name} must not be negative")
    return v or None


def resolve_provider(name: str, environ=None, transport=None):
    """Returns (provider, info). `info` is safe to show: it holds no secret. `transport` is a test hook (an httpx transport) so tests never reach a network."""
    environ = os.environ if environ is None else environ
    n = (name or "").strip().lower()
    selected_by = "OPERATOR_MODEL_PROVIDER"
    if not n:
        try:
            LiveConfig.from_env(environ)
        except ValueError:
            raise ProviderConfigError("OPERATOR_MODEL_PROVIDER is not set and the live gateway settings are incomplete: set OPERATOR_MODEL_PROVIDER to 'live' (real model gateway) "
                                      "or 'scripted' (deterministic test double, no language model), or provide SIMHOURS_MODEL_OPENAI_BASE_URL, SIMHOURS_MODEL_API_KEY and HARNESS_MODEL_CHEAP "
                                      "(or OPERATOR_LIVE_MODEL) to use the live model") from None
        n, selected_by = "live", "inferred: OPERATOR_MODEL_PROVIDER is not set and the live gateway settings are complete"
    if n not in PROVIDERS:
        raise ProviderConfigError(f"OPERATOR_MODEL_PROVIDER={n!r} is not valid: choose one of {PROVIDERS}")
    if n == "scripted":
        from operator_agent.agents.brains import BRAINS
        return ScriptedProvider(BRAINS), {"provider": "scripted", "selected_by": selected_by, "language_model": False, "warning": "TEST DOUBLE: deterministic scripts, no language model is called"}
    try:
        cfg = LiveConfig.from_env(environ)
    except ValueError as e:
        raise ProviderConfigError(str(e)) from None
    max_calls, max_usd = _limit(environ, "OPERATOR_LIVE_HARD_MAX_CALLS", int), _limit(environ, "OPERATOR_LIVE_HARD_MAX_USD", float)
    prov = LiveModelProvider(cfg, RunBudget(max_calls or math.inf, max_usd or math.inf), transport=transport, format_check=format_check)
    return prov, {"provider": "live", "selected_by": selected_by, "language_model": True, "gateway_host": cfg.host, "model": cfg.model, "price_configured": bool(cfg.rates),
                  "process_hard_limits": {"calls": max_calls, "usd": max_usd}}
