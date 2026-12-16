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
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from harness.world.client import McpWorld, WorldError

log = logging.getLogger("harness.relay")
MAX_OUTPUT = 64 * 1024
POLLERS = 2  # the relay allows at most 4 concurrent polls


def _item(res: dict) -> dict | None:
    it = res.get("item") or (res.get("items") or [None])[0] or (res if res.get("message_id") else None)
    return it if isinstance(it, dict) and it.get("message_id") else None


def _json(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


class RelayWorker:
    def __init__(self, relay_url: str, relay_key: str, call_tool, dispatch_event, current_product, *, client_factory=None,
                 wait_s: int = 25, workers: int = 8, sleep=time.sleep):
        if not relay_url or not relay_key:
            raise ValueError("relay url and key required")
        self.call_tool, self.dispatch_event, self.current_product = call_tool, dispatch_event, current_product
        self._new = client_factory or (lambda: McpWorld(relay_url, relay_key, timeout=wait_s + 15))
        self.wait_s, self.sleep = wait_s, sleep
        self.stop_ev = threading.Event()
        self.pool = ThreadPoolExecutor(workers, thread_name_prefix="relay-work")
        self._tl = threading.local()
        self._lock = threading.Lock()
        self.inflight: set[str] = set()
        self.replied: dict[str, dict] = {}   # message_id -> the reply we sent (a re-offered item gets the same reply, no rerun)
        self.threads: list[threading.Thread] = []
        self.stats = {"items": 0, "replied": 0, "errors": 0}

    def client(self) -> McpWorld:
        c = getattr(self._tl, "c", None)
        if c is None:
            c = self._tl.c = self._new()
        return c

    # ---------- lifecycle ----------
    def _warm(self, n: int):
        """Open an MCP session in every worker thread now, so the first real item is not delayed by the initialize handshake
        (Sim Hours' health check allows about 5 s)."""
        gate = threading.Barrier(n, timeout=30)
        def task():
            try:
                self.client()._rpc("ping")
                gate.wait()
            except Exception as e:
                log.warning("relay warm-up failed: %s", type(e).__name__)
        for f in [self.pool.submit(task) for _ in range(n)]:
            f.result(timeout=60)

    def start(self):
        def warm():  # in the background: never block startup, and the pollers are already serving
            try:
                self._warm(self.pool._max_workers)
            except Exception as e:
                log.warning("relay warm-up skipped: %s", type(e).__name__)
        threading.Thread(target=warm, name="relay-warm", daemon=True).start()

        def keepalive():  # idle connections go stale (a reconnect costs seconds): ping every worker thread's session now and then
            while not self.stop_ev.wait(self.KEEPALIVE_S):
                for _ in range(self.pool._max_workers):  # plain pings, no barrier: never hold a worker waiting for the others
                    try:
                        self.pool.submit(lambda: self.client()._rpc("ping"))
                    except Exception:
                        break
        threading.Thread(target=keepalive, name="relay-keepalive", daemon=True).start()
        for i in range(POLLERS):
            t = threading.Thread(target=self._poll_loop, name=f"relay-poll-{i}", daemon=True)
            t.start(); self.threads.append(t)

    def stop(self):
        self.stop_ev.set()
        for t in self.threads:
            t.join(timeout=self.wait_s + 20)
        self.pool.shutdown(wait=True, cancel_futures=False)

    # ---------- polling ----------
    def _poll_loop(self):
        backoff = 0.5
        while not self.stop_ev.is_set():
            try:
                self.poll_once()
                backoff = 0.5
            except Exception as e:  # network/relay trouble: back off, never die, never log the key
                self.stats["errors"] += 1
                log.warning("relay poll failed: %s", type(e).__name__)
                self.sleep(min(backoff, 10)); backoff *= 2

    def poll_once(self) -> bool:
        self.stats['polls'] = self.stats.get('polls', 0) + 1
        """One poll. True if an item was received."""
        it = _item(self.client().call_tool("endpoint_inbox_next", {"wait_s": self.wait_s}))
        if not it:
            return False
        mid = str(it["message_id"])
        print(f"{time.strftime('%H:%M:%S')} relay item {mid[:12]} kind={it.get('kind')} tool={it.get('tool') or it.get('name')}", flush=True)  # no args, no key
        with self._lock:
            if mid in self.replied:  # offered again although we already answered (our reply may have been lost)
                prior = self.replied[mid]
            elif mid in self.inflight:
                return True
            else:
                prior = None
                self.inflight.add(mid)
        if prior is not None:
            self._send_reply(mid, prior)
            return True
        if self._fast(it) and self._reply_first(it, mid):
            return True
        try:
            self.client().call_tool("endpoint_inbox_ack", {"message_id": mid})
        except WorldError:  # claimed elsewhere (or expired): not ours to handle
            with self._lock:
                self.inflight.discard(mid)
            return True
        self.stats["items"] += 1
        if self._fast(it):  # health/describe/order_status: answer on this poller thread, whose connection is always warm
            self.process(it)
        else:
            self.pool.submit(self.process, it)
        return True

    def _reply_first(self, it: dict, mid: str) -> bool:
        """Cheap items: answer at once and ack afterwards. Every relay round trip costs 1-2 s on a slow link and Sim Hours' health check
        allows about 5 s. If the relay refuses an unacked reply, return False and let the normal ack-then-reply path run."""
        reply = self._build(it)
        try:
            self.client().call_tool("endpoint_reply", reply)
        except WorldError:
            return False
        with self._lock:
            self.replied[mid] = reply
            self.inflight.discard(mid)
        self.stats["items"] += 1; self.stats["replied"] += 1
        print(f"{time.strftime('%H:%M:%S')} relay reply sent {mid[:12]}", flush=True)

        def late_ack():  # tidy up so the relay does not re-offer it; an error here changes nothing
            try:
                self.client().call_tool("endpoint_inbox_ack", {"message_id": mid})
            except Exception:
                pass
        self.pool.submit(late_ack)
        return True

    KEEPALIVE_S = 25.0
    FAST_TOOLS = ("describe", "order_status")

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
        reply = self._build(it)
        with self._lock:
            self.replied[mid] = reply
            self.inflight.discard(mid)
        self._send_reply(mid, reply)

    def _send_reply(self, mid, reply):
        for i in range(3):
            try:
                self.client().call_tool("endpoint_reply", reply)
                self.stats["replied"] += 1
                print(f"{time.strftime('%H:%M:%S')} relay reply sent {mid[:12]}", flush=True)
                return
            except WorldError as e:
                log.warning("endpoint_reply failed (%s)", type(e).__name__)
                self.sleep(0.2 * 2 ** i)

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
        return self.client().call_tool("run_webhook_send", {"type": event_type, "data": data})
