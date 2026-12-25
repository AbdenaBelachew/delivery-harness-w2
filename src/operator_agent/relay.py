"""Relay SKELETON: the Operator connects OUT to the Sim Hours relay MCP server and answers HEALTH and PROBE items only.

Loop (copied from the documented Week 2 relay, whose protocol is partly UNVERIFIED): endpoint_inbox_next(wait_s) -> endpoint_reply(message_id, output | error) -> endpoint_inbox_ack(message_id).
Cheap items are answered first and acknowledged afterwards (the health window is about 5 s). An item offered again gets the SAME stored reply, never a recomputed one.

What this is NOT: it never runs a tool, an agent or the executor, and it never touches the policy, approvals, memory or mail. Any item that is not health or probe is answered with an explicit
"unsupported" error. The contract (`contract-check@1.0.0`), the item field names and the expected reply bodies for an Operator are UNVERIFIED: nothing in this repository describes them.
The reply bodies below are a best guess, labelled as such in the reply itself (`contract: "unverified"`).

Off unless OPERATOR_RELAY_URL and OPERATOR_RELAY_KEY are both set (deliberately not SIMHOURS_RELAY_*: the Week 2 harness polls with those, and two pollers on one key would steal each other's items).
The key is never logged, returned or put in an error."""
import logging
import random
import threading
import time
from datetime import datetime, timezone

log = logging.getLogger("operator_agent.relay")
DEFAULT_WAIT_S = 2
POLL_READ_SLACK_S = 20
MAX_OUTPUT = 64 * 1024
SUPPORTED = ("health", "probe")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_client(url: str, key: str, wait_s: int):
    from harness.world.client import McpWorld            # the existing Week 2 MCP client (unchanged); the key stays inside it
    return McpWorld(url, key, timeout=30, connect_timeout=5, read_timeout=wait_s + POLL_READ_SLACK_S + 10)


def _parse(raw):
    from harness.world.relay import parse_inbox          # Week 2's defensive envelope parser (unchanged)
    return parse_inbox(raw)


class OperatorRelay:
    def __init__(self, relay_url: str, relay_key: str, health_fn, *, client_factory=None, wait_s: int = DEFAULT_WAIT_S, sleep=time.sleep):
        if not relay_url or not relay_key:
            raise ValueError("relay url and key required")
        self.health_fn, self.wait_s, self.sleep = health_fn, int(wait_s), sleep
        self._new = client_factory or (lambda: _default_client(relay_url, relay_key, self.wait_s))
        self._client = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.replied: dict[str, dict] = {}            # message_id -> the reply that was confirmed; a re-offered item gets it again, nothing is recomputed
        self.pending: dict[str, dict] = {}            # built but not yet confirmed; retried first on every poll
        self.stats = {"polls": 0, "empty": 0, "items": 0, "health": 0, "probe": 0, "unsupported": 0, "replied": 0, "reply_failures": 0, "errors": 0}
        self.last_poll_ok_at = self.last_message_at = self.last_error = None

    # ---------- reporting (no secrets) ----------
    def status(self) -> dict:
        return {"enabled": True, "poller_alive": bool(self._thread and self._thread.is_alive() and not self._stop.is_set()), "last_successful_poll": self.last_poll_ok_at,
                "last_received_message": self.last_message_at, "pending_replies": len(self.pending), "last_error": self.last_error, "supported_kinds": list(SUPPORTED),
                "contract": "unverified", **self.stats}

    # ---------- lifecycle ----------
    def start(self):
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="operator-relay", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.wait_s + POLL_READ_SLACK_S + 15)
        if self._client is not None:
            try:
                self._client.close()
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

    # ---------- one item ----------
    def build_reply(self, it: dict) -> dict:
        mid = str(it["message_id"]); kind = str(it.get("kind") or "")
        if kind == "health":
            self.stats["health"] += 1
            out = {"service": "operator-agent", "contract": "unverified", **self.health_fn()}
        elif kind == "probe":
            self.stats["probe"] += 1
            out = {"ok": True, "service": "operator-agent", "probe": True, "contract": "unverified", "at": _now()}
        else:
            self.stats["unsupported"] += 1
            return {"message_id": mid, "error": f"unsupported item kind {kind!r}: this relay answers only {', '.join(SUPPORTED)}; no tool or agent was run"}
        return {"message_id": mid, "output": out}

    def _handle(self, it: dict):
        mid = str(it["message_id"]); self.last_message_at = _now(); self.stats["items"] += 1
        log.info("relay.message.received message_id=%s kind=%s at=%s", mid[:24], it.get("kind"), self.last_message_at)
        reply = self.replied.get(mid) or self.pending.get(mid)
        if reply is None:
            try:
                reply = self.build_reply(it)
            except Exception as e:
                reply = {"message_id": mid, "error": f"{type(e).__name__}: health could not be computed"}
            self.pending[mid] = reply
        if self._send(mid, reply):
            self._ack(mid)

    def _send(self, mid: str, reply: dict) -> bool:
        try:
            self.client().call_tool("endpoint_reply", reply)
        except Exception as e:
            self.stats["reply_failures"] += 1
            log.warning("relay.reply.failed message_id=%s category=%s at=%s", mid[:24], getattr(e, "code", "") or type(e).__name__, _now())
            return False
        self.replied[mid] = reply; self.pending.pop(mid, None); self.stats["replied"] += 1
        log.info("relay.reply.sent message_id=%s at=%s", mid[:24], _now())
        return True

    def _ack(self, mid: str):
        try:
            self.client().call_tool("endpoint_inbox_ack", {"message_id": mid})
        except Exception:
            pass                                                     # the reply is what matters; an unacked item is offered again and gets the stored reply

    def _retry_pending(self):
        for mid, reply in list(self.pending.items()):
            if self._send(mid, reply):
                self._ack(mid)
