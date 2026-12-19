"""Harness-owned world helper. Mocked/offline only; not a live Sim Hours MCP call."""
import os
from harness.delivery.world_mcp import HELPER


def test_helper_stays_offline_without_app_credentials(monkeypatch):
    monkeypatch.delenv("WORLD_MCP_URL", raising=False)
    monkeypatch.delenv("WORLD_APP_TOKEN", raising=False)
    ns = {}
    exec(HELPER, ns)
    assert ns["available"]() is False
    try:
        ns["call_tool"]("view")
        raise AssertionError("expected WorldUnavailable")
    except ns["WorldUnavailable"]:
        pass


def test_helper_source_never_reads_factory_or_model_secrets():
    assert "factory_token" not in HELPER
    assert "SIMHOURS_MODEL_API_KEY" not in HELPER
    assert "WORLD_APP_TOKEN" in HELPER and "WORLD_MCP_URL" in HELPER
