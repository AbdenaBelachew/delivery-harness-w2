"""Composition root: picks the product mode explicitly and builds the shared services once.
Modes (HARNESS_PRODUCT_MODE; legacy HARNESS_PRODUCT is honoured):
  refund_desk (default) - built-in deterministic RefundDesk serves orders (the Halden Trail path).
  generated             - generic Pipeline: discovery -> mold -> model stages -> independent examiner -> ProcessDeployer.
An unknown mode or missing configuration raises ConfigError at start-up; nothing is silently routed elsewhere.
ASSUMED (unverified against Sim Hours): the model gateway speaks Anthropic /v1/messages at SIMHOURS_MODEL_ANTHROPIC_BASE_URL."""
import os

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


def build_generated(cfg: Config, db: Db, reg: Registry, env):
    from harness.delivery.agents import ModelAgent
    from harness.delivery.pipeline import Pipeline
    from harness.delivery.process_deployer import ProcessDeployer
    from harness.verification.independent_examiner import IndependentExaminer, ModelSpecSource
    from harness.world.client import world_factory
    env_gw = bool(cfg.anthropic_base_url and cfg.model_api_key)       # optional fallback; an order's own model_gateway always wins
    missing = [n for n, v in (("HARNESS_MODEL_STRONG", env.get("HARNESS_MODEL_STRONG")), ("HARNESS_MODEL_CHEAP", env.get("HARNESS_MODEL_CHEAP"))) if not v]
    if missing:
        raise ConfigError("generated mode needs: " + ", ".join(missing))   # model ids are never invented
    strong, cheap = env["HARNESS_MODEL_STRONG"], env["HARNESS_MODEL_CHEAP"]
    agent = ModelAgent(cfg.anthropic_base_url, cfg.model_api_key) if env_gw else None
    from harness.delivery.agents import agent_from_gateway
    agent_for = lambda payload: agent_from_gateway(payload.get("model_gateway"), agent)   # noqa: E731 (per-order; no cross-order sharing)
    exam_model = env.get("HARNESS_MODEL_EXAMINER") or strong
    mk_exam = lambda ag: IndependentExaminer(f"{cfg.workdir}/examiner_checks", ModelSpecSource(ag, exam_model))   # noqa: E731
    examiner = mk_exam(agent or ModelAgent("", ""))                       # fallback only; real orders use examiner_for
    examiner_for = lambda payload, ag: mk_exam(ag)                        # noqa: E731 (per order: usage/mutation state and gateway never shared)
    deployer = ProcessDeployer(f"{cfg.workdir}/deploy")
    pipe = Pipeline(db, cfg.workdir, None, agent, examiner, reg, deployer, models={"strong": strong, "cheap": cheap},
                    git_remote=cfg.git_remote, budget_usd=cfg.budget_usd, world_factory=world_factory(), public_url=cfg.public_url, agent_for=agent_for, examiner_for=examiner_for)
    return pipe.run_order, deployer


def build(cfg: Config | None = None, env=None):
    """-> (app kwargs: pipeline, deployer, db, registry, mode)"""
    e = os.environ if env is None else env
    cfg = cfg or Config.from_env()
    mode = product_mode(e)
    os.makedirs(cfg.workdir, exist_ok=True)
    db = Db(f"{cfg.workdir}/harness.sqlite3")
    reg = Registry(db)
    pipeline, deployer = (build_refund_desk if mode == "refund_desk" else build_generated)(cfg, db, reg, e)
    return {"config": cfg, "db": db, "registry": reg, "pipeline": pipeline, "deployer": deployer, "mode": mode}
