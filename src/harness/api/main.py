"""Factory front door (Factory contract v1).

POST /mcp: MCP JSON-RPC over Streamable HTTP (JSON responses, no server stream) with tools describe, submit_order,
order_status, deliver. Every call is Standard Webhooks signed. POST /webhooks/{product_id}: approval.decided / refund.settled
events for a product, verified with that order's world.webhook_secret and deduplicated. The REST routes (/describe, ...) are
a local shim over the same logic with harness-internal shapes. 401 auth, 400 validation, 404 unknown order."""
import json
import logging
import threading
import time

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from harness.core.auth import AuthError, verify
from harness.core.config import Config
from harness.core.db import Db, utcnow
from harness.core.idempotency import IdempotencyStore
from harness.core.inbox import InboxStore
from harness.core.jobs import JobStore
from harness.core.registry import Registry

log = logging.getLogger("harness")
ORDER_STATES = ("queued", "discovering", "building", "testing", "deploying", "live", "failed")
DELIVERY_STATUSES = ("handled", "deferred", "rejected")


def create_app(config: Config | None = None, db: Db | None = None, registry: Registry | None = None, pipeline=None, deployer=None) -> FastAPI:
    cfg = config or Config.from_env()
    db = db or Db(f"{cfg.workdir}/harness.sqlite3" if _mkdir(cfg.workdir) else ":memory:")
    store = IdempotencyStore(db)
    jobs = JobStore(db)
    inbox = InboxStore(db)
    reg = registry or Registry(db)
    from contextlib import asynccontextmanager

    def run_job(order_id: str):
        with db.lock:
            row = db.conn.execute("SELECT payload, kind FROM orders WHERE order_id=?", (order_id,)).fetchone()
        if not row or not pipeline:
            return
        payload = json.loads(row[0]) if row[0] else {}
        run_id = str(payload.get("run_id") or "")
        kind = row[1]
        if run_id:
            jobs.enqueue(order_id, run_id, kind)
            if not jobs.run_open(run_id):
                jobs.finish(order_id, run_id, "cancelled", "run_ended")
                return
            if not jobs.claim(order_id, run_id):
                return
        try:
            pipeline(order_id)
            state = _state(db, order_id)
            if run_id:
                failed = state == "failed"
                jobs.finish(order_id, run_id, "failed" if failed else "completed", state)
                if failed:
                    jobs.end_run(run_id, "ended")
        except Exception as e:
            detail = type(e).__name__
            with db.lock:
                current = db.conn.execute("SELECT state FROM orders WHERE order_id=?", (order_id,)).fetchone()
                if current and current[0] not in ("live", "failed"):
                    db.conn.execute("UPDATE orders SET state='failed', updated_at=? WHERE order_id=?", (utcnow(), order_id))
                    db.conn.execute("INSERT INTO audit_events (kind,ref,detail,created_at) VALUES ('order_failed',?,?,?)",
                                    (order_id, detail, utcnow()))
            if run_id:
                jobs.finish(order_id, run_id, "failed", detail)
                jobs.end_run(run_id, "ended")
            raise

    @asynccontextmanager
    async def lifespan(_):
        if deployer is not None and hasattr(deployer, "recover"):
            deployer.recover(reg, db)  # relaunch active versions after a restart
        if pipeline:
            for order_id, _run_id in jobs.recover():
                threading.Thread(target=run_job, args=(order_id,), daemon=True, name=f"job-{order_id}").start()
        relay = None
        if cfg.relay_url or cfg.relay_key:  # Relay transport: connect OUT to Sim Hours; no public address needed
            if not (cfg.relay_url and cfg.relay_key):
                log.error("relay not started: both relay URL and key are required")
            else:
                from harness.world.relay import RelayWorker
                try:
                    relay = RelayWorker(cfg.relay_url, cfg.relay_key, app.state.call_tool, app.state.dispatch_event, app.state.current_product, inbox=inbox)
                    relay.start()
                    app.state.relay = relay
                except Exception as e:
                    log.error("relay startup failed: %s", type(e).__name__)
                    raise
        yield
        if relay:
            relay.stop()
        if deployer is not None and hasattr(deployer, "shutdown"):
            deployer.shutdown()  # graceful: stop product processes

    app = FastAPI(title="Verified Delivery Harness", lifespan=lifespan)
    app.state.db, app.state.registry, app.state.store, app.state.jobs, app.state.inbox = db, reg, store, jobs, inbox

    def _authenticate(request: Request, raw: bytes) -> None:
        try:  # never log header values
            h = request.headers
            verify(cfg.registration_secret, h.get("webhook-id", ""), h.get("webhook-timestamp", ""), h.get("webhook-signature", ""), raw)
        except AuthError as e:
            db.conn.execute("INSERT INTO audit_events (kind,ref,detail,created_at) VALUES ('auth_failed',NULL,?,?)", (str(e), utcnow()))
            raise HTTPException(401, "unauthorized")

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.get("/relay-status")
    def relay_status():
        """Sanitized relay diagnostics. Never includes keys, headers, or message payloads."""
        relay = getattr(app.state, "relay", None)
        pending_jobs = 0
        try:
            with db.lock:
                pending_jobs = db.conn.execute("SELECT count(*) FROM jobs WHERE state IN ('pending','running')").fetchone()[0]
        except Exception:
            pending_jobs = 0
        body = {"relay_configured": relay is not None, "pending_jobs": pending_jobs}
        if relay is not None:
            body.update(relay.health())
        return body

    @app.get("/gateway-status")
    def gateway_status():
        """Sanitized model-gateway diagnostics. Never includes keys, headers, prompts, or base URLs."""
        from urllib.parse import urlparse
        from harness.delivery.agents import gateway_call_status
        pipe = getattr(pipeline, "__self__", None)
        agent = getattr(pipe, "agent", None)
        models = getattr(pipe, "models", None) or {}
        exam = getattr(getattr(getattr(pipe, "examiner", None), "source", None), "model", None)
        base = getattr(agent, "base_url", "") or cfg.openai_base_url or cfg.anthropic_base_url
        host = (urlparse(base).hostname or "").lower()
        configured = bool(agent and getattr(agent, "api_key", "") and base)
        if not configured:
            provider = "none"
        elif host == "openrouter.ai" or host.endswith(".openrouter.ai"):
            provider = "openrouter"
        elif type(agent).__name__ == "ModelAgent":
            provider = "anthropic"
        else:
            provider = "openai_chat"
        calls = gateway_call_status()
        from harness.delivery.agents import gateway_attribution
        attribution = gateway_attribution(None, base, "openai_chat" if type(agent).__name__ == "OpenAIChatAgent" else "anthropic_messages",
                                          {"strong": models.get("strong"), "cheap": models.get("cheap"), "examiner": exam}, configured)
        return {
            "gateway_configured": configured,
            "attribution": attribution,
            "provider": provider,
            "models": {"strong": models.get("strong"), "cheap": models.get("cheap"), "examiner": exam},
            "budget_usd": getattr(pipe, "budget_usd", cfg.budget_usd),
            "model_availability": "tested" if calls["last_success"] else "not_tested",
            "last_success": calls["last_success"],
            "last_error_category": calls["last_error_category"],
        }

    # ---------- tool implementations (shared by the MCP front door and the REST shim) ----------
    class ToolError(Exception):
        def __init__(self, status: int, msg: str):
            super().__init__(msg); self.status = status

    def need(body: dict, field: str) -> str:
        v = body.get(field)
        if not isinstance(v, str) or not v.strip():
            raise ToolError(400, f"{field} required")
        return v

    WORLD_REQUIRED = ("mcp_url", "factory_token", "app_token", "expires_at")
    WORLD_OPTIONAL = ("webhook_secret", "inbound_url", "inbound_secret")

    def need_world(body: dict) -> dict:
        world = body.get("world")
        if not isinstance(world, dict):
            raise ToolError(400, "world required")
        for field in WORLD_REQUIRED:
            v = world.get(field)
            if not isinstance(v, str) or not v.strip():
                raise ToolError(400, f"world.{field} required")
        for field in WORLD_OPTIONAL:
            if field in world and world[field] is not None and not isinstance(world[field], str):
                raise ToolError(400, f"world.{field} must be a string")
        return world

    def t_describe(_: dict) -> dict:
        return {"contract_version": "1", "name": "verified-delivery-harness", "version": "0.1.0",
                "tools": ["describe", "submit_order", "order_status", "deliver"]}

    def t_submit_order(body: dict) -> tuple[dict, str | None]:
        if not isinstance(body, dict):
            raise ToolError(400, "order must be an object")
        order_id = need(body, "order_id")
        need(body, "run_id")
        need(body, "client_name")
        need(body, "request_text")
        need(body, "virtual_now")
        need_world(body)
        if body.get("model_gateway") is not None and not isinstance(body.get("model_gateway"), dict):
            raise ToolError(400, "model_gateway must be an object")
        kind = {"new_product": "new", "change": "change"}.get(body.get("kind"))
        if kind is None:
            raise ToolError(400, "kind must be new_product|change")
        if kind == "change":
            need(body, "product_id")
        product_id = body.get("product_id") or f"prod-{order_id}"
        now = utcnow()
        run_id = body["run_id"]
        with db.lock:
            row = db.conn.execute("SELECT payload FROM orders WHERE order_id=?", (order_id,)).fetchone()
            if row is None:
                db.conn.execute("INSERT INTO orders (order_id,kind,state,payload,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                                (order_id, kind, "queued", json.dumps(body), now, now))
                created, restarted = True, False
            else:
                previous = json.loads(row[0]) if row[0] else {}
                if str(previous.get("run_id") or "") == run_id:
                    created, restarted = False, False
                else:
                    # A new Sim Hours run may reuse order_id with a fresh run_id and world tokens.
                    db.conn.execute("UPDATE orders SET kind=?, state='queued', payload=?, created_at=?, updated_at=? WHERE order_id=?",
                                    (kind, json.dumps(body), now, now, order_id))
                    db.conn.execute("DELETE FROM discovery_log WHERE order_id=?", (order_id,))
                    created, restarted = True, True
        if created:
            world = body.get("world") if isinstance(body.get("world"), dict) else {}
            jobs.activate_run(run_id, world.get("expires_at") if isinstance(world.get("expires_at"), str) else None)
            jobs.enqueue(order_id, run_id, kind)
        log.info("order_accepted order_id=%s kind=%s product_id=%s duplicate=%s restarted=%s",
                 order_id, kind, product_id, not created, restarted)
        return {"accepted": True, "product_id": product_id, "order_id": order_id, "state": _state(db, order_id),
                "duplicate": not created, "message": "order accepted"}, (order_id if created else None)

    def t_order_status(body: dict) -> dict:
        order_id = need(body, "order_id")
        with db.lock:
            r = db.conn.execute("SELECT kind,state,created_at,updated_at,payload FROM orders WHERE order_id=?", (order_id,)).fetchone()
            if not r:
                raise ToolError(404, "unknown order")
            pid = json.loads(r[4]).get("product_id") or f"prod-{order_id}"
            rel = db.conn.execute("SELECT version FROM releases WHERE product_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (pid,)).fetchone()
            note = db.conn.execute("SELECT detail FROM audit_events WHERE ref=? ORDER BY id DESC LIMIT 1", (order_id,)).fetchone()
        out = {"order_id": order_id, "kind": r[0], "state": r[1], "created_at": r[2], "updated_at": r[3]}
        if rel:
            out["release"] = _contract_version(rel[0])
        if note and note[0]:
            from harness.delivery.agents import redact
            out["note"] = redact(str(note[0]))[:300]
        return out

    def t_deliver(body: dict) -> dict:
        product_id, request_id = need(body, "product_id"), need(body, "request_id")
        payload = dict(body.get("payload") or {}) if isinstance(body.get("payload", {}), dict) else {}
        payload.setdefault("request_id", request_id)
        if body.get("kind"):
            payload.setdefault("kind", body["kind"])
        if body.get("virtual_now"):
            payload.setdefault("virtual_now", body["virtual_now"])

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
                db.conn.execute("INSERT OR REPLACE INTO deliveries (request_id,product_id,serving_version,status,response,created_at) VALUES (?,?,?,?,?,?)",
                                (request_id, product_id, out["version"], out["status"], json.dumps(out), utcnow()))
            return out

        run_id = body.get("run_id") if isinstance(body.get("run_id"), str) else None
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
        if out.get("status") == "deferred" and not replayed and ("service unavailable" in json.dumps(out.get("body") or "")
                                                                  or (isinstance(out.get("body"), dict) and out["body"].get("retryable") is True)):
            # a clean outage deferral (the desk's steps all carry idempotency keys) is not final: a re-send of this request_id runs again.
            # A handler that RAISED stays cached: its state is unknown and it must not be repeated blindly.
            with db.lock:
                db.conn.execute("DELETE FROM idem WHERE key=? AND state='done'", (f"deliver:{product_id}:{request_id}",))
        event(out.get("version"), out["status"], replayed)
        return {"request_id": request_id, "product_id": product_id, "replayed": replayed, **out}

    def contract_deliver(r: dict) -> dict:
        """Internal result -> Factory contract v1 deliver output."""
        detail = r.get("body") if r.get("body") is not None else r.get("reason", "")
        summary = detail if isinstance(detail, str) else json.dumps(detail, sort_keys=True)
        out = {"request_id": r["request_id"], "status": r["status"], "summary": summary[:2000]}
        if r.get("version"):
            out["served_by_version"] = _contract_version(r["version"])
        return out

    # ---------- MCP front door: JSON-RPC over Streamable HTTP (POST, JSON responses) ----------
    TOOLS = [
        {"name": "describe", "description": "Health check and contract version.", "inputSchema": {"type": "object", "properties": {}}},
        {"name": "submit_order", "description": "Place a new_product or change order.",
         "inputSchema": {"type": "object",
             "required": ["order_id", "run_id", "kind", "client_name", "request_text", "world", "virtual_now"],
             "properties": {
             "order_id": {"type": "string"}, "run_id": {"type": "string"}, "kind": {"type": "string", "enum": ["new_product", "change"]},
             "product_id": {"type": "string"}, "client_name": {"type": "string"}, "request_text": {"type": "string"},
             "world": {"type": "object", "required": ["mcp_url", "factory_token", "app_token", "expires_at"],
                       "properties": {"mcp_url": {"type": "string"}, "factory_token": {"type": "string"},
                                      "app_token": {"type": "string"}, "expires_at": {"type": "string"},
                                      "webhook_secret": {"type": "string"}, "inbound_url": {"type": "string"},
                                      "inbound_secret": {"type": "string"}}},
             "virtual_now": {"type": "string"}, "model_gateway": {"type": "object"}}}},
        {"name": "order_status", "description": "State of an order.", "inputSchema": {"type": "object", "required": ["order_id"], "properties": {"order_id": {"type": "string"}}}},
        {"name": "deliver", "description": "Pass a live request to the product's live version.",
         "inputSchema": {"type": "object", "required": ["product_id", "request_id", "kind"], "properties": {
             "product_id": {"type": "string"}, "request_id": {"type": "string"}, "kind": {"type": "string"},
             "virtual_now": {"type": "string"}, "payload": {"type": "object"}}}},
    ]

    def call_tool(name: str, args: dict, schedule) -> dict:
        """Contract-shaped output of one front-door tool. KeyError for an unknown tool, ToolError for bad input."""
        if name == "describe":
            return t_describe(args)
        if name == "submit_order":
            out, to_run = t_submit_order(args)
            if to_run and pipeline:  # same order_id never schedules processing twice
                log.info("pipeline_scheduled order_id=%s", to_run)
                schedule(run_job, to_run)
            return {k: out[k] for k in ("accepted", "product_id", "message")}
        if name == "order_status":
            o = t_order_status(args)
            return {"state": o["state"], **({"release": o["release"]} if "release" in o else {}),
                    **({"note": o["note"]} if o.get("note") else {})}
        if name == "deliver":
            return contract_deliver(t_deliver(args))
        raise KeyError(name)

    def call_tool_async(name: str, args: dict) -> dict:  # relay: no request-scoped BackgroundTasks, so use a thread
        return call_tool(name, args, lambda f, *a: threading.Thread(target=f, args=a, daemon=True).start())

    def rpc_ok(i, result): return {"jsonrpc": "2.0", "id": i, "result": result}
    def rpc_err(i, code, msg): return {"jsonrpc": "2.0", "id": i, "error": {"code": code, "message": msg}}

    def tool_result(data: dict, is_error=False) -> dict:
        return {"content": [{"type": "text", "text": json.dumps(data)}], "structuredContent": data, "isError": is_error}

    def handle_rpc(msg, bg: BackgroundTasks):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
            return rpc_err(msg.get("id") if isinstance(msg, dict) else None, -32600, "invalid request")
        i, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
        if "id" not in msg:  # notification
            return None
        if method == "initialize":
            return rpc_ok(i, {"protocolVersion": params.get("protocolVersion", "2025-03-26"), "capabilities": {"tools": {}},
                              "serverInfo": {"name": "verified-delivery-harness", "version": "0.1.0"}})
        if method == "ping":
            return rpc_ok(i, {})
        if method == "tools/list":
            return rpc_ok(i, {"tools": TOOLS})
        if method != "tools/call":
            return rpc_err(i, -32601, f"method not found: {method}")
        name, args = params.get("name"), params.get("arguments") or {}
        if not isinstance(args, dict):
            return rpc_err(i, -32602, "arguments must be an object")
        try:
            return rpc_ok(i, tool_result(call_tool(name, args, bg.add_task)))
        except ToolError as e:
            return rpc_ok(i, tool_result({"error": str(e)}, is_error=True))
        except KeyError:
            pass
        return rpc_err(i, -32602, f"unknown tool: {name}")

    @app.post("/mcp")
    async def mcp(request: Request, bg: BackgroundTasks):
        raw = await request.body()
        _authenticate(request, raw)
        try:
            msg = json.loads(raw or b"null")
        except ValueError:
            return JSONResponse(rpc_err(None, -32700, "parse error"), status_code=400)
        if isinstance(msg, list):
            outs = [o for o in (handle_rpc(m, bg) for m in msg) if o is not None]
            return JSONResponse(outs) if outs else Response(status_code=202)
        out = handle_rpc(msg, bg)
        return Response(status_code=202) if out is None else JSONResponse(out)

    @app.get("/mcp")
    def mcp_get():  # no server-initiated stream
        return Response(status_code=405, headers={"Allow": "POST"})

    # ---------- webhooks to the product (approval.decided, refund.settled) ----------
    def _world_secret(product_id: str) -> str | None:
        with db.lock:
            rows = db.conn.execute("SELECT order_id,payload FROM orders ORDER BY created_at DESC, rowid DESC").fetchall()
        for oid, pl in rows:
            d = json.loads(pl)
            if (d.get("product_id") or f"prod-{oid}") == product_id and isinstance(d.get("world"), dict):
                return d["world"].get("webhook_secret")
        return None

    @app.post("/webhooks/{product_id}")
    async def webhook(product_id: str, request: Request):
        raw = await request.body()
        secret = _world_secret(product_id)
        h = request.headers
        try:
            verify(secret or "", h.get("webhook-id", ""), h.get("webhook-timestamp", ""), h.get("webhook-signature", ""), raw)
        except AuthError as e:
            with db.lock:
                db.conn.execute("INSERT INTO audit_events (kind,ref,detail,created_at) VALUES ('webhook_auth_failed',?,?,?)", (product_id[:100], str(e), utcnow()))
            raise HTTPException(401, "unauthorized")
        try:
            ev = json.loads(raw)
            if not isinstance(ev, dict) or not isinstance(ev.get("type"), str) or not isinstance(ev.get("data") or {}, dict):
                raise ValueError("event must be an object with a string type and an object data")
            out = dispatch_event(product_id, ev, h.get("webhook-id", ""))
        except (ValueError, KeyError, TypeError):
            raise HTTPException(400, "invalid event")
        if out.get("status") == "deferred":    # not applied yet: a non-2xx makes the sender retry (+5 s, +30 s, +2 min)
            raise HTTPException(503, "temporarily unable to apply the event; retry")
        return out

    def dispatch_event(product_id: str, ev: dict, webhook_id: str) -> dict:
        """Deliver an already-authenticated webhook event to the product's live version, once per logical event."""
        etype, data = str(ev["type"]), ev.get("data") or {}
        eid = next((str(data[k]) for k in ("approval_id", "refund_id") if k in data), webhook_id)
        state = str(data.get("decision") or data.get("status") or "")

        def run():
            res = reg.resolve(product_id)
            if not res:
                return {"status": "rejected", "reason": "no active version"}
            version, handler = res
            r = handler({"kind": "webhook", "type": etype, "data": data, "timestamp": ev.get("timestamp"),
                         "request_id": f"webhook:{etype}:{eid}:{state}"}) or {}
            return {"status": r.get("status", "handled"), "version": version}

        # one key per logical event: the same event can arrive twice under different webhook-ids
        key = f"webhook-event:{etype}:{eid}:{state}"
        try:
            out, replayed = store.run_once(key, run)
        except RuntimeError:  # crashed/in-flight earlier: never rerun
            return {"received": True, "replayed": True}
        if out.get("status") == "deferred" and not replayed:
            # the product could not apply it (e.g. world outage): caching that answer would make every retry of this event a no-op
            with db.lock:
                db.conn.execute("DELETE FROM idem WHERE key=? AND state='done'", (key,))
        return {"received": True, "replayed": replayed, **out}

    def current_product() -> str | None:
        """The product that live webhooks belong to when the relay item names none: the most recent order's product."""
        with db.lock:
            rows = db.conn.execute("SELECT order_id,payload FROM orders WHERE state='live' ORDER BY created_at DESC, rowid DESC").fetchall()
        for oid, pl in rows:
            pid = json.loads(pl).get("product_id") or f"prod-{oid}"
            if reg.active(pid):
                return pid
        return None

    app.state.call_tool, app.state.dispatch_event, app.state.current_product = call_tool_async, dispatch_event, current_product

    # ---------- REST shim (kept for tests/local tooling; same logic, internal shapes) ----------
    def _rest(fn):
        async def wrapper(request: Request, bg: BackgroundTasks):
            raw = await request.body()
            _authenticate(request, raw)
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                raise HTTPException(400, "invalid json")
            if not isinstance(body, dict):
                raise HTTPException(400, "body must be an object")
            try:
                return fn(body, bg)
            except ToolError as e:
                raise HTTPException(e.status, str(e))
        return wrapper

    def _rest_submit(body, bg):
        out, to_run = t_submit_order(body)
        if to_run and pipeline:
            log.info("pipeline_scheduled order_id=%s", to_run)
            bg.add_task(run_job, to_run)
        return out

    app.post("/describe")(_rest(lambda b, bg: {**t_describe(b), "contract": "factory-v1", "order_kinds": ["new", "change"],
                                               "order_states": list(ORDER_STATES), "delivery_statuses": list(DELIVERY_STATUSES)}))
    app.post("/submit_order")(_rest(_rest_submit))
    app.post("/order_status")(_rest(lambda b, bg: t_order_status(b)))
    app.post("/deliver")(_rest(lambda b, bg: t_deliver(b)))

    if pipeline is None:
        log.warning("no build pipeline configured: orders stay 'queued'")
    return app


def _contract_version(v: str) -> str:
    return f"{v.lstrip('v')}.0.0" if v.lstrip("v").isdigit() else v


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


def default_app() -> FastAPI:
    """Container entrypoint: harness.compose picks the product mode explicitly (refund_desk | generated)."""
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    from harness.compose import build
    k = build()
    mode = k.pop("mode")
    log.info("product mode: %s", mode)
    return create_app(k["config"], k["db"], k["registry"], pipeline=k["pipeline"], deployer=k["deployer"])


def __getattr__(name):  # `uvicorn harness.main:app` builds the app lazily from env
    if name == "app":
        globals()["app"] = default_app()
        return globals()["app"]
    raise AttributeError(name)
