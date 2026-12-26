"""Operator service: liveness, readiness, authenticated kill switch and read-only reports.

Local simulation mode needs no external service: SQLite file, scripted model provider, sandbox mail/calendar.
Configuration comes from the environment (see .env.example); nothing secret has a default.
"""
import hmac
import logging
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, Field

from operator_agent.observability.jsonlog import setup_logging
from operator_agent.observability.reports import all_reports

log = logging.getLogger("operator_agent.api")


@dataclass
class Settings:
    db: str = field(default="operator.db", repr=False)    # SQLite path, PostgreSQL URL, or libpq key/value string (may contain a password: never repr/log it)
    pg_schema: str = "operator"
    admin_token: str = field(default="", repr=False)       # required for /admin/*; empty means the admin API is disabled (fail closed)
    mode: str = "simulation"           # only "simulation" exists: mail, calendar and the market are sandboxes (the model is chosen separately, below)
    model_provider: str = "scripted"   # "live" or "scripted". This code default exists so tests can build Settings(); from_env has NO default: unset refuses to start
    log_level: str = "INFO"
    loop_interval_s: float = 0.0       # seconds between worker cycles (ingest, heartbeat when due, tick); 0 = no background loop (restart recovery still runs at start-up)
    heartbeat_every_s: float = 300.0
    relay_url: str = ""                  # OPERATOR_RELAY_URL; the relay skeleton (health and probe only) runs only when BOTH url and key are set
    relay_key: str = field(default="", repr=False)    # OPERATOR_RELAY_KEY (secret; never logged or returned)

    @classmethod
    def from_env(cls) -> "Settings":
        g = os.environ.get
        db = g("OPERATOR_DB", "operator.db")
        if g("OPERATOR_PG_HOST"):                          # separate fields: the password may contain any character (no URL escaping needed)
            from psycopg.conninfo import make_conninfo
            db = make_conninfo(host=g("OPERATOR_PG_HOST"), port=g("OPERATOR_PG_PORT", "5432"), user=g("OPERATOR_PG_USER", "operator"),
                               password=g("OPERATOR_PG_PASSWORD") or None, dbname=g("OPERATOR_PG_DBNAME", "operator"))
        return cls(db=db, pg_schema=g("OPERATOR_PG_SCHEMA", "operator"), admin_token=g("OPERATOR_ADMIN_TOKEN", ""), mode=g("OPERATOR_MODE", "simulation"), model_provider=g("OPERATOR_MODEL_PROVIDER", ""),
                   log_level=g("OPERATOR_LOG_LEVEL", "INFO"), loop_interval_s=float(g("OPERATOR_LOOP_INTERVAL_SECONDS", "30")),
                   heartbeat_every_s=float(g("OPERATOR_HEARTBEAT_SECONDS", "300")),
                   relay_url=g("OPERATOR_RELAY_URL", ""), relay_key=g("OPERATOR_RELAY_KEY", ""))

    @property
    def is_postgres(self) -> bool:
        return self.db.startswith(("postgresql://", "postgres://")) or "host=" in self.db


class StartupError(RuntimeError):
    pass


def open_db(s: Settings):
    if s.is_postgres:
        from operator_agent.db import PgDb
        return PgDb(s.db, s.pg_schema)
    from operator_agent.db import OpDb
    return OpDb(s.db)


def startup_checks(s: Settings, db, system) -> dict:
    """Fail fast: a service that cannot prove its registries, schema and policy are sound must not start."""
    if s.mode != "simulation":
        raise StartupError(f"OPERATOR_MODE={s.mode!r} is not supported; only 'simulation' is implemented")
    checks = {}
    db.one("SELECT 1")
    checks["database"] = "ok"
    n = db.one("SELECT COUNT(*) FROM op_schema_version")[0]
    if not n:
        raise StartupError("no migrations applied")
    from operator_agent.db import MIGRATIONS
    expected = len(list(MIGRATIONS.glob("*.sql")))
    if n != expected:
        raise StartupError(f"{n} migrations applied but {expected} exist")
    checks["migrations"] = n
    checks["backend"] = db.backend
    if not system.owner or not system.products or not system.agents:
        raise StartupError("owner, products and agents registries must be non-empty")
    checks["registries"] = {"products": len(system.products), "agents": len(system.agents)}
    checks["admin_api"] = "enabled" if s.admin_token else "disabled (OPERATOR_ADMIN_TOKEN not set)"
    return checks


