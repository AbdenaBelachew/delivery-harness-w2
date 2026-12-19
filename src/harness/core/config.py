"""Configuration from Sim Hours-supplied environment variables. No hardcoded endpoints."""
import os
from dataclasses import dataclass
from urllib.parse import urlparse, urlunparse


@dataclass(frozen=True)
class Config:
    openai_base_url: str
    anthropic_base_url: str
    model_api_key: str
    budget_usd: float
    git_remote: str
    workdir: str
    port: int
    registration_secret: str
    public_url: str = ""
    relay_url: str = ""    # https://<sim-hours-host>/api/mcp/relay
    relay_key: str = ""    # swrelay.v1.… (secret; never logged)

    @classmethod
    def from_env(cls) -> "Config":
        e = os.environ
        raw_budget = e.get("SIMHOURS_BUDGET_USD", "0") or "0"
        try:
            budget = float(raw_budget)
        except ValueError as exc:
            raise ValueError("SIMHOURS_BUDGET_USD must be a number") from exc
        return cls(
            openai_base_url=normalize_model_base_url(e.get("SIMHOURS_MODEL_OPENAI_BASE_URL", "")),
            anthropic_base_url=normalize_model_base_url(e.get("SIMHOURS_MODEL_ANTHROPIC_BASE_URL", "")),
            model_api_key=e.get("SIMHOURS_MODEL_API_KEY", ""),
            budget_usd=budget,
            git_remote=e.get("SIMHOURS_GIT_REMOTE", ""),
            workdir=e.get("SIMHOURS_WORKDIR", "./workdir"),
            port=int(e.get("PORT", "8080")),
            registration_secret=e.get("HARNESS_REGISTRATION_SECRET", ""),
            public_url=e.get("HARNESS_PUBLIC_URL", ""),
            relay_url=e.get("HARNESS_RELAY_URL", "") or e.get("SIMHOURS_RELAY_URL", ""),
            relay_key=e.get("HARNESS_RELAY_KEY", "") or e.get("SIMHOURS_RELAY_KEY", ""),
        )


def normalize_model_base_url(url: str) -> str:
    """Strip a trailing slash and a pasted completions suffix. OpenRouter hosts get /api/v1 when the path is empty."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    path = (parsed.path or "").rstrip("/")
    if path.lower().endswith("/chat/completions"):
        path = path[: -len("/chat/completions")]
    host = (parsed.hostname or "").lower()
    if host == "openrouter.ai" or host.endswith(".openrouter.ai"):
        if path in ("", "/"):
            path = "/api/v1"
        elif path == "/api":
            path = "/api/v1"
    return urlunparse((parsed.scheme, parsed.netloc, path.rstrip("/"), "", "", "")).rstrip("/")
