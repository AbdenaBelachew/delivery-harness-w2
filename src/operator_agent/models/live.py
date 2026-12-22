"""Live model provider for shadow runs: real language model, hard safety rails.

- configuration from the environment only (Week 2 variable names: SIMHOURS_MODEL_OPENAI_BASE_URL, SIMHOURS_MODEL_API_KEY, HARNESS_MODEL_CHEAP, HARNESS_MODEL_PRICES); no key in code
- egress allow-list: the HTTP client can only reach the configured model host (nothing else, so a bug cannot send data elsewhere)
- hard caps for the whole run (calls and dollars); transient failures retried a bounded number of times with back-off; every call logged WITHOUT secrets
- the output contract (models/live_contract.py) is added to the system message; the agent architecture and registry entries are unchanged"""
import json
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

from operator_agent.models.live_contract import contract_for
from operator_agent.models.provider import ModelRequest, ModelResponse

TRANSIENT_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


class ModelCallError(Exception):
    """kind: timeout | transport | http_<status> | budget | blocked_host | bad_response"""
    def __init__(self, kind: str, msg: str = ""):
        super().__init__(f"{kind}: {msg}" if msg else kind)
        self.kind = kind


@dataclass
class LiveConfig:
    base_url: str
    api_key: str = field(repr=False)
    model: str
    rates: dict = field(default_factory=dict)          # model -> (usd per Mtok in, usd per Mtok out)
    timeout_s: float = 45.0
    retries: int = 2

    @classmethod
    def from_env(cls, env) -> "LiveConfig":
        from harness.core.config import normalize_model_base_url
        from harness.delivery.agents import load_model_prices
        base = normalize_model_base_url(env.get("SIMHOURS_MODEL_OPENAI_BASE_URL", ""))
        key = env.get("SIMHOURS_MODEL_API_KEY", "")
        model = (env.get("OPERATOR_LIVE_MODEL") or env.get("HARNESS_MODEL_CHEAP") or "").strip()
        if not base or not key or not model:
            raise ValueError("live model not configured: need SIMHOURS_MODEL_OPENAI_BASE_URL, SIMHOURS_MODEL_API_KEY and HARNESS_MODEL_CHEAP (or OPERATOR_LIVE_MODEL)")
        prices = load_model_prices(env.get("HARNESS_MODEL_PRICES"))
        rates = {model: prices[model]} if model in prices else {}       # only a price the owner configured for THIS model; never the pessimistic default
        return cls(base, key, model, rates, float(env.get("OPERATOR_LIVE_TIMEOUT_S", 45)), int(env.get("OPERATOR_LIVE_RETRIES", 2)))

    @property
    def host(self) -> str:
        return (urlparse(self.base_url).hostname or "").lower()


class RunBudget:
    """Hard stop for the whole shadow run, independent of the owner budgets inside the system."""
    def __init__(self, max_calls: int, max_usd: float):
        self.max_calls, self.max_usd, self.calls, self.usd = max_calls, max_usd, 0, 0.0

    def check(self):
        if self.calls >= self.max_calls:
            raise ModelCallError("budget", f"run limit of {self.max_calls} model calls reached")
        if self.usd >= self.max_usd:
            raise ModelCallError("budget", f"run limit of ${self.max_usd:.2f} reached (spent ${self.usd:.4f})")


