"""Factory Front Door. ALL request/response shapes below are ASSUMPTIONS (official Factory contract v1 not available):
POST /describe, /submit_order, /order_status, /deliver with JSON bodies; every call authenticated (bearer + HMAC).
Status codes: 401 auth, 400 validation, 404 unknown order, 200 otherwise (delivery outcome is in body.status)."""
import json
import logging
import time

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request

from .auth import AuthError, verify
from .config import Config
from .db import Db, utcnow
from .idempotency import IdempotencyStore
from .registry import Registry

log = logging.getLogger("harness")
ORDER_STATES = ("queued", "discovering", "building", "testing", "deploying", "live", "failed")
DELIVERY_STATUSES = ("handled", "deferred", "rejected")


def create_app(config: Config | None = None, db: Db | None = None, registry: Registry | None = None, pipeline=None, deployer=None) -> FastAPI:
    cfg = config or Config.from_env()
    db = db or Db(f"{cfg.workdir}/harness.sqlite3" if _mkdir(cfg.workdir) else ":memory:")
    store = IdempotencyStore(db)
    reg = registry or Registry(db)
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(_):
        if deployer is not None and hasattr(deployer, "recover"):
            deployer.recover(reg, db)  # relaunch active versions after a restart
        yield
        if deployer is not None and hasattr(deployer, "shutdown"):
            deployer.shutdown()  # graceful: stop product processes

    app = FastAPI(title="Verified Delivery Harness", lifespan=lifespan)
    app.state.db, app.state.registry, app.state.store = db, reg, store

    async def authed_json(request: Request) -> dict:
        raw = await request.body()
        try:  # never log header values
            verify(cfg.registration_secret, request.headers.get("authorization", ""), request.headers.get("x-simhours-signature", ""), raw)
        except AuthError as e:
            db.conn.execute("INSERT INTO audit_events (kind,ref,detail,created_at) VALUES ('auth_failed',NULL,?,?)", (str(e), utcnow()))
            raise HTTPException(401, "unauthorized")
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            raise HTTPException(400, "invalid json")
        if not isinstance(body, dict):
            raise HTTPException(400, "body must be an object")
        return body

    def need(body: dict, field: str) -> str:
        v = body.get(field)
        if not isinstance(v, str) or not v.strip():
            raise HTTPException(400, f"{field} required")
        return v

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.post("/describe")
    async def describe(request: Request):
        await authed_json(request)
        return {"contract": "factory-v1", "tools": ["describe", "submit_order", "order_status", "deliver"],
                "order_states": list(ORDER_STATES), "delivery_statuses": list(DELIVERY_STATUSES), "order_kinds": ["new", "change"]}

    @app.post("/submit_order")
    async def submit_order(request: Request, bg: BackgroundTasks):
        body = await authed_json(request)
        order_id = need(body, "order_id")
        kind = body.get("kind", "new")
        if kind not in ("new", "change"):
            raise HTTPException(400, "kind must be new|change")
        if kind == "change":
            need(body, "product_id")
        now = utcnow()
        with db.lock:
            cur = db.conn.execute("INSERT OR IGNORE INTO orders (order_id,kind,state,payload,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                                  (order_id, kind, "queued", json.dumps(body), now, now))
            created = cur.rowcount == 1
        if created and pipeline:  # same order_id never schedules processing twice
            bg.add_task(pipeline, order_id)
        return {"order_id": order_id, "state": _state(db, order_id), "duplicate": not created}

    @app.post("/order_status")
    async def order_status(request: Request):
        body = await authed_json(request)
        order_id = need(body, "order_id")
        with db.lock:
            r = db.conn.execute("SELECT kind,state,created_at,updated_at FROM orders WHERE order_id=?", (order_id,)).fetchone()
        if not r:
            raise HTTPException(404, "unknown order")
        return {"order_id": order_id, "kind": r[0], "state": r[1], "created_at": r[2], "updated_at": r[3]}

    @app.post("/deliver")
    async def deliver(request: Request):
        body = await authed_json(request)
        product_id, request_id = need(body, "product_id"), need(body, "request_id")
        payload = body.get("payload", {})

        def run():
            t0 = time.monotonic()
            res = reg.resolve(product_id)
            if not res:
                out = {"status": "rejected", "reason": "no active version", "version": None}
            else:
                version, handler = res  # version captured once: attribution matches the code that served it
                try:
                    r = handler(payload) or {}
                    st = r.get("status", "handled")
                    out = {"status": st if st in DELIVERY_STATUSES else "deferred", "body": r.get("body"), "version": version}
                except Exception as e:  # consequential op in unknown state: do not auto-retry
                    log.exception("handler failed")
                    out = {"status": "deferred", "reason": f"handler_error:{type(e).__name__}", "version": version}
            out["duration_ms"] = int((time.monotonic() - t0) * 1000)
            with db.lock:
                db.conn.execute("INSERT OR IGNORE INTO deliveries (request_id,product_id,serving_version,status,response,created_at) VALUES (?,?,?,?,?,?)",
                                (request_id, product_id, out["version"], out["status"], json.dumps(out), utcnow()))
            return out

        run_id = body.get("run_id") if isinstance(body.get("run_id"), str) else None  # ASSUMPTION: field name
        def event(version, status, replayed):
            with db.lock:
                db.conn.execute("INSERT INTO delivery_events (request_id,product_id,simhours_run_id,serving_version,status,replayed,at) VALUES (?,?,?,?,?,?,?)",
                                (request_id, product_id, run_id, version, status, int(replayed), utcnow()))
        try:
            out, replayed = store.run_once(f"deliver:{product_id}:{request_id}", run)
        except RuntimeError:  # same request_id still in flight (or crashed mid-flight): never re-run, ask caller to retry later
            event(None, "deferred", True)
            return {"request_id": request_id, "product_id": product_id, "replayed": True, "status": "deferred",
                    "reason": "in_progress_or_unreconciled", "version": None}
        event(out.get("version"), out["status"], replayed)
        return {"request_id": request_id, "product_id": product_id, "replayed": replayed, **out}

    if pipeline is None:
        log.warning("no build pipeline configured: orders stay 'queued'")
    return app


def _state(db: Db, order_id: str) -> str:
    with db.lock:
        return db.conn.execute("SELECT state FROM orders WHERE order_id=?", (order_id,)).fetchone()[0]


def _mkdir(path: str) -> bool:
    import os
    try:
        os.makedirs(path, exist_ok=True)
        return True
    except OSError:
        return False


def __getattr__(name):  # `uvicorn harness.main:app` builds the app lazily from env
    if name == "app":
        globals()["app"] = create_app()
        return globals()["app"]
    raise AttributeError(name)
