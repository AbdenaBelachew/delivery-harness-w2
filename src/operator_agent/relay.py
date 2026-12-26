"""Relay: the Operator connects OUT to the Sim Hours relay MCP server and answers HEALTH (= the contract's `describe` tool), PROBE, contract tool CALL and world WEBHOOK items.

Loop (copied from the documented Week 2 relay, whose protocol is partly UNVERIFIED): endpoint_inbox_next(wait_s) -> endpoint_reply(message_id, output | error) -> endpoint_inbox_ack(message_id).
Cheap items are answered first and acknowledged afterwards (the health window is about 5 s). An item offered again gets the SAME stored reply, never a recomputed one.

A CALL item runs only the handler registered for its tool. A WEBHOOK item is answered `{}` once it has been stored (see services/webhook_inbox.py), or with an error so that Sim Hours retries it.
While the background loop runs, CALL items are handled one at a time, in arrival order, on a second thread, so a slow `deliver` does not hold up webhooks and health.
Anything else (and every webhook when no store is configured) is answered with an explicit "unsupported" error. The contract (`contract-check@1.0.0`), the item field names and the expected reply bodies for an Operator are UNVERIFIED: nothing in this repository describes them.
The reply bodies below are a best guess, labelled as such in the reply itself (`contract: "unverified"`).

Off unless OPERATOR_RELAY_URL and OPERATOR_RELAY_KEY are both set (deliberately not SIMHOURS_RELAY_*: the Week 2 harness polls with those, and two pollers on one key would steal each other's items).
The key is never logged, returned or put in an error."""
import json
import logging
import queue
import random
import threading
import time
from datetime import datetime, timezone

log = logging.getLogger("operator_agent.relay")
DEFAULT_WAIT_S = 2
POLL_READ_SLACK_S = 20
MAX_OUTPUT = 64 * 1024
SUPPORTED = ("health", "probe")
# `describe` output. OBSERVED to pass Sim Hours' Check health for operator@1.0.0 (2026-12-25, found by probing with 7 health checks): the body must carry `contract` ("operator"), `contract_version` ("1"),
# `name`, `version` and `status` ("ok"). Earlier bodies failed `output_schema` (without `contract`) or `health_mismatch` (contract_version "1.0.0"). The contract JSON itself was NOT available, so which of these fields
# are individually required, and the schemas of the other four tools, are still UNVERIFIED.
DESCRIBE = {"contract": "operator", "contract_version": "1", "name": "operator-agent", "version": "1.0.0", "status": "ok"}


def shape(v, depth: int = 4):
    """Key structure of a value, never its content: dicts show their keys, lists their first element, scalars their type name. For diagnosing an unknown contract without logging data."""
    if depth <= 0:
        return "..."
    if isinstance(v, dict):
        return {str(k): shape(x, depth - 1) for k, x in list(v.items())[:40]}
    if isinstance(v, list):
        return [shape(v[0], depth - 1)] if v else []
    return type(v).__name__


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_client(url: str, key: str, wait_s: int):
    from harness.world.client import McpWorld            # the existing Week 2 MCP client (unchanged); the key stays inside it
    return McpWorld(url, key, timeout=30, connect_timeout=5, read_timeout=wait_s + POLL_READ_SLACK_S + 10)


def _parse(raw):
    from harness.world.relay import parse_inbox          # Week 2's defensive envelope parser (unchanged)
    return parse_inbox(raw)