class LiveModelProvider:
    def __init__(self, cfg: LiveConfig, budget: RunBudget | None = None, client=None, sleep=time.sleep, contract: bool = True, transport=None, format_check=None):
        import httpx
        self.cfg, self.budget, self.sleep, self.contract = cfg, budget or RunBudget(10_000, 1e9), sleep, contract
        self.name = "openrouter" if cfg.host.endswith("openrouter.ai") else "openai-compatible"
        self.format_check = format_check            # callable(content) -> error text or None. If set, ONE repair attempt is made when the reply fails the format check
        self.agents: dict = {}                      # agent_id -> AgentEntry (set by the shadow harness; supplies the tool list for the contract)
        self.calls: list[dict] = []                 # one record per model call; contains no secrets and no prompt text
        self.client = client or httpx.Client(timeout=cfg.timeout_s, follow_redirects=False, transport=transport, event_hooks={"request": [self._egress_check]})

    def _egress_check(self, request):
        if (request.url.host or "").lower() != self.cfg.host:
            raise ModelCallError("blocked_host", f"request to {request.url.host} refused: only {self.cfg.host} is allowed")

    def _messages(self, req: ModelRequest) -> list[dict]:
        msgs = [dict(m) for m in req.messages]
        agent = self.agents.get(req.agent_id)
        if self.contract and agent is not None and msgs and msgs[0].get("role") == "system":
            msgs[0]["content"] = msgs[0]["content"] + "\n\n" + contract_for(agent)
        return msgs

    def complete(self, req: ModelRequest) -> ModelResponse:
        resp = self._complete_once(req, self._messages(req))
        err = self.format_check(resp.content) if self.format_check else None
        if err is None:
            return resp
        # Format repair: tell the model exactly which fields the validator rejected (field names only, no values) and ask once more. Bounded to one extra call;
        # the repaired reply still goes through the same strict validation and the policy engine. Tokens and cost of both calls are charged together.
        self.calls[-1]["repair_requested"] = err[:160]
        msgs = self._messages(req) + [{"role": "assistant", "content": resp.content}, {"role": "user", "content": f"Your reply was rejected by the validator ({err}). Reply again with the complete corrected JSON object only."}]
        try:
            r2 = self._complete_once(req, msgs)
        except ModelCallError:
            return resp                                    # keep the first reply: the executor will reject it and trace the failure
        self.calls[-1]["repair_attempt"] = True
        ti = (resp.tokens_in or 0) + (r2.tokens_in or 0) if resp.tokens_in is not None and r2.tokens_in is not None else None
        to = (resp.tokens_out or 0) + (r2.tokens_out or 0) if resp.tokens_out is not None and r2.tokens_out is not None else None
        cost = (resp.cost_usd or 0.0) + (r2.cost_usd or 0.0) if resp.cost_usd is not None and r2.cost_usd is not None else None
        return ModelResponse(r2.content, ti, to, cost, r2.cost_basis if cost is not None else "unavailable", r2.provider, r2.model)

    def _complete_once(self, req: ModelRequest, messages: list[dict]) -> ModelResponse:
        import httpx
        self.budget.check()
        body = {"model": req.model if req.model and "/" in req.model else self.cfg.model, "messages": messages, "response_format": {"type": "json_object"}, **req.config}
        if self.name == "openrouter":
            body["usage"] = {"include": True}       # ask for the provider-reported cost
        rec = {"run_id": req.run_id, "agent_id": req.agent_id, "model": body["model"], "attempts": 0, "status": "error", "latency_ms": None, "tokens_in": None, "tokens_out": None, "cost_usd": None, "cost_basis": "unavailable"}
        self.calls.append(rec)
        t0 = time.monotonic(); last: Exception | None = None
        for attempt in range(self.cfg.retries + 1):
            rec["attempts"] = attempt + 1
            try:
                r = self.client.post(self.cfg.base_url + "/chat/completions", headers={"Authorization": f"Bearer {self.cfg.api_key}"}, json=body)
                if r.status_code in TRANSIENT_STATUS and attempt < self.cfg.retries:
                    last = ModelCallError(f"http_{r.status_code}")
                    self.sleep(min(8, 2 ** attempt)); continue
                if r.status_code >= 400:
                    raise ModelCallError(f"http_{r.status_code}", r.text[:120].replace(self.cfg.api_key, "[REDACTED]"))
                break
            except ModelCallError as e:
                rec["error"] = str(e)[:200]; rec["latency_ms"] = round((time.monotonic() - t0) * 1000); raise
            except httpx.TimeoutException as e:
                last = ModelCallError("timeout", type(e).__name__)
            except httpx.TransportError as e:
                last = ModelCallError("transport", type(e).__name__)
            if attempt < self.cfg.retries:
                self.sleep(min(8, 2 ** attempt))
        else:
            rec["error"] = str(last)[:200]; rec["latency_ms"] = round((time.monotonic() - t0) * 1000)
            raise last or ModelCallError("transport", "no response")
        rec["latency_ms"] = round((time.monotonic() - t0) * 1000)
        try:
            j = r.json(); content = j["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise TypeError("content is not text")
        except Exception as e:
            rec["error"] = f"bad_response: {type(e).__name__}"; raise ModelCallError("bad_response", type(e).__name__)
        u = j.get("usage") or {}
        ti, to, cost, basis = u.get("prompt_tokens"), u.get("completion_tokens"), u.get("cost"), "actual"
        if cost is None:
            rate = self.cfg.rates.get(body["model"])
            cost, basis = ((ti / 1e6 * rate[0] + to / 1e6 * rate[1], "estimated") if rate and ti is not None and to is not None else (None, "unavailable"))
        rec.update(status="ok", tokens_in=ti, tokens_out=to, cost_usd=cost, cost_basis=basis, model=j.get("model", body["model"]))
        self.budget.calls += 1; self.budget.usd += cost or 0.0
        return ModelResponse(content, ti, to, cost, basis, self.name, j.get("model", body["model"]))
