"""Composition root: picks the product mode explicitly and builds the shared services once.
Modes (HARNESS_PRODUCT_MODE; legacy HARNESS_PRODUCT is honoured):
  refund_desk (default) - built-in deterministic RefundDesk serves orders (the Halden Trail path).
  generated             - generic Pipeline: discovery -> mold -> model stages -> independent examiner -> ProcessDeployer.
An unknown mode or missing configuration raises ConfigError at start-up; nothing is silently routed elsewhere.
The environment fallback is OpenAI chat completions when SIMHOURS_MODEL_OPENAI_BASE_URL points at
OpenRouter, even if an Anthropic URL is also set. Otherwise Anthropic is used when its URL is set,
then any other OpenAI-compatible base URL. Neither wire format has been called live."""
import os
from pathlib import Path
from urllib.parse import urlparse

from harness.core.config import Config
from harness.core.db import Db
from harness.core.registry import Registry

MODES = ("refund_desk", "generated")


class ConfigError(Exception):
    pass


def product_mode(env=None) -> str:
    e = os.environ if env is None else env
    m = (e.get("HARNESS_PRODUCT_MODE") or e.get("HARNESS_PRODUCT") or "refund_desk").strip().lower()
    if m not in MODES:
        raise ConfigError(f"unknown product mode {m!r}; expected one of {MODES}")
    return m


def build_refund_desk(cfg: Config, db: Db, reg: Registry, env):
    from harness.product.builtin import RefundDeskProduct
    prod = RefundDeskProduct(db, reg, cfg.public_url, unit=env.get("HARNESS_AMOUNT_UNIT", "cents"), desk_root=f"{cfg.workdir}/products")
    return prod.run_order, prod


def _model_id(env, name: str) -> str:
    v = env.get(name)
    if not isinstance(v, str) or not v.strip() or any(ch.isspace() for ch in v) or "://" in v:
        raise ConfigError(f"{name} must be the configured model id")
    return v.strip()


def _openrouter(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "openrouter.ai" or host.endswith(".openrouter.ai")


def build_generated(cfg: Config, db: Db, reg: Registry, env):
    from harness.core.config import normalize_model_base_url
    from harness.delivery.agents import ModelAgent, OpenAIChatAgent, load_model_prices
    from harness.delivery.pipeline import Pipeline
    from harness.delivery.process_deployer import ProcessDeployer
    from harness.verification.independent_examiner import IndependentExaminer, ModelSpecSource
    from harness.world.client import world_factory
    # An order's own model_gateway always wins. An explicit OpenRouter base is not overridden by an Anthropic URL.
    openai_base = normalize_model_base_url(cfg.openai_base_url)
    anthropic_base = normalize_model_base_url(cfg.anthropic_base_url)
    timeout = float(env.get("HARNESS_MODEL_TIMEOUT_S") or 120)
    try:
        prices = load_model_prices(env.get("HARNESS_MODEL_PRICES"))
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    if openai_base and cfg.model_api_key and _openrouter(openai_base):
        agent = OpenAIChatAgent(openai_base, cfg.model_api_key, timeout=timeout, prices=prices)
    elif anthropic_base and cfg.model_api_key:
        agent = ModelAgent(anthropic_base, cfg.model_api_key, timeout=timeout, prices=prices)
    elif openai_base and cfg.model_api_key:
        agent = OpenAIChatAgent(openai_base, cfg.model_api_key, timeout=timeout, prices=prices)
    else:
        agent = None
    strong, cheap = _model_id(env, "HARNESS_MODEL_STRONG"), _model_id(env, "HARNESS_MODEL_CHEAP")
    exam_id = env.get("HARNESS_MODEL_EXAMINER")
    if exam_id:
        _model_id(env, "HARNESS_MODEL_EXAMINER")
    from harness.delivery.agents import agent_from_gateway
    agent_for = lambda payload: agent_from_gateway(payload.get("model_gateway"), agent)   # noqa: E731 (per-order; no cross-order sharing)
    exam_model = env.get("HARNESS_MODEL_EXAMINER") or strong
    if agent is None:
        raise ConfigError("generated mode requires a model gateway: set SIMHOURS_MODEL_OPENAI_BASE_URL or SIMHOURS_MODEL_ANTHROPIC_BASE_URL and SIMHOURS_MODEL_API_KEY")
    provider = "openrouter" if _openrouter(openai_base) else ("anthropic" if agent and type(agent).__name__ == "ModelAgent" else "openai_chat")
    import logging
    logging.getLogger("harness.gateway").info(
        "model_gateway configured provider=%s strong=%s cheap=%s examiner=%s budget_usd=%s",
        provider, strong, cheap, exam_model, cfg.budget_usd)
    mk_exam = lambda ag: IndependentExaminer(f"{cfg.workdir}/examiner_checks", ModelSpecSource(ag, exam_model))   # noqa: E731
    examiner = mk_exam(agent or ModelAgent("", ""))                       # fallback only; real orders use examiner_for
    examiner_for = lambda payload, ag: mk_exam(ag)                        # noqa: E731 (per order: usage/mutation state and gateway never shared)
    deployer = ProcessDeployer(f"{cfg.workdir}/deploy", request_timeout=float(env.get("HARNESS_PRODUCT_TIMEOUT_S") or 45))
    git_remote = cfg.git_remote or str(Path(cfg.workdir) / "git" / "{product_id}.git")
    from harness.delivery.agents import gateway_attribution
    env_proto = "openai_chat" if (openai_base and not anthropic_base) or (openai_base and _openrouter(openai_base)) else "anthropic_messages"
    env_base = openai_base if env_proto == "openai_chat" else anthropic_base
    attribution_for = lambda payload: gateway_attribution(payload.get("model_gateway"), env_base, env_proto,   # noqa: E731
                                                          {"strong": strong, "cheap": cheap, "examiner": exam_model}, bool(cfg.model_api_key))
    pipe = Pipeline(db, cfg.workdir, None, agent, examiner, reg, deployer, models={"strong": strong, "cheap": cheap}, attribution_for=attribution_for,
                    git_remote=git_remote, budget_usd=cfg.budget_usd, world_factory=world_factory(), public_url=cfg.public_url, agent_for=agent_for, examiner_for=examiner_for)
    return pipe.run_order, deployer


def check_workdir(workdir: str, env) -> None:
    """Refuse to start on the wrong durable directory. A container recreated with the wrong SIMHOURS_WORKDIR would silently open a
    fresh, empty database beside the real one. Set HARNESS_EXPECT_WORKDIR (e.g. /data/workdir) to make that a startup error."""
    expected = str(env.get("HARNESS_EXPECT_WORKDIR", "") or "").strip()
    if expected and os.path.normpath(workdir) != os.path.normpath(expected):
        raise RuntimeError(f"SIMHOURS_WORKDIR is {workdir!r} but HARNESS_EXPECT_WORKDIR is {expected!r}: refusing to start on the wrong data directory")


def build(cfg: Config | None = None, env=None):
    """-> (app kwargs: pipeline, deployer, db, registry, mode)"""
    e = os.environ if env is None else env
    cfg = cfg or Config.from_env()
    mode = product_mode(e)
    check_workdir(cfg.workdir, e)
    os.makedirs(cfg.workdir, exist_ok=True)
    db = Db(f"{cfg.workdir}/harness.sqlite3")
    reg = Registry(db)
    pipeline, deployer = (build_refund_desk if mode == "refund_desk" else build_generated)(cfg, db, reg, e)
    return {"config": cfg, "db": db, "registry": reg, "pipeline": pipeline, "deployer": deployer, "mode": mode}
