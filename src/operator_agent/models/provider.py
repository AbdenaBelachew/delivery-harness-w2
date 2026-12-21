"""Model provider abstraction. Providers return usage. cost_basis is 'actual' only if the provider reported a cost; 'estimated' if we applied a configured
rate to token counts; 'unavailable' otherwise. Nothing is fabricated: ScriptedProvider is a deterministic TEST DOUBLE, not a language model."""
import json
from dataclasses import dataclass
from typing import Callable, Protocol


@dataclass
class ModelRequest:
    run_id: str
    agent_id: str
    model: str
    messages: list[dict]
    config: dict


@dataclass
class ModelResponse:
    content: str
    tokens_in: int | None
    tokens_out: int | None
    cost_usd: float | None
    cost_basis: str           # actual | estimated | unavailable
    provider: str
    model: str


class ModelProvider(Protocol):
    name: str
    def complete(self, req: ModelRequest) -> ModelResponse: ...


def _est(x) -> int:
    s = x if isinstance(x, str) else json.dumps(x, default=str)
    return (len(s) + 3) // 4


class ScriptedProvider:
    """TEST DOUBLE. `brains` maps agent_id -> function(payload_dict) -> output_dict. Token counts are estimates; cost is estimated only when rates are configured."""
    name = "scripted-test-double"

    def __init__(self, brains: dict[str, Callable[[dict], dict]], usd_per_1k_in: float | None = None, usd_per_1k_out: float | None = None):
        self.brains, self.rin, self.rout = brains, usd_per_1k_in, usd_per_1k_out
        self.calls = 0

    def complete(self, req: ModelRequest) -> ModelResponse:
        self.calls += 1
        payload = json.loads(req.messages[-1]["content"])
        out = json.dumps(self.brains[req.agent_id](payload), sort_keys=True)
        ti, to = _est(req.messages), _est(out)
        cost = (ti / 1000 * self.rin + to / 1000 * self.rout) if self.rin is not None and self.rout is not None else None
        return ModelResponse(out, ti, to, cost, "estimated" if cost is not None else "unavailable", self.name, req.model)


class OpenAICompatProvider:
    """Live adapter for any OpenAI-compatible /chat/completions endpoint. UNVERIFIED against a live service (no key was available when written);
    parsing is covered with a mocked transport only. Cost: provider-reported if present, else estimated from configured rates, else unavailable."""
    name = "openai-compatible"

    def __init__(self, base_url: str, api_key: str, client=None, rates: dict[str, tuple[float, float]] | None = None):
        import httpx
        self.base, self.key, self.rates = base_url.rstrip("/"), api_key, rates or {}
        self.client = client or httpx.Client(timeout=60, follow_redirects=False)

    def complete(self, req: ModelRequest) -> ModelResponse:
        r = self.client.post(self.base + "/chat/completions", headers={"Authorization": f"Bearer {self.key}"},
                             json={"model": req.model, "messages": req.messages, "response_format": {"type": "json_object"}, **req.config})
        r.raise_for_status()
        j = r.json()
        u = j.get("usage") or {}
        ti, to = u.get("prompt_tokens"), u.get("completion_tokens")
        cost, basis = u.get("cost"), "actual"
        if cost is None:
            rate = self.rates.get(req.model)
            if rate and ti is not None and to is not None:
                cost, basis = ti / 1e6 * rate[0] + to / 1e6 * rate[1], "estimated"
            else:
                cost, basis = None, "unavailable"
        return ModelResponse(j["choices"][0]["message"]["content"], ti, to, cost, basis, self.name, j.get("model", req.model))
