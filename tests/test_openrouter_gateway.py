"""OpenAI-compatible chat completions, the shape OpenRouter serves at /api/v1/chat/completions.

Every HTTP call uses httpx.MockTransport. No network, no real key.
"""
import json

import httpx
import pytest

from harness.delivery.agents import BadOutput, ModelAgent, OpenAIChatAgent, ProviderError, agent_from_gateway

# Obviously fake. Assertions check it never appears in an error string.
FAKE_KEY = "sk-fake-openrouter-value"
BASE = "https://openrouter.ai/api/v1"
ANALYSE = '{"summary": "s", "components": ["a"]}'


def _ok(content=ANALYSE, usage=None):
    return {"choices": [{"message": {"role": "assistant", "content": content}}],
            "usage": usage if usage is not None else {"prompt_tokens": 3, "completion_tokens": 4}}


def _agent(handler, **kw):
    return OpenAIChatAgent(BASE, FAKE_KEY, transport=httpx.MockTransport(handler), **kw)


def test_successful_request_uses_chat_completions_and_bearer_auth():
    seen = {}

    def handler(req):
        seen["url"] = str(req.url)
        seen["auth"] = req.headers.get("authorization")
        seen["xapi"] = req.headers.get("x-api-key")
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json=_ok(), request=req)

    result = _agent(handler).run("ANALYSE", "provider/strong-model", {"order": 1})
    assert seen["url"] == f"{BASE}/chat/completions"
    assert seen["auth"] == f"Bearer {FAKE_KEY}"
    assert seen["xapi"] is None
    assert FAKE_KEY not in seen["url"]
    assert seen["body"]["model"] == "provider/strong-model"
    assert seen["body"]["messages"][0]["role"] == "system"
    assert seen["body"]["messages"][1]["content"].startswith("<data>")
    assert "system" not in seen["body"]
    assert result.output == {"summary": "s", "components": ["a"]}
    assert result.tokens_in == 3 and result.tokens_out == 4 and result.model == "provider/strong-model"
    assert result.cost_basis == "placeholder"


def test_content_parts_are_joined():
    body = _ok([{"type": "text", "text": ANALYSE}])

    def handler(req):
        return httpx.Response(200, json=body, request=req)

    assert _agent(handler).run("ANALYSE", "provider/cheap-model", {}) .output["summary"] == "s"


def test_invalid_credentials_are_redacted():
    def handler(req):
        return httpx.Response(401, json={"error": {"message": f"invalid key {FAKE_KEY}", "code": 401}}, request=req)

    with pytest.raises(ProviderError) as exc:
        _agent(handler).run("ANALYSE", "provider/strong-model", {})
    assert exc.value.category == "invalid_api_key" and exc.value.status == 401
    assert FAKE_KEY not in str(exc.value) and exc.value.trace_id


def test_insufficient_credits_are_not_a_successful_call():
    def handler(req):
        return httpx.Response(402, json={"error": {"message": "insufficient credits"}}, request=req)

    with pytest.raises(ProviderError) as exc:
        _agent(handler).run("ANALYSE", "provider/strong-model", {})
    assert exc.value.category == "insufficient_credits" and exc.value.status == 402


def test_invalid_model_id_is_named():
    def handler(req):
        return httpx.Response(404, json={"error": {"message": "no such model"}}, request=req)

    with pytest.raises(ProviderError) as exc:
        _agent(handler).run("ANALYSE", "missing/model", {})
    assert exc.value.category == "invalid_model" and "missing/model" in str(exc.value)


def test_rate_limit_honors_retry_after_then_fails():
    waits = []
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(429, headers={"retry-after": "0"}, json={"error": {"message": f"slow down {FAKE_KEY}"}}, request=req)

    with pytest.raises(ProviderError) as exc:
        _agent(handler, sleep=waits.append).run("ANALYSE", "provider/strong-model", {})
    assert exc.value.category == "rate_limit" and calls["n"] == 3 and waits == [0.0, 0.0]
    assert FAKE_KEY not in str(exc.value)


def test_redirect_is_not_followed():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(302, headers={"location": "https://evil.example/steal"}, request=req)

    with pytest.raises(ProviderError) as exc:
        _agent(handler).run("ANALYSE", "provider/strong-model", {})
    assert exc.value.category == "redirect_refused" and calls["n"] == 1


def test_each_call_has_its_own_trace_id():
    seen = []

    def handler(req):
        seen.append(req.headers.get("x-request-id"))
        return httpx.Response(200, json=_ok(), request=req)

    agent = _agent(handler)
    agent.run("ANALYSE", "provider/strong-model", {})
    agent.run("ANALYSE", "provider/strong-model", {})
    assert len(seen) == 2 and seen[0] and seen[0] != seen[1] and FAKE_KEY not in "".join(seen)


