import pytest

from harness.compose import ConfigError, build, product_mode
from harness.core.config import Config


def cfg(tmp_path, **kw):
    base = dict(openai_base_url="", anthropic_base_url="", model_api_key="", budget_usd=0.0, git_remote="", workdir=str(tmp_path), port=8080, registration_secret="s")
    return Config(**{**base, **kw})


def test_default_mode_is_refund_desk(tmp_path):
    k = build(cfg(tmp_path), env={})
    assert k["mode"] == "refund_desk" and k["pipeline"].__qualname__.endswith("RefundDeskProduct.run_order")


def test_unknown_mode_rejected():
    with pytest.raises(ConfigError): product_mode({"HARNESS_PRODUCT_MODE": "magic"})


def test_legacy_env_name(): assert product_mode({"HARNESS_PRODUCT": "generated"}) == "generated"


def test_generated_mode_needs_model_ids(tmp_path):
    with pytest.raises(ConfigError) as e: build(cfg(tmp_path), env={"HARNESS_PRODUCT_MODE": "generated"})
    assert "HARNESS_MODEL_STRONG" in str(e.value)   # env gateway is optional: each order may carry its own model_gateway


def test_generated_mode_uses_openrouter_when_that_is_the_only_base_url(tmp_path):
    from harness.delivery.agents import OpenAIChatAgent
    env = {"HARNESS_PRODUCT_MODE": "generated", "HARNESS_MODEL_STRONG": "provider/strong-model",
           "HARNESS_MODEL_CHEAP": "provider/cheap-model", "HARNESS_MODEL_EXAMINER": "provider/examiner-model"}
    k = build(cfg(tmp_path / "openrouter", openai_base_url="https://openrouter.ai/api/v1", model_api_key="k"), env=env)
    pipe = k["pipeline"].__self__
    try:
        assert type(pipe.agent) is OpenAIChatAgent
        assert pipe.agent.base_url == "https://openrouter.ai/api/v1"
        assert pipe.models == {"strong": "provider/strong-model", "cheap": "provider/cheap-model"}
        assert pipe.examiner.source.model == "provider/examiner-model"
    finally:
        k["deployer"].shutdown()
    both = build(cfg(tmp_path / "anthropic", openai_base_url="https://openrouter.ai/api/v1", anthropic_base_url="https://anthropic.example", model_api_key="k"), env=env)
    try:
        assert type(both["pipeline"].__self__.agent) is OpenAIChatAgent
    finally:
        both["deployer"].shutdown()


def test_generated_mode_wires_the_generic_pipeline(tmp_path):
    env = {"HARNESS_PRODUCT_MODE": "generated", "HARNESS_MODEL_STRONG": "m-strong", "HARNESS_MODEL_CHEAP": "m-cheap"}
    k = build(cfg(tmp_path, anthropic_base_url="http://gw", model_api_key="k"), env=env)
    from harness.delivery.pipeline import Pipeline
    from harness.delivery.process_deployer import ProcessDeployer
    assert k["mode"] == "generated" and isinstance(k["deployer"], ProcessDeployer)
    assert k["pipeline"].__self__.__class__ is Pipeline and k["pipeline"].__self__.models == {"strong": "m-strong", "cheap": "m-cheap"}
    k["deployer"].shutdown()
