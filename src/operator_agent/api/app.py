"""Operator service: liveness, readiness, authenticated kill switch and read-only reports.

Local simulation mode needs no external service: SQLite file, scripted model provider, sandbox mail/calendar.
Configuration comes from the environment (see .env.example); nothing secret has a default.
"""
import hmac
import logging
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from operator_agent.observability.jsonlog import setup_logging
from operator_agent.observability.reports import all_reports

log = logging.getLogger("operator_agent.api")


@dataclass
class Settings:
    db: str = field(default="operator.db", repr=False)    # SQLite path, PostgreSQL URL, or libpq key/value string (may contain a password: never repr/log it)
    pg_schema: str = "operator"
    admin_token: str = field(default="", repr=False)       # required for /admin/*; empty means the admin API is disabled (fail closed)
    mode: str = "simulation"           # only "simulation" exists: the live model adapter is not wired into this service
    log_level: str = "INFO"

    @classmethod
    def from_env(cls) -> "Settings":
        g = os.environ.get
        db = g("OPERATOR_DB", "operator.db")
        if g("OPERATOR_PG_HOST"):                          # separate fields: the password may contain any character (no URL escaping needed)
            from psycopg.conninfo import make_conninfo
            db = make_conninfo(host=g("OPERATOR_PG_HOST"), port=g("OPERATOR_PG_PORT", "5432"), user=g("OPERATOR_PG_USER", "operator"),
                               password=g("OPERATOR_PG_PASSWORD") or None, dbname=g("OPERATOR_PG_DBNAME", "operator"))
        return cls(db=db, pg_schema=g("OPERATOR_PG_SCHEMA", "operator"), admin_token=g("OPERATOR_ADMIN_TOKEN", ""), mode=g("OPERATOR_MODE", "simulation"),
                   log_level=g("OPERATOR_LOG_LEVEL", "INFO"))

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


class KillBody(BaseModel):
    engaged: bool
    reason: str = Field(min_length=3, max_length=200)


def create_app(settings: Settings | None = None, db=None) -> FastAPI:
    s = settings or Settings.from_env()
    state: dict = {"ready": False, "draining": False, "checks": {}}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_logging(s.log_level)
        from operator_agent.assemble import build
        own_db = db is None
        d = db if db is not None else open_db(s)
        system = build(d)
        state["checks"] = startup_checks(s, d, system)
        app.state.system, app.state.db = system, d
        state["ready"] = True
        log.info("operator started", extra={"fields": {"checks": state["checks"]}})
        try:
            yield
        finally:
            state["ready"] = False; state["draining"] = True       # stop reporting ready first so a balancer drains us
            log.info("operator shutting down")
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
        return {"status": "ready", "mode": s.mode, "checks": state["checks"]}

    @app.get("/admin/kill-switch", dependencies=[Depends(admin)])
    def get_kill():
        r = app.state.db.one("SELECT engaged, reason, changed_at FROM op_kill_switch WHERE id=1")
        return {"engaged": bool(r[0]), "reason": r[1], "changed_at": r[2]}

    @app.post("/admin/kill-switch", dependencies=[Depends(admin)])
    def set_kill(body: KillBody):
        app.state.system.policy.set_kill(body.engaged, body.reason)    # audited by the policy engine
        log.warning("kill switch changed", extra={"fields": {"engaged": body.engaged}})
        return get_kill()

    @app.get("/admin/reports", dependencies=[Depends(admin)])
    def reports():
        return all_reports(app.state.db)

    return app


def default_app() -> FastAPI:
    return create_app()