class OperatorRelay:
    def __init__(self, relay_url: str, relay_key: str, health_fn, *, client_factory=None, wait_s: int = DEFAULT_WAIT_S, sleep=time.sleep, handlers: dict | None = None, webhook_store=None):
        if not relay_url or not relay_key:
            raise ValueError("relay url and key required")
        self.health_fn, self.wait_s, self.sleep = health_fn, int(wait_s), sleep
        self.handlers = dict(handlers or {})           # tool name -> callable(args) -> output dict; each does its real work and is idempotent on its own key
        self.webhook_store = webhook_store             # callable(webhook_id, record) -> True if new; raises when the record could not be stored
        self._calls: queue.Queue | None = None         # set while the background loop runs: CALL items wait here for the worker thread
        self._inflight: set[str] = set()               # message_ids queued or running: an item offered again meanwhile is not run again
        self._worker: threading.Thread | None = None
        self._reply_client = None                      # the worker's own session, so it never shares one with the poller
        self._new = client_factory or (lambda: _default_client(relay_url, relay_key, self.wait_s))
        self._client = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.replied: dict[str, dict] = {}            # message_id -> the reply that was confirmed; a re-offered item gets it again, nothing is recomputed
        self.pending: dict[str, dict] = {}            # built but not yet confirmed; retried first on every poll
        self.stats = {"polls": 0, "empty": 0, "items": 0, "health": 0, "probe": 0, "unsupported": 0, "replied": 0, "reply_failures": 0, "errors": 0, "webhooks": 0, "webhook_duplicates": 0}
        self.last_poll_ok_at = self.last_message_at = self.last_error = None

    # ---------- reporting (no secrets) ----------
    def status(self) -> dict:
        return {"enabled": True, "poller_alive": bool(self._thread and self._thread.is_alive() and not self._stop.is_set()), "last_successful_poll": self.last_poll_ok_at,
                "last_received_message": self.last_message_at, "pending_replies": len(self.pending), "last_error": self.last_error, "supported_kinds": list(SUPPORTED) + (["webhook"] if self.webhook_store else []), "tools": sorted(self.handlers),
                "contract": "unverified", **self.stats}

    # ---------- lifecycle ----------
    def start(self):
        if self._thread is not None:
            return
        self._stop.clear()
        self._calls = queue.Queue()
        self._worker = threading.Thread(target=self._work, name="operator-relay-calls", daemon=True)
        self._worker.start()
        self._thread = threading.Thread(target=self._loop, name="operator-relay", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.wait_s + POLL_READ_SLACK_S + 15)
        if self._worker is not None:
            self._calls.put(None)                       # finishes the call in hand; calls still queued are dropped unanswered and are offered again
            self._worker.join(timeout=self.wait_s + POLL_READ_SLACK_S + 15)
        for c in (self._client, self._reply_client):
            if c is not None:
                try:
                    c.close()
                except Exception:
                    log.warning("relay client close failed")

    def client(self):
        if self._client is None:
            self._client = self._new()
        return self._client

    def _loop(self):
        backoff = 0.5
        while not self._stop.is_set():
            try:
                self.poll_once(); backoff = 0.5
            except Exception as e:                    # never die, never log the key: only the class and code
                self.stats["errors"] += 1
                code = getattr(e, "code", "") or type(e).__name__
                self.last_error = str(code)[:60]
                log.warning("relay.poll.failed category=%s at=%s", self.last_error, _now())
                if self._client is not None and hasattr(self._client, "reset_session"):
                    self._client.reset_session()
                self.sleep(min(backoff, 10) * (0.5 + random.random())); backoff = min(backoff * 2, 10)

    # ---------- one poll ----------
    def poll_once(self) -> int:
        """Retries unconfirmed replies, then asks for one batch. Returns the number of items handled."""
        self._retry_pending()
        self.stats["polls"] += 1
        raw = self.client().call_tool("endpoint_inbox_next", {"wait_s": self.wait_s}, read_timeout=self.wait_s + POLL_READ_SLACK_S, idempotent=True)
        kind, items, reason = _parse(raw)
        if kind == "malformed":
            self.last_error = f"malformed_envelope:{reason}"; self.stats["errors"] += 1
            log.error("relay.poll.failed category=malformed_envelope reason=%s at=%s", reason, _now())
            return 0
        self.last_poll_ok_at = _now(); self.last_error = None
        if kind == "empty":
            self.stats["empty"] += 1
            return 0
        for it in items:
            self._handle(it)
        return len(items)

    # ---------- calls, off the polling thread ----------
    def _work(self):
        while True:
            it = self._calls.get()
            if it is None or self._stop.is_set():
                return
            mid = str(it["message_id"])
            try:
                if self._reply_client is None:
                    self._reply_client = self._new()
                self._answer(it, self._reply_client)
            except Exception as e:                      # never die: an unanswered item is offered again
                self.stats["errors"] += 1
                log.warning("relay.call.failed category=%s at=%s", type(e).__name__, _now())
            finally:
                self._inflight.discard(mid)

    # ---------- one item ----------
    def build_reply(self, it: dict) -> dict:
        mid = str(it["message_id"]); kind = str(it.get("kind") or ""); tool = str(it.get("tool") or it.get("name") or "")
        if kind == "health" or tool == "describe":
            self.stats["health"] += 1
            out = dict(DESCRIBE)                       # Sim Hours' health check IS the contract's `describe` tool: its output must match that tool's output schema
        elif kind == "probe":
            self.stats["probe"] += 1
            out = {"ok": True, "service": "operator-agent", "probe": True, "at": _now()}      # probe body UNVERIFIED (the docs say {status, body} for http/graphql probes)
        elif kind == "webhook" and self.webhook_store is not None:
            return self._webhook(it, mid)
        elif kind == "call" and tool in self.handlers:
            self.stats["calls"] = self.stats.get("calls", 0) + 1
            args = it.get("args") if isinstance(it.get("args"), dict) else {}
            try:
                out = self.handlers[tool](args)
            except ValueError as e:                    # ToolInputError and friends: the arguments are wrong, nothing was done
                self.stats["invalid"] = self.stats.get("invalid", 0) + 1
                return {"message_id": mid, "error": {"code": "invalid_input", "message": str(e)[:300]}}
            except Exception as e:                     # never the exception text (it may carry data), only its class
                self.stats["errors"] += 1
                log.exception("relay.tool.failed tool=%s", tool)
                return {"message_id": mid, "error": {"code": "internal_error", "message": f"{type(e).__name__} while running {tool}"}}
        else:
            self.stats["unsupported"] += 1
            if kind == "webhook":
                self._log_webhook(it.get("body"))
            # `error` must be an object with a `code` (relay docs); a string is discarded by the relay and the item times out instead
            return {"message_id": mid, "error": {"code": "unsupported", "message": f"item kind {kind!r} tool {tool!r} is not implemented: this relay answers only describe (health) and probe; no tool or agent was run"}}
        return {"message_id": mid, "output": out}

    @staticmethod
    def _log_webhook(body):
        body = body if isinstance(body, dict) else {}
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        log.info("relay.webhook type=%s %s", str(body.get("type"))[:60], " ".join(f"{k}={str(data.get(k))[:60]}" for k in ("lead_id", "order_id", "stage", "start_week", "status") if k in data))   # business ids and a stage name only, never a secret

    def _webhook(self, it: dict, mid: str) -> dict:
        """`{}` only after the webhook is stored (or was stored before). Any other outcome is an error, which Sim Hours retries."""
        wid, body = it.get("webhook_id"), it.get("body")
        if not isinstance(wid, str) or not wid or not isinstance(body, dict):
            self.stats["invalid"] = self.stats.get("invalid", 0) + 1
            return {"message_id": mid, "error": {"code": "invalid_input", "message": "a webhook needs a webhook_id and a body object"}}
        record = {k: it.get(k) for k in ("message_id", "run_id", "webhook_id", "type", "target", "body", "sent_at", "delivery")}
        try:
            new = self.webhook_store(wid, record)
        except Exception as e:
            self.stats["errors"] += 1
            log.error("relay.webhook.store_failed category=%s at=%s", type(e).__name__, _now())
            return {"message_id": mid, "error": {"code": "internal_error", "message": f"{type(e).__name__}: the webhook was not stored"}}
        self.stats["webhooks" if new else "webhook_duplicates"] += 1
        log.info("relay.webhook.accepted webhook_id=%s duplicate=%s", wid[:80], not new)
        self._log_webhook(body)
        return {"message_id": mid, "output": {}}

    def _handle(self, it: dict):
        mid = str(it["message_id"]); self.last_message_at = _now(); self.stats["items"] += 1
        log.info("relay.message.received message_id=%s kind=%s tool=%s keys=%s at=%s", mid[:24], it.get("kind"), str(it.get("tool") or it.get("name") or "-")[:60], ",".join(sorted(str(k) for k in it))[:200], self.last_message_at)   # field NAMES only, never values
        dl = it.get("deadline_ms")
        if isinstance(dl, int) and not isinstance(dl, bool):
            log.info("relay.message.deadline message_id=%s deadline_ms=%d", mid[:24], dl)         # an integer budget, not content
        log.info("relay.message.shape message_id=%s shape=%s", mid[:24], json.dumps(shape({k: v for k, v in it.items() if k not in ("message_id",)}), sort_keys=True)[:1500])   # structure only
        if self._calls is not None and it.get("kind") == "call" and str(it.get("tool") or it.get("name") or "") in self.handlers:
            if mid in self._inflight:
                return                                  # offered again while queued or running: its one reply is on the way
            if mid not in self.replied and mid not in self.pending:
                self._inflight.add(mid)
                self._calls.put(it)
                return
        self._answer(it, self.client())

    def _answer(self, it: dict, client):
        mid = str(it["message_id"])
        reply = self.replied.get(mid) or self.pending.get(mid)
        if reply is None:
            try:
                reply = self.build_reply(it)
            except Exception as e:
                reply = {"message_id": mid, "error": {"code": "internal_error", "message": f"{type(e).__name__}: reply could not be built"}}
            if it.get("kind") == "webhook" and self.webhook_store is not None and "error" in reply:
                self._send(mid, reply, client, keep=False)       # a failed webhook is never cached: the retry is processed afresh
                return
            self.pending[mid] = reply
        if self._send(mid, reply, client):
            self._ack(mid, client)

    def _send(self, mid: str, reply: dict, client=None, keep: bool = True) -> bool:
        try:
            (client or self.client()).call_tool("endpoint_reply", reply)
        except Exception as e:
            self.stats["reply_failures"] += 1
            log.warning("relay.reply.failed message_id=%s category=%s at=%s", mid[:24], getattr(e, "code", "") or type(e).__name__, _now())
            return False
        if keep:
            self.replied[mid] = reply
        self.pending.pop(mid, None); self.stats["replied"] += 1
        log.info("relay.reply.sent message_id=%s at=%s", mid[:24], _now())
        return True

    def _ack(self, mid: str, client=None):
        try:
            (client or self.client()).call_tool("endpoint_inbox_ack", {"message_id": mid})
        except Exception:
            pass                                                     # the reply is what matters; an unacked item is offered again and gets the stored reply

    def _retry_pending(self):
        for mid, reply in list(self.pending.items()):
            if mid not in self._inflight and self._send(mid, reply):
                self._ack(mid)
