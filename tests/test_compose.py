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
    assert "HARNESS_MODEL_STRONG" in str(e.value)


def test_generated_mode_needs_a_model_gateway(tmp_path):
    env = {"HARNESS_PRODUCT_MODE": "generated", "HARNESS_MODEL_STRONG": "m-strong", "HARNESS_MODEL_CHEAP": "m-cheap"}
    with pytest.raises(ConfigError) as e:
        build(cfg(tmp_path), env=env)
    assert "model gateway" in str(e.value)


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


def test_order_without_gateway_uses_the_environment_openrouter_agent(tmp_path):
    from harness.delivery.agents import OpenAIChatAgent
    env = {"HARNESS_PRODUCT_MODE": "generated", "HARNESS_MODEL_STRONG": "provider/strong-model",
           "HARNESS_MODEL_CHEAP": "provider/cheap-model", "HARNESS_MODEL_EXAMINER": "provider/examiner-model"}
    k = build(cfg(tmp_path, openai_base_url="https://openrouter.ai/api/v1", model_api_key="k"), env=env)
    pipe = k["pipeline"].__self__
    try:
        chosen = pipe.agent_for({"order_id": "o1"})
        assert chosen is pipe.agent and type(chosen) is OpenAIChatAgent
        assert pipe.examiner.source.model == "provider/examiner-model"
        assert pipe.git_remote.endswith("{product_id}.git")
    finally:
        k["deployer"].shutdown()


def test_gateway_status_reports_configuration_without_secrets(tmp_path):
    from fastapi.testclient import TestClient
    from harness.api.main import create_app
    env = {"HARNESS_PRODUCT_MODE": "generated", "HARNESS_MODEL_STRONG": "provider/strong-model",
           "HARNESS_MODEL_CHEAP": "provider/cheap-model", "HARNESS_MODEL_EXAMINER": "provider/examiner-model"}
    secret = "sk-fake-status-secret"
    from harness.delivery.agents import reset_gateway_call_status
    reset_gateway_call_status()
    k = build(cfg(tmp_path, openai_base_url="https://openrouter.ai/api/v1", model_api_key=secret, budget_usd=0.5), env=env)
    try:
        app = create_app(k["config"], k["db"], k["registry"], pipeline=k["pipeline"], deployer=k["deployer"])
        body = TestClient(app).get("/gateway-status").json()
        dumped = str(body)
        assert body["gateway_configured"] is True and body["provider"] == "openrouter"
        assert body["models"] == {"strong": "provider/strong-model", "cheap": "provider/cheap-model", "examiner": "provider/examiner-model"}
        assert body["budget_usd"] == 0.5 and body["model_availability"] == "not_tested"
        assert secret not in dumped and "authorization" not in dumped.lower()
    finally:
        k["deployer"].shutdown()


def test_env_file_names_are_the_ones_config_reads(monkeypatch, tmp_path):
    monkeypatch.setenv("SIMHOURS_MODEL_OPENAI_BASE_URL", "https://openrouter.ai/api/v1/chat/completions")
    monkeypatch.setenv("SIMHOURS_MODEL_API_KEY", "k")
    monkeypatch.setenv("SIMHOURS_BUDGET_USD", "0.50")
    monkeypatch.setenv("HARNESS_MODEL_STRONG", "provider/strong-model")
    monkeypatch.setenv("HARNESS_MODEL_CHEAP", "provider/cheap-model")
    loaded = Config.from_env()
    assert loaded.openai_base_url == "https://openrouter.ai/api/v1"
    assert loaded.budget_usd == 0.50 and loaded.model_api_key == "k"
    text = open(".env.example", encoding="utf-8").read()
    for name in ("SIMHOURS_MODEL_OPENAI_BASE_URL", "SIMHOURS_MODEL_API_KEY", "SIMHOURS_BUDGET_USD",
                 "HARNESS_MODEL_STRONG", "HARNESS_MODEL_CHEAP", "HARNESS_MODEL_EXAMINER"):
        assert name in text
    docker = open("Dockerfile", encoding="utf-8").read()
    assert "SIMHOURS_MODEL_API_KEY" not in docker and "sk-" not in docker


def test_generated_mode_wires_the_generic_pipeline(tmp_path):
    env = {"HARNESS_PRODUCT_MODE": "generated", "HARNESS_MODEL_STRONG": "m-strong", "HARNESS_MODEL_CHEAP": "m-cheap"}
    k = build(cfg(tmp_path, anthropic_base_url="http://gw", model_api_key="k"), env=env)
    from harness.delivery.pipeline import Pipeline
    from harness.delivery.process_deployer import ProcessDeployer
    assert k["mode"] == "generated" and isinstance(k["deployer"], ProcessDeployer)
    assert k["pipeline"].__self__.__class__ is Pipeline and k["pipeline"].__self__.models == {"strong": "m-strong", "cheap": "m-cheap"}
    k["deployer"].shutdown()