def test_provider_reported_cost_is_kept():
    def handler(req):
        return httpx.Response(200, json=_ok(usage={"prompt_tokens": 3, "completion_tokens": 4, "cost": 0.02}), request=req)

    result = _agent(handler).run("ANALYSE", "provider/strong-model", {})
    assert result.cost_usd == 0.02 and result.cost_basis == "provider"


def test_timeout_is_redacted():
    def handler(req):
        raise httpx.ReadTimeout(f"timed out with bearer {FAKE_KEY}", request=req)

    with pytest.raises(RuntimeError) as exc:
        _agent(handler).run("ANALYSE", "provider/strong-model", {})
    assert "ReadTimeout" in str(exc.value) and FAKE_KEY not in str(exc.value)


def test_malformed_responses_do_not_become_a_stage_result():
    def not_json(req):
        return httpx.Response(200, text="not-json", request=req)

    def no_choices(req):
        return httpx.Response(200, json={"usage": {}}, request=req)

    def not_an_object(req):
        return httpx.Response(200, json=_ok("hello"), request=req)

    with pytest.raises(BadOutput):
        _agent(not_json).run("ANALYSE", "m", {})
    with pytest.raises(BadOutput):
        _agent(no_choices).run("ANALYSE", "m", {})
    with pytest.raises(BadOutput):
        _agent(not_an_object).run("ANALYSE", "m", {})

    def empty(req):
        return httpx.Response(200, json=_ok("  "), request=req)

    with pytest.raises(BadOutput, match="empty model response"):
        _agent(empty).run("ANALYSE", "m", {})


def test_openai_chat_protocol_selects_the_adapter_and_anthropic_stays_the_default():
    gw = {"base_url": BASE, "api_key": FAKE_KEY, "protocol": "openai_chat"}
    chosen = agent_from_gateway(gw, None)
    assert type(chosen) is OpenAIChatAgent and chosen.base_url == BASE
    anthropic = agent_from_gateway({"base_url": "https://anthropic.example", "api_key": FAKE_KEY}, None)
    assert type(anthropic) is ModelAgent


def test_openrouter_base_url_is_normalized():
    from harness.core.config import normalize_model_base_url
    assert normalize_model_base_url("https://openrouter.ai/api/v1/") == BASE
    assert normalize_model_base_url("https://openrouter.ai") == BASE
    assert normalize_model_base_url("https://openrouter.ai/api/v1/chat/completions") == BASE
    seen = {}

    def handler(req):
        seen["url"] = str(req.url)
        return httpx.Response(200, json=_ok(), request=req)

    OpenAIChatAgent("https://openrouter.ai/api/v1/chat/completions/", FAKE_KEY, transport=httpx.MockTransport(handler)).run("ANALYSE", "m", {})
    assert seen["url"] == f"{BASE}/chat/completions"


def test_forbidden_is_not_retried():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(403, json={"error": {"message": "forbidden"}}, request=req)

    with pytest.raises(ProviderError) as exc:
        _agent(handler, sleep=lambda s: None).run("ANALYSE", "provider/strong-model", {})
    assert exc.value.category == "forbidden" and exc.value.status == 403 and calls["n"] == 1


def test_request_timeout_status_is_retried_then_fails():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(408, json={"error": {"message": "timeout"}}, request=req)

    with pytest.raises(ProviderError) as exc:
        _agent(handler, sleep=lambda s: None).run("ANALYSE", "provider/strong-model", {})
    assert exc.value.category == "provider_timeout" and calls["n"] == 3


def test_provider_5xx_is_retried_then_fails():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(503, json={"error": {"message": "unavailable"}}, request=req)

    with pytest.raises(ProviderError) as exc:
        _agent(handler, sleep=lambda s: None).run("ANALYSE", "provider/strong-model", {})
    assert exc.value.category == "provider_unavailable" and exc.value.status == 503 and calls["n"] == 3


def test_missing_usage_is_not_costed_as_zero():
    def handler(req):
        return httpx.Response(200, json={"choices": [{"message": {"content": ANALYSE}}]}, request=req)

    result = _agent(handler).run("ANALYSE", "provider/strong-model", {"order": 1})
    assert result.cost_basis == "unknown" and result.cost_usd > 0


def test_anthropic_adapter_still_posts_messages_with_x_api_key():
    seen = {}

    def handler(req):
        seen["url"] = str(req.url)
        seen["xapi"] = req.headers.get("x-api-key")
        seen["auth"] = req.headers.get("authorization")
        seen["version"] = req.headers.get("anthropic-version")
        return httpx.Response(200, json={"content": [{"type": "text", "text": ANALYSE}], "usage": {"input_tokens": 1, "output_tokens": 2}}, request=req)

    ModelAgent("https://anthropic.example", FAKE_KEY, transport=httpx.MockTransport(handler)).run("ANALYSE", "claude", {})
    assert seen["url"] == "https://anthropic.example/v1/messages"
    assert seen["xapi"] == FAKE_KEY and seen["auth"] is None and seen["version"] == "2023-06-01"
