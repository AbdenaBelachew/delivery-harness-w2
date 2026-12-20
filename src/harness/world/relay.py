"""Relay transport: the harness connects OUT to Sim Hours' relay MCP server (Authorization: Bearer <swrelay.v1.…>) and serves
the front door from there, so no public address is needed. Nothing is signed over the relay.

Loop (from the brief): endpoint_inbox_next(wait_s 0-25) -> endpoint_inbox_ack(message_id) claims the item -> handle by kind
(call | health | webhook | probe) -> endpoint_reply(message_id, output<=64KiB | error). An unacked item is offered again after
30 s with the same message_id; at most 4 polls may wait at once. run_webhook_send sends an event back to the world.

UNVERIFIED (not in the brief): the item's field names (tool/name, arguments/input/args, body/payload/event, product_id) and the
exact result envelope of endpoint_inbox_next. They are parsed defensively; confirm against the first real item.
"""
import json
import logging
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from harness.delivery.agents import redact
from harness.world.client import McpWorld, WorldError

log = logging.getLogger("harness.relay")
MAX_OUTPUT = 64 * 1024
# The brief allows at most 4 polls waiting at once. That is a ceiling. One poll is enough until a
# second is shown to be safe; each poll holds an authenticated MCP session for the whole wait.
MAX_CONCURRENT_POLLS = 4
POLLERS = 1
# Live relay long-polls have returned a queued health item only when wait_s expired. A 25 s wait
# therefore misses the ~5 s health window. Keep the wait short so the next poll picks the item up.
DEFAULT_WAIT_S = 2
# wait_s is how long the relay may hold an empty poll. Live round trips to the relay have taken
# 10-15 s, so the HTTP read must outlast wait_s plus that slack or the poller drops the session
# just as a health item is about to arrive.
POLL_READ_SLACK_S = 20
EMPTY_INBOX_KEYS = {"item", "items", "ok", "status", "wait_s"}
TRANSIENT_ACK = {
    "ReadTimeout", "ConnectTimeout", "ConnectError", "RemoteProtocolError",
    "empty", "invalid_response", "session_expired",
}
CLAIMED_ACK = {"claimed", "already_claimed", "not_found", "expired", "gone"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _keys(res) -> str:
    if isinstance(res, dict):
        return ",".join(sorted(str(k) for k in res.keys()))
    return type(res).__name__


def _error_meta(res) -> str:
    """Safe error shape only: type and code. Never the message text."""
    if not isinstance(res, dict) or "error" not in res:
        return "none"
    err = res.get("error")
    if err is None:
        return "null"
    if isinstance(err, dict):
        return "dict:" + str(err.get("code") or "no_code")
    if isinstance(err, str):
        return "str_len:" + str(len(err))
    return type(err).__name__


def parse_inbox(res) -> tuple[str, list[dict], str]:
    """Return (empty|messages|malformed, items, reason). Unknown envelopes are not treated as empty."""
    if res is None:
        return "malformed", [], "null_response"
    if not isinstance(res, dict):
        return "malformed", [], "non_object"
    if "items" in res:
        raw_items = res.get("items")
        if raw_items in (None, []):
            return "empty", [], "items_empty"
        if not isinstance(raw_items, list):
            return "malformed", [], "items_not_list"
        items = []
        for entry in raw_items:
            if entry is None:
                continue
            if not isinstance(entry, dict) or not entry.get("message_id"):
                return "malformed", [], "item_missing_message_id"
            items.append(entry)
        return ("messages", items, "ok") if items else ("empty", [], "items_empty")
    if "item" in res:
        it = res.get("item")
        if it in (None, {}):
            return "empty", [], "item_empty"
        if not isinstance(it, dict):
            return "malformed", [], "item_not_object"
        if not it.get("message_id"):
            return "malformed", [], "item_missing_message_id"
        return "messages", [it], "ok"
    if res.get("message_id"):
        return "messages", [res], "ok"
    if not res or set(res) <= EMPTY_INBOX_KEYS:
        return "empty", [], "empty_object"
    return "malformed", [], "unknown_envelope"


def _item(res: dict) -> dict | None:
    kind, items, _reason = parse_inbox(res)
    return items[0] if kind == "messages" else None


def _json(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


def _safe_mid(mid: str) -> str:
    return str(mid)[:24]


class RelayWorker:
    def __init__(self, relay_url: str, relay_key: str, call_tool, dispatch_event, current_product, *, client_factory=None,
                 wait_s: int = DEFAULT_WAIT_S, workers: int = 8, pollers: int = POLLERS, sleep=time.sleep, inbox=None):
        if not relay_url or not relay_key:
            raise ValueError("relay url and key required")
        self.call_tool, self.dispatch_event, self.current_product = call_tool, dispatch_event, current_product
        self._new = client_factory or (lambda: McpWorld(relay_url, relay_key, timeout=30, connect_timeout=5, read_timeout=30))
        self.wait_s, self.sleep = wait_s, sleep
        self.inbox = inbox
        self.pollers = max(1, min(int(pollers), MAX_CONCURRENT_POLLS))
        self.stop_ev = threading.Event()
        self.pool = ThreadPoolExecutor(workers, thread_name_prefix="relay-work")
        self._tl = threading.local()
        self._lock = threading.Lock()
        self._reply_lock = threading.Lock()
        self._clients_lock = threading.Lock()
        self._stop_lock = threading.Lock()
        self._clients: dict[int, tuple[threading.Thread, McpWorld]] = {}
        self._reply: McpWorld | None = None
        self._keepalive: threading.Thread | None = None
        self._started = False
        self._stopped = False
        self._closing = False
        self.inflight: set[str] = set()
        self.replied: dict[str, dict] = {}   # message_id -> confirmed reply; a re-offered item gets the same reply, no rerun
        self.pending_replies: dict[str, dict] = {}
        self.threads: list[threading.Thread] = []
        self.stats = {"items": 0, "replied": 0, "errors": 0, "polls": 0, "empty": 0, "malformed": 0}
        self.last_poll_at = None
        self.last_poll_ok_at = None
        self.last_message_at = None
        self.last_error = None
        self.active_processing = 0

    def client(self) -> McpWorld:
        """The poller's own session. Created on first poll, never during startup."""
        current = getattr(self._tl, "c", None)
        if current is not None:
            return current
        created = self._new()
        self._tl.c = created
        with self._clients_lock:
            self._clients[threading.get_ident()] = (threading.current_thread(), created)
        log.info("relay.session.initialized thread=%s at=%s", threading.current_thread().name, _now())
        return created

    def _reply_client(self) -> McpWorld:
        """Caller holds `_reply_lock`. Created only when a worker must answer while the poller is busy."""
        if self._reply is None:
            if self._closing or self._stopped:
                raise WorldError("relay stopped", "stopped")
            self._reply = self._new()
            log.info("relay.session.initialized thread=reply at=%s", _now())
        return self._reply

    def health(self) -> dict:
        counts = self.inbox.counts() if self.inbox is not None else {}
        alive = bool(self.threads) and all(t.is_alive() for t in self.threads) and not self.stop_ev.is_set()
        return {
            "poller_alive": alive,
            "last_successful_poll": self.last_poll_ok_at,
            "last_received_message": self.last_message_at,
            "pending_replies": len(self.pending_replies) + int(counts.get("pending_replies") or 0),
            "failed_messages": int(counts.get("failed") or 0),
            "open_messages": int(counts.get("open") or 0),
            "active_processing": self.active_processing,
            "polls": self.stats.get("polls", 0),
            "empty_polls": self.stats.get("empty", 0),
            "errors": self.stats.get("errors", 0),
            "last_error": self.last_error,
        }

    # ---------- lifecycle ----------
    # Lock order: _stop_lock, then _clients_lock or _reply_lock. Never the other way around.
    def start(self):
        with self._stop_lock:
            if self._started:
                return
            self._started = True
            self._stopped = False
            self.stop_ev.clear()
            try:
                self.recover()
                self._keepalive = threading.Thread(target=self._keepalive_loop, name="relay-keepalive", daemon=True)
                self._keepalive.start()
                for i in range(self.pollers):
                    thread = threading.Thread(target=self._poll_loop, name=f"relay-poll-{i}", daemon=True)
                    thread.start()
                    self.threads.append(thread)
            except Exception:
                self._shutdown_locked()
                raise

    def recover(self):
        """Resume persisted messages after a restart. Duplicate message_ids do not create a second order."""
        if self.inbox is None:
            return
        for row in self.inbox.open_messages():
            mid, item, reply, state = row["message_id"], row["item"], row["reply"], row["state"]
            log.info("relay.message.persisted message_id=%s state=%s tool=%s run_id=%s product_id=%s recovery=1 at=%s",
                     _safe_mid(mid), state, (item or {}).get("tool") or (item or {}).get("name") or "-",
                     _run_id(item), _product_id(item), _now())
            if state == "reply_pending" and isinstance(reply, dict):
                with self._lock:
                    self.pending_replies[mid] = reply
                self.pool.submit(self._retry_reply, mid, reply)
            elif isinstance(item, dict) and item.get("message_id"):
                with self._lock:
                    if mid in self.inflight or mid in self.replied:
                        continue
                    self.inflight.add(mid)
                self.pool.submit(self.process, item)

    def _keepalive_loop(self):
        """Ping only the reply session, and only if one exists and no reply is using it. Never touches the poller."""
        while not self.stop_ev.wait(self.KEEPALIVE_S):
            self._retry_pending_replies()
            if self._reply is None or not self._reply_lock.acquire(blocking=False):
                continue
            try:
                self._reply._rpc("ping", read_timeout=5, idempotent=True)
            except Exception as e:
                log.info("relay keepalive: %s", redact(f"{type(e).__name__}: {e}")[:160])
                self._reply.reset_session()
            finally:
                self._reply_lock.release()

    def stop(self):
        with self._stop_lock:
            self._shutdown_locked()

    def _join_timeout(self) -> float:
        return self.wait_s + POLL_READ_SLACK_S + 15

    def _join_thread(self, thread: threading.Thread | None) -> bool:
        """Wait for a thread that actually started. True means it is still running."""
        if thread is None or thread.ident is None:
            return False
        thread.join(timeout=self._join_timeout())
        if thread.is_alive():
            log.warning("relay thread %s did not stop within %.0fs", thread.name, self._join_timeout())
            return True
        return False

    def _shutdown_locked(self):
        if self._stopped:
            return
        self.stop_ev.set()
        try:
            for thread in self.threads:
                self._join_thread(thread)
            self._join_thread(self._keepalive)
            self.pool.shutdown(wait=True, cancel_futures=False)
            self._close_finished_clients()
        finally:
            self._stopped = True

    def _close_finished_clients(self):
        self._closing = True
        with self._clients_lock:
            owned = list(self._clients.items())
        for ident, (thread, world) in owned:
            if thread.is_alive():
                log.warning("relay left the MCP client for %s open because that thread is still running", thread.name)
                continue
            world.close()
            with self._clients_lock:
                self._clients.pop(ident, None)
        if self._keepalive is not None and self._keepalive.is_alive():
            log.warning("relay left the reply client open because keepalive is still running")
            return
        with self._reply_lock:
            reply, self._reply = self._reply, None
        if reply is not None:
            reply.close()

    # ---------- polling ----------
    def _poll_loop(self):
        backoff = 0.5
        while not self.stop_ev.is_set():
            try:
                self.poll_once()
                backoff = 0.5
            except Exception as e:  # network/relay trouble: back off, never die, never log the key
                self.stats["errors"] += 1
                code = getattr(e, "code", "") or type(e).__name__
                self.last_error = code
                log.warning("relay.poll.failed category=%s error=%s at=%s", code, redact(f"{type(e).__name__}: {e}")[:200], _now())
                if not isinstance(e, WorldError):
                    log.exception("relay.poll.failed stack")
                if code in ("session_expired", "ReadTimeout", "ConnectTimeout", "ConnectError", "RemoteProtocolError"):
                    current = getattr(self._tl, "c", None)
                    if current is not None:
                        current.reset_session()
                        log.info("relay.session.reconnected reason=%s at=%s", code, _now())
                self.sleep(min(backoff, 10) * (0.5 + random.random())); backoff = min(backoff * 2, 10)

    def poll_once(self) -> bool:
        """One poll. True if at least one item was received."""
        self.stats["polls"] = self.stats.get("polls", 0) + 1
        t0 = time.monotonic()
        log.info("relay.poll.started wait_s=%s attempt=%s at=%s", self.wait_s, self.stats["polls"], _now())
        raw = self.client().call_tool("endpoint_inbox_next", {"wait_s": self.wait_s},
                                      read_timeout=self.wait_s + POLL_READ_SLACK_S, idempotent=True)
        dur_ms = int((time.monotonic() - t0) * 1000)
        self.last_poll_at = _now()
        if dur_ms > 8000:
            log.warning("relay poll slow dur_ms=%s wait_s=%s", dur_ms, self.wait_s)
        kind, items, reason = parse_inbox(raw)
        if kind == "empty":
            self.stats["empty"] = self.stats.get("empty", 0) + 1
            self.last_poll_ok_at = self.last_poll_at
            self.last_error = None
            log.info("relay.poll.empty duration_ms=%s keys=%s reason=%s at=%s", dur_ms, _keys(raw), reason, self.last_poll_at)
            log.info("relay.poll.completed duration_ms=%s result=empty at=%s", dur_ms, self.last_poll_at)
            return False
        if kind == "malformed":
            self.stats["malformed"] = self.stats.get("malformed", 0) + 1
            self.stats["errors"] += 1
            self.last_error = reason
            meta = _error_meta(raw)
            log.error("relay.poll.failed category=malformed_envelope reason=%s keys=%s error_meta=%s duration_ms=%s at=%s",
                      reason, _keys(raw), meta, dur_ms, self.last_poll_at)
            log.info("relay.poll.completed duration_ms=%s result=malformed at=%s", dur_ms, self.last_poll_at)
            if meta.startswith("dict:"):
                raise WorldError("inbox error envelope", meta.split(":", 1)[-1] or "inbox_error")
            return False
        self.last_poll_ok_at = self.last_poll_at
        self.last_error = None
        handled = False
        for it in items:
            handled = self._accept(it) or handled
        log.info("relay.poll.completed duration_ms=%s result=messages count=%s at=%s", dur_ms, len(items), self.last_poll_at)
        return handled

    def _accept(self, it: dict) -> bool:
        mid = str(it["message_id"])
        tool = it.get("tool") or it.get("name")
        self.last_message_at = _now()
        log.info("relay.message.received message_id=%s kind=%s tool=%s run_id=%s product_id=%s at=%s",
                 _safe_mid(mid), it.get("kind"), tool or "-", _run_id(it), _product_id(it), self.last_message_at)
        print(f"{time.strftime('%H:%M:%S')} relay item {mid[:12]} kind={it.get('kind')} tool={tool}", flush=True)  # no args, no key
        stored = None
        if self.inbox is not None:
            try:
                stored = self.inbox.persist(it)
                log.info("relay.message.persisted message_id=%s state=%s tool=%s run_id=%s product_id=%s at=%s",
                         _safe_mid(mid), stored["state"], tool or "-", _run_id(it), _product_id(it), _now())
                if stored["state"] == "replied" and isinstance(stored.get("reply"), dict):
                    with self._lock:
                        self.replied[mid] = stored["reply"]
            except Exception as e:
                log.exception("relay.message.persisted failed message_id=%s category=%s", _safe_mid(mid), type(e).__name__)
                return True
        with self._lock:
            if mid in self.replied or (stored and stored.get("state") == "replied"):
                prior = self.replied.get(mid) or (stored or {}).get("reply")
            elif mid in self.inflight or mid in self.pending_replies:
                prior = self.pending_replies.get(mid)
                if prior is None:
                    return True
            else:
                prior = None
                self.inflight.add(mid)
        if prior is not None:
            self._send_reply(mid, prior)
            return True
        if self._fast(it) and self._reply_first(it, mid):
            return True
        ack = self._ack(mid)
        if ack == "claimed":
            with self._lock:
                self.inflight.discard(mid)
            return True
        if ack == "ok" and self.inbox is not None:
            self.inbox.set_state(mid, "acknowledged")
        if ack == "ok":
            log.info("relay.message.acknowledged message_id=%s tool=%s at=%s", _safe_mid(mid), tool or "-", _now())
        else:
            log.warning("relay.message.acknowledged message_id=%s tool=%s state=uncertain category=ack_timeout at=%s",
                        _safe_mid(mid), tool or "-", _now())
        self.stats["items"] += 1
        log.info("relay.message.dispatched message_id=%s tool=%s fast=%s at=%s",
                 _safe_mid(mid), tool or "-", self._fast(it), _now())
        if self._fast(it):  # health/describe/order_status: answer on this poller thread, whose connection is always warm
            self.process(it)
        else:
            self.pool.submit(self.process, it)
        return True

    def _ack(self, mid: str) -> str:
        """Ack the inbox item. A timeout is not proof the claim failed, so processing still continues."""
        last = ""
        for attempt in range(3):
            try:
                result = self.client().call_tool("endpoint_inbox_ack", {"message_id": mid})
                if isinstance(result, dict) and (result.get("ok") is False or result.get("error")):
                    log.warning("relay.message.acknowledged message_id=%s state=claimed attempt=%s at=%s",
                                _safe_mid(mid), attempt + 1, _now())
                    return "claimed"
                return "ok"
            except WorldError as e:
                last = getattr(e, "code", "") or type(e).__name__
                transient = last in TRANSIENT_ACK or str(last).startswith("http_")
                log.warning("relay.message.acknowledged message_id=%s state=failed attempt=%s category=%s at=%s",
                            _safe_mid(mid), attempt + 1, last, _now())
                if last in CLAIMED_ACK:
                    return "claimed"
                if not transient:
                    return "uncertain"
                if attempt + 1 < 3:
                    self.sleep(0.2 * 2 ** attempt)
        return "uncertain"

    def _reply_first(self, it: dict, mid: str) -> bool:
        """Cheap items: answer at once and ack afterwards. Every relay round trip costs 1-2 s on a slow link and Sim Hours' health check
        allows about 5 s. If the relay refuses an unacked reply, return False and let the normal ack-then-reply path run."""
        reply = self._build(it)
        if self.inbox is not None:
            self.inbox.set_state(mid, "reply_pending", reply=reply)
        log.info("relay.reply.pending message_id=%s tool=%s at=%s", _safe_mid(mid), it.get("tool") or it.get("name") or "-", _now())
        try:
            self.client().call_tool("endpoint_reply", reply)
        except WorldError:
            log.warning("relay.reply.failed message_id=%s category=unacked_reply at=%s", _safe_mid(mid), _now())
            return False
        with self._lock:
            self.replied[mid] = reply
            self.pending_replies.pop(mid, None)
            self.inflight.discard(mid)
        if self.inbox is not None:
            self.inbox.set_state(mid, "replied", reply=reply)
        self.stats["items"] += 1; self.stats["replied"] += 1
        log.info("relay.reply.sent message_id=%s tool=%s at=%s", _safe_mid(mid), it.get("tool") or it.get("name") or "-", _now())
        print(f"{time.strftime('%H:%M:%S')} relay reply sent {mid[:12]}", flush=True)
        try:  # same session, after the reply: the health response is not waiting on this ack
            self.client().call_tool("endpoint_inbox_ack", {"message_id": mid})
            if self.inbox is not None:
                self.inbox.set_state(mid, "replied", reply=reply)
            log.info("relay.message.acknowledged message_id=%s tool=%s at=%s",
                     _safe_mid(mid), it.get("tool") or it.get("name") or "-", _now())
        except Exception:
            pass
        return True

    KEEPALIVE_S = 60.0
    FAST_TOOLS = ("describe", "order_status", "submit_order")

    def _fast(self, it: dict) -> bool:
        """Cheap, world-free items. A pool thread's connection may have gone stale while idle (a reconnect + TLS costs seconds
        and Sim Hours' health check allows about 5 s); the poller thread is on the wire all the time."""
        return str(it.get("kind") or "") == "health" or str(it.get("tool") or it.get("name") or "") in self.FAST_TOOLS

    # ---------- handling ----------
    def _build(self, it: dict) -> dict:
        mid = str(it["message_id"])
        try:
            reply = {"message_id": mid, "output": self.handle(it)}
            if len(json.dumps(reply["output"])) > MAX_OUTPUT:
                reply = {"message_id": mid, "error": "output exceeds 64 KiB"}
        except Exception as e:
            reply = {"message_id": mid, "error": f"{type(e).__name__}: {str(e)[:300]}"}
        return reply

    def process(self, it: dict):
        mid = str(it["message_id"])
        tool = it.get("tool") or it.get("name") or "-"
        with self._lock:
            self.active_processing += 1
        if self.inbox is not None:
            self.inbox.set_state(mid, "processing")
        log.info("relay.message.processing_started message_id=%s tool=%s run_id=%s product_id=%s at=%s",
                 _safe_mid(mid), tool, _run_id(it), _product_id(it), _now())
        try:
            reply = self._build(it)
            with self._lock:
                self.pending_replies[mid] = reply
                self.inflight.discard(mid)
            if self.inbox is not None:
                self.inbox.set_state(mid, "reply_pending", reply=reply)
            log.info("relay.reply.pending message_id=%s tool=%s at=%s", _safe_mid(mid), tool, _now())
            log.info("relay.message.processing_completed message_id=%s tool=%s at=%s", _safe_mid(mid), tool, _now())
            self._send_reply(mid, reply)
        finally:
            with self._lock:
                self.active_processing = max(0, self.active_processing - 1)

    def _retry_pending_replies(self):
        with self._lock:
            pending = list(self.pending_replies.items())
        for mid, reply in pending:
            self._send_reply(mid, reply)

    def _retry_reply(self, mid, reply):
        self._send_reply(mid, reply)

    def _send_reply(self, mid, reply) -> bool:
        for i in range(3):
            try:
                with self._reply_lock:
                    self._reply_client().call_tool("endpoint_reply", reply)
                with self._lock:
                    self.replied[mid] = reply
                    self.pending_replies.pop(mid, None)
                    self.inflight.discard(mid)
                if self.inbox is not None:
                    self.inbox.set_state(mid, "replied", reply=reply, bump=True)
                self.stats["replied"] += 1
                log.info("relay.reply.sent message_id=%s attempt=%s at=%s", _safe_mid(mid), i + 1, _now())
                print(f"{time.strftime('%H:%M:%S')} relay reply sent {mid[:12]}", flush=True)
                return True
            except WorldError as e:
                log.warning("relay.reply.failed message_id=%s attempt=%s category=%s at=%s",
                            _safe_mid(mid), i + 1, getattr(e, "code", "") or type(e).__name__, _now())
                log.warning("endpoint_reply failed (%s)", type(e).__name__)
                self.sleep(0.2 * 2 ** i)
        with self._lock:
            self.pending_replies[mid] = reply
        if self.inbox is not None:
            self.inbox.set_state(mid, "reply_pending", reply=reply, error="reply_exhausted")
        log.error("relay.reply.failed message_id=%s category=retry_exhausted state=reply_pending at=%s", _safe_mid(mid), _now())
        return False

    def handle(self, it: dict) -> dict:
        kind = str(it.get("kind") or "call")
        if kind == "webhook":
            return self._webhook(it)
        name = it.get("tool") or it.get("name") or it.get("method")
        if kind in ("health", "probe") and not name:
            return self.call_tool("describe", {})
        if kind in ("call", "health", "probe"):
            args = _json(it.get("arguments") or it.get("input") or it.get("args")) or {}
            if not isinstance(name, str) or not isinstance(args, dict):
                raise ValueError("call item needs a tool name and object arguments")
            return self.call_tool(name, args)
        raise ValueError(f"unsupported item kind {kind!r}")

    def _webhook(self, it: dict) -> dict:
        ev = _json(it.get("body") or it.get("payload") or it.get("event"))
        if not isinstance(ev, dict) or "type" not in ev:
            raise ValueError("webhook item has no event")
        pid = it.get("product_id") or self.current_product()
        if not pid:
            raise ValueError("no live product to receive the webhook")
        return self.dispatch_event(pid, ev, str(it.get("webhook_id") or it["message_id"]))

    # ---------- events back to the world ----------
    def send_event(self, event_type: str, data: dict):
        """run_webhook_send: UNVERIFIED argument names."""
        with self._reply_lock:
            return self._reply_client().call_tool("run_webhook_send", {"type": event_type, "data": data})


def _args(item: dict | None) -> dict:
    if not isinstance(item, dict):
        return {}
    raw = item.get("arguments") or item.get("input") or item.get("args") or {}
    parsed = _json(raw)
    return parsed if isinstance(parsed, dict) else {}


def _run_id(item: dict | None) -> str:
    args = _args(item)
    return str(args.get("run_id") or (item or {}).get("run_id") or "-")


def _product_id(item: dict | None) -> str:
    args = _args(item)
    return str(args.get("product_id") or (item or {}).get("product_id") or "-")
