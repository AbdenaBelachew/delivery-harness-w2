"""Manual OpenRouter smoke test. Never imported by pytest.

Run only when a paid request is explicitly authorized:
  $env:OPENROUTER_SMOKE = "1"
  py scripts/openrouter_smoke.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from harness.core.config import Config
from harness.delivery.agents import OpenAIChatAgent


def main() -> int:
    if os.environ.get("OPENROUTER_SMOKE") != "1":
        print("refusing: set OPENROUTER_SMOKE=1 to authorize one live OpenRouter request")
        return 2
    cfg = Config.from_env()
    model = (os.environ.get("HARNESS_MODEL_CHEAP") or "").strip()
    if not cfg.openai_base_url or not cfg.model_api_key or not model:
        print("missing SIMHOURS_MODEL_OPENAI_BASE_URL, SIMHOURS_MODEL_API_KEY, or HARNESS_MODEL_CHEAP")
        return 2
    agent = OpenAIChatAgent(cfg.openai_base_url, cfg.model_api_key)
    result = agent.run("ANALYSE", model, {"smoke": True})
    print(f"ok model={result.model} tokens_in={result.tokens_in} tokens_out={result.tokens_out} cost_basis={result.cost_basis}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
