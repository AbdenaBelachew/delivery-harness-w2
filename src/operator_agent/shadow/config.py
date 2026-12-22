"""Reads the model settings a shadow run needs from the environment and a .env file (the real environment wins). Nothing is exported globally,
and the API key never leaves LiveConfig (its repr hides it)."""
import os
import re
from pathlib import Path

KEYS = ("SIMHOURS_MODEL_OPENAI_BASE_URL", "SIMHOURS_MODEL_API_KEY", "HARNESS_MODEL_CHEAP", "HARNESS_MODEL_PRICES", "OPERATOR_LIVE_MODEL", "OPERATOR_LIVE_TIMEOUT_S", "OPERATOR_LIVE_RETRIES")


def model_env(env_file: Path | str = ".env", environ=None) -> dict:
    environ = os.environ if environ is None else environ
    out: dict = {}
    p = Path(env_file)
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\s*([A-Z0-9_]+)\s*=(.*)$", line)
            if m and m.group(1) in KEYS and not line.lstrip().startswith("#"):
                v = m.group(2).strip()
                out[m.group(1)] = v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'" else v
    for k in KEYS:
        if k in environ:
            out[k] = environ[k]
    return out
