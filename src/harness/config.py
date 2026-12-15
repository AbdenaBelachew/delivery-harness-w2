"""Configuration from Sim Hours-supplied environment variables. No hardcoded endpoints."""
import os
from dataclasses import dataclass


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
        return cls(
            openai_base_url=e.get("SIMHOURS_MODEL_OPENAI_BASE_URL", ""),
            anthropic_base_url=e.get("SIMHOURS_MODEL_ANTHROPIC_BASE_URL", ""),
            model_api_key=e.get("SIMHOURS_MODEL_API_KEY", ""),
            budget_usd=float(e.get("SIMHOURS_BUDGET_USD", "0") or 0),
            git_remote=e.get("SIMHOURS_GIT_REMOTE", ""),
            workdir=e.get("SIMHOURS_WORKDIR", "./workdir"),
            port=int(e.get("PORT", "8080")),
            registration_secret=e.get("HARNESS_REGISTRATION_SECRET", ""),
            public_url=e.get("HARNESS_PUBLIC_URL", ""),
            relay_url=e.get("HARNESS_RELAY_URL", "") or e.get("SIMHOURS_RELAY_URL", ""),
            relay_key=e.get("HARNESS_RELAY_KEY", "") or e.get("SIMHOURS_RELAY_KEY", ""),
        )
