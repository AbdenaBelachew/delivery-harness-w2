"""One-command launcher: reads the operator's own settings from a .env file and starts the service.

    python scripts/run_operator.py              # start on 127.0.0.1:8090
    python scripts/run_operator.py --check      # connect, migrate, verify, exit (no server)

Only OPERATOR_* keys are read from the file (the Week 2 keys in the same file are ignored). Variables already set in the real environment win over
the file. Secrets are never printed. Lines are `KEY=value`; a whole-line `#` comment is skipped, and a `#` inside a value is kept (passwords may contain it)."""
import argparse
import os
import re
import sys
from pathlib import Path

_LINE = re.compile(r"^\s*(OPERATOR_[A-Z0-9_]+)\s*=(.*)$")
SECRET_KEYS = ("PASSWORD", "TOKEN")
# Read from the file ONLY when OPERATOR_MODEL_PROVIDER=live (the live model gateway needs them); otherwise the Week 2 keys in the same file stay ignored.
_MODEL_LINE = re.compile(r"^\s*(SIMHOURS_MODEL_OPENAI_BASE_URL|SIMHOURS_MODEL_API_KEY|HARNESS_MODEL_CHEAP|HARNESS_MODEL_PRICES)\s*=(.*)$")


def load_env_file(path) -> dict:
    out: dict = {}
    p = Path(path)
    if not p.exists():
        return out
    lines = p.read_text(encoding="utf-8").splitlines()
    parse = lambda m: (m.group(1), (lambda v: v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'" else v)(m.group(2).strip()))
    for line in lines:
        if line.lstrip().startswith("#"):
            continue
        m = _LINE.match(line)
        if m:
            k, v = parse(m); out[k] = v
    if out.get("OPERATOR_MODEL_PROVIDER", "").strip().lower() == "live":
        for line in lines:
            m = None if line.lstrip().startswith("#") else _MODEL_LINE.match(line)
            if m:
                k, v = parse(m)
                if v:
                    out[k] = v
    return out


def apply_env(values: dict, environ=None) -> list[str]:
    """Real environment variables win; returns the names that were taken from the file."""
    environ = os.environ if environ is None else environ
    used = []
    for k, v in values.items():
        if k not in environ:
            environ[k] = v; used.append(k)
    return sorted(used)


def summary(environ=None) -> list[str]:
    """Human-readable settings, secrets reduced to set/unset."""
    environ = os.environ if environ is None else environ
    from operator_agent.api.app import Settings
    s = Settings.from_env()
    lines = [f"database : {'PostgreSQL ' + environ.get('OPERATOR_PG_HOST', '') + ':' + environ.get('OPERATOR_PG_PORT', '5432') + ' / ' + environ.get('OPERATOR_PG_DBNAME', 'operator') + ' (schema ' + s.pg_schema + ')' if environ.get('OPERATOR_PG_HOST') else ('PostgreSQL (OPERATOR_DB url, schema ' + s.pg_schema + ')' if s.is_postgres else 'SQLite file ' + s.db)}"]
    lines.append(f"admin API: {'enabled (bearer token set)' if s.admin_token else 'DISABLED (OPERATOR_ADMIN_TOKEN is empty)'}")
    lines.append(f"mode     : {s.mode}")
    mp = (s.model_provider or "").strip().lower()
    key_set = bool(environ.get("SIMHOURS_MODEL_API_KEY"))
    if not mp:
        from operator_agent.models.live import LiveConfig
        try:
            LiveConfig.from_env(environ)
            mp = "inferred-live"
        except ValueError:
            pass
    lines.append("model    : " + {"live": "live (real model gateway; key " + ("set" if key_set else "NOT SET") + ")",
                                  "inferred-live": "live, INFERRED (OPERATOR_MODEL_PROVIDER is not set but the gateway settings are complete; key set)",
                                  "scripted": "scripted TEST DOUBLE (no language model)",
                                  "": "NOT CHOSEN: set OPERATOR_MODEL_PROVIDER=live or scripted, or complete the live gateway settings (the service will refuse to start)"}.get(mp, f"INVALID {mp!r}"))
    return lines


def check() -> dict:
    """Connect, apply migrations, load the registries, run the start-up checks, close. Same steps as the service start-up."""
    from operator_agent.api.app import Settings, open_db, startup_checks
    from operator_agent.assemble import build
    from operator_agent.provider_select import ProviderConfigError, resolve_provider
    from operator_agent.api.app import StartupError
    s = Settings.from_env()
    try:
        provider, info = resolve_provider(s.model_provider)
    except ProviderConfigError as e:
        raise StartupError(str(e)) from None
    db = open_db(s)
    try:
        return {**startup_checks(s, db, build(db, provider=provider)), "model": info}
    finally:
        try:
            db.conn.close()
        except Exception:
            pass


def main(argv=None, default_env: Path | None = None) -> int:
    import functools
    print = functools.partial(__builtins__["print"] if isinstance(__builtins__, dict) else __builtins__.print, flush=True)     # summary appears before the server log even when output is piped
    ap = argparse.ArgumentParser(description="Start the Operator Agent service from a .env file.")
    ap.add_argument("--env-file", default=str(default_env or Path(".env")), help="settings file (default: .env)")
    ap.add_argument("--host", default=None, help="bind address (default 127.0.0.1, or OPERATOR_HOST)")
    ap.add_argument("--port", type=int, default=None, help="port (default 8090, or OPERATOR_PORT)")
    ap.add_argument("--check", action="store_true", help="connect, migrate and verify, then exit without starting the server")
    a = ap.parse_args(argv)
    ef = Path(a.env_file)
    used = apply_env(load_env_file(ef))
    print(f"settings file: {ef} ({'found, ' + str(len(used)) + ' OPERATOR_* value(s) used' if ef.exists() else 'not found: using the environment only'})")
    for line in summary():
        print("  " + line)
    host = a.host or os.environ.get("OPERATOR_HOST", "127.0.0.1")
    port = a.port or int(os.environ.get("OPERATOR_PORT", "8090"))
    try:
        if a.check:
            print("checks   :", check())
            return 0
        import uvicorn
        print(f"starting on http://{host}:{port}  (health: /healthz, readiness: /readyz, Ctrl+C to stop)")
        uvicorn.run("operator_agent.api.app:default_app", factory=True, host=host, port=port, log_level=os.environ.get("OPERATOR_LOG_LEVEL", "info").lower())
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as e:                                   # connection errors never include the password; print the type and the first line only
        print(f"could not start: {type(e).__name__}: {str(e).splitlines()[0][:200]}", file=sys.stderr)
        return 1