class OwnerChangeBody(BaseModel):
    kind: Literal["owner", "product"]
    entry_id: str | None = Field(default=None, max_length=100)
    entry: dict | None = None            # the whole new entry, or ...
    changes: dict | None = None          # ... a partial update (objects merge, lists such as approved_prices are replaced whole)
    reason: str = Field(min_length=3, max_length=200)


class DecideBody(BaseModel):
    approve: bool
    reason: str = Field(default="", max_length=200)


class KillBody(BaseModel):
    engaged: bool
    reason: str = Field(min_length=3, max_length=200)


def create_app(settings: Settings | None = None, db=None, model_transport=None) -> FastAPI:       # model_transport: test hook, an httpx transport for the live provider
    s = settings or Settings.from_env()
    state: dict = {"ready": False, "draining": False, "checks": {}}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_logging(s.log_level)
        from operator_agent.assemble import build
        own_db = db is None
        d = db if db is not None else open_db(s)
        from operator_agent.provider_select import ProviderConfigError, resolve_provider
        try:
            provider, model_info = resolve_provider(s.model_provider, transport=model_transport)       # explicit choice; no default, no fallback
        except ProviderConfigError as e:
            if own_db:
                d.conn.close()
            raise StartupError(str(e)) from None
        system = build(d, provider=provider)
        if hasattr(provider, "agents"):
            provider.agents = system.agents                  # the live contract is built from the agents' registry entries (tools); same dict, so registry reloads show up
        state["checks"] = startup_checks(s, d, system)
        state["checks"]["model"] = model_info
        from operator_agent.worker import Worker
        worker = Worker(system, s.loop_interval_s, s.heartbeat_every_s)
        state["checks"]["recovery"] = worker.recover()           # restart recovery BEFORE the service reports ready
        app.state.system, app.state.db, app.state.worker = system, d, worker
        worker.start()                                          # no-op when the interval is 0
        relay = None
        if s.relay_url or s.relay_key:
            if not (s.relay_url and s.relay_key):
                worker.stop()
                if own_db:
                    d.conn.close()
                raise StartupError("OPERATOR_RELAY_URL and OPERATOR_RELAY_KEY must be set together")
            from operator_agent.policy.engine import POLICY_VERSION
            def relay_health():                                 # read-only, no secrets
                k = d.one("SELECT engaged FROM op_kill_switch WHERE id=1")
                return {"status": "ok", "mode": s.mode, "policy_version": POLICY_VERSION, "kill_switch_engaged": bool(k[0]),
                        "model": {x: state["checks"].get("model", {}).get(x) for x in ("provider", "model", "language_model")}, "loop": dict(worker.status)}
            from operator_agent.relay import OperatorRelay
            from operator_agent.services.market_session import MarketSession
            market = MarketSession(system, approval_poller=True)
            app.state.market = market
            from operator_agent.services.webhook_inbox import accept_webhook
            relay = OperatorRelay(s.relay_url, s.relay_key, relay_health, handlers=market.handlers(), webhook_store=lambda wid, record: accept_webhook(d, wid, record))
            relay.start()
        app.state.relay = relay
        state["ready"] = True
        log.info("operator started", extra={"fields": {"checks": state["checks"]}})
        try:
            yield
        finally:
            state["ready"] = False; state["draining"] = True       # stop reporting ready first so a balancer drains us
            if relay is not None:
                relay.stop()
            worker.stop()
            log.info("operator shutting down")
            if hasattr(provider, "client"):
                try:
                    provider.client.close()
                except Exception:
                    log.exception("model client close failed")
            if own_db:
                try:
                    d.conn.close()
                except Exception:
                    log.exception("db close failed")

    app = FastAPI(title="Operator Agent", lifespan=lifespan)

    def admin(authorization: str | None = Header(default=None)):
        if not s.admin_token:
            raise HTTPException(503, "admin API disabled: OPERATOR_ADMIN_TOKEN is not configured")
        supplied = authorization[7:] if authorization and authorization.lower().startswith("bearer ") else ""
        if not hmac.compare_digest(supplied.encode(), s.admin_token.encode()):
            log.warning("admin auth failed")
            raise HTTPException(401, "invalid or missing bearer token", headers={"WWW-Authenticate": "Bearer"})

    @app.get("/healthz")
    def healthz():
        return {"status": "alive"}

    @app.get("/readyz")
    def readyz():
        if not state["ready"]:
            raise HTTPException(503, "not ready")
        try:
            app.state.db.one("SELECT 1")
        except Exception:
            raise HTTPException(503, "database unavailable")
        model = dict(state["checks"].get("model", {}))
        b = getattr(app.state.system.provider, "budget", None)
        if b is not None:
            model["usage"] = {"calls": b.calls, "usd": round(b.usd, 6), "hard_limit_reached": b.calls >= b.max_calls or b.usd >= b.max_usd}
        return {"status": "ready", "mode": s.mode, "model": model, "checks": state["checks"],
                "loop": dict(app.state.worker.status, interval_s=s.loop_interval_s, pending_owner_changes=app.state.worker.pending_count()),
                "relay": app.state.relay.status() if app.state.relay is not None else {"enabled": False}}

    @app.get("/admin/world-discovery", dependencies=[Depends(admin)])
    def world_discovery():
        from operator_agent.services.world_discovery import latest
        return latest(app.state.db) or {"state": "none"}                   # tool names/schemas and the Owner Brief as the world returned them (credential keys removed)

    @app.get("/admin/kill-switch", dependencies=[Depends(admin)])
    def get_kill():
        r = app.state.db.one("SELECT engaged, reason, changed_at FROM op_kill_switch WHERE id=1")
        return {"engaged": bool(r[0]), "reason": r[1], "changed_at": r[2]}

    @app.post("/admin/kill-switch", dependencies=[Depends(admin)])
    def set_kill(body: KillBody):
        app.state.system.policy.set_kill(body.engaged, body.reason)    # audited by the policy engine
        log.warning("kill switch changed", extra={"fields": {"engaged": body.engaged}})
        return get_kill()

    @app.get("/admin/approvals", dependencies=[Depends(admin)])
    def pending_approvals():
        from operator_agent.services.owner import OwnerConsole
        sysm = app.state.system
        return {"pending": OwnerConsole(sysm.policy, sysm.bus).pending()}

    @app.post("/admin/approvals/{approval_id}/decide", dependencies=[Depends(admin)])
    def decide_approval(approval_id: str, body: DecideBody):
        """The owner's decision. Approving only records it and queues the `owner_approval` event: the worker (or a tick) executes the action, re-checking every hard rule."""
        from operator_agent.services.owner import OwnerConsole
        sysm = app.state.system
        try:
            st = OwnerConsole(sysm.policy, sysm.bus).decide(approval_id, body.approve, body.reason, by="owner-admin-api")
        except KeyError:
            raise HTTPException(404, "unknown approval")
        except ValueError as e:
            raise HTTPException(409, str(e))
        log.warning("approval decided", extra={"fields": {"approval_id": approval_id, "status": st}})
        return {"approval_id": approval_id, "status": st}

    @app.get("/admin/registry/{kind}/{entry_id}", dependencies=[Depends(admin)])
    def get_registry_entry(kind: str, entry_id: str):
        """The owner or product entry now in force, with its version."""
        from operator_agent.services.owner_change import OwnerChangeError, current
        try:
            return current(app.state.system, kind, entry_id, app.state.worker)
        except OwnerChangeError as e:
            raise HTTPException(e.status, str(e))

    @app.post("/admin/owner-change", dependencies=[Depends(admin)])
    def owner_change(body: OwnerChangeBody, response: Response):
        """The owner changes a rule, limit, budget, goal or price. Validated, versioned and published at once. Applied now if no worker cycle is running (200, status
        `applied`); otherwise at the running cycle's next task boundary (202, status `pending`). The next run after that uses it."""
        from operator_agent.services.owner_change import OwnerChangeError, apply_owner_change
        try:
            out = apply_owner_change(app.state.system, app.state.worker, body.kind, body.entry_id, body.entry, body.changes, body.reason)
        except OwnerChangeError as e:
            raise HTTPException(e.status, str(e))
        if out["status"] == "pending":
            response.status_code = 202
        log.warning("owner change " + out["status"], extra={"fields": out})
        return out

    @app.get("/admin/reports", dependencies=[Depends(admin)])
    def reports():
        return all_reports(app.state.db)

    return app


def default_app() -> FastAPI:
    return create_app()


