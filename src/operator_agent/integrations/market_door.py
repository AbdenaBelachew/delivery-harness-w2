"""Session-scoped client for the Sim Hours world MCP door (the 'Market Week' tools: CRM, calendar, team chat, approvals, channels).

The tool names come from the Week 3 brief, plus crm_apply_owner_policy and crm_record_inbound_contact, which the practice run's tool pins (run.started) list but the brief does not. The token lives in memory only: it is never written to the database, an audit row, a log line or an error message,
and it is dropped on stop. UNVERIFIED against a real run: the key that carries the token inside `world`, the argument name `idempotency_key`, and every tool's arguments.

LIMITATIONS (nothing here is verified against Sim Hours): the key that carries the operator token, the world tools' argument schemas, the idempotency argument name, and the event payload fields are
UNVERIFIED; the owner-change policy refresh (policy_list / policy_read) is NOT implemented; virtual-time tick handling is NOT implemented (follow-up timing still uses real time); and the Operator's own
outbound mail and calendar still use the sandbox services, not these world tools.
"""
import hashlib
import inspect
import json
import logging
import threading
import time

READ_TOOLS = frozenset({"view", "policy_list", "policy_read", "ask_person", "crm_list_leads", "crm_get_lead", "crm_get_delivery_order", "calendar_list_slots", "calendar_list_bookings",
                        "teamchat_get_approval", "world_channel_list", "world_channel_inbox", "world_channel_metrics"})
WRITE_TOOLS = frozenset({"crm_upsert_lead", "crm_request_discount", "crm_create_quote", "crm_submit_delivery_order", "crm_record_opt_out", "calendar_book_call", "crm_apply_owner_policy", "crm_record_inbound_contact",
                         "teamchat_post", "teamchat_request_approval", "world_channel_send"})
TOOLS = READ_TOOLS | WRITE_TOOLS
TOKEN_KEYS = ("operator_token", "token", "access_token", "bearer_token")


class DoorError(RuntimeError):
    """The door is closed, was never opened, or the tool is not one the brief names. Never carries a token."""


def extract_door(world: dict) -> tuple[str, str, str | None] | None:
    """(mcp_url, token, expires_at) from a start_session `world` object, or None when there is no usable token."""
    if not isinstance(world, dict) or not isinstance(world.get("mcp_url"), str) or not world["mcp_url"]:
        return None
    token = next((world[k] for k in TOKEN_KEYS if isinstance(world.get(k), str) and world[k]), None)
    if token is None:
        named = [v for k, v in world.items() if k.endswith("_token") and isinstance(v, str) and v]
        token = named[0] if len(named) == 1 else None
    if token is None:
        return None
    exp = world.get("expires_at")
    return world["mcp_url"], token, exp if isinstance(exp, str) else None


log = logging.getLogger("operator_agent.market_door")
SLOW_READ_TIMEOUT_S = {"ask_person": 90.0}      # a simulated person takes about 20 s per answer and the world answers one call at a time: two asks queued exceed the 30 s default


def idempotency_key(run_id: str, tool: str, args: dict) -> str:
    """Deterministic: the same run, tool and arguments always give the same key, so a retried write is never a second write."""
    body = json.dumps({k: v for k, v in args.items() if k != "idempotency_key"}, sort_keys=True, default=str, separators=(",", ":"))
    return "op-" + hashlib.sha256(f"{run_id}|{tool}|{body}".encode()).hexdigest()[:40]


def _default_client(url: str, token: str, expires_at: str | None):
    from harness.world.client import McpWorld            # the existing Week 2 MCP client (unchanged); the token stays inside it
    return McpWorld(url, token, timeout=30, expires_at=expires_at)


def _takes_read_timeout(client) -> bool:
    try:
        return "read_timeout" in inspect.signature(client.call_tool).parameters
    except (TypeError, ValueError):
        return False


class MarketDoor:
    def __init__(self, client_factory=None):
        self._factory = client_factory or _default_client
        self._lock = threading.Lock()
        self._client = None
        self.run_id: str | None = None
        self.opened = 0
        self.calls = 0

    @property
    def is_open(self) -> bool:
        return self._client is not None

    def open(self, run_id: str, world: dict) -> bool:
        """True when a door was opened. A second session replaces the first; a world without a usable token leaves the door closed."""
        found = extract_door(world)
        with self._lock:
            self._drop()
            if found is None:
                return False
            self._client, self.run_id = self._factory(*found), run_id
            self.opened += 1
            return True

    def close(self) -> None:
        with self._lock:
            self._drop()

    def _drop(self) -> None:
        c, self._client = self._client, None
        if c is not None:
            try:
                c.close()
            except Exception:                              # closing must never block a stop
                pass

    def call(self, tool: str, args: dict | None = None, *, read_timeout: float | None = None) -> dict:
        """`read_timeout` bounds this one call: it replaces the usual timeout, and an attempt that may have reached the world is not repeated."""
        if tool not in TOOLS:
            raise DoorError(f"{tool} is not a world tool named in the brief")
        args = dict(args or {})
        with self._lock:
            c, run_id = self._client, self.run_id
        if c is None:
            raise DoorError("the world door is closed (no session, no token, or stopped)")
        write = tool in WRITE_TOOLS
        if write and not args.get("idempotency_key"):
            args["idempotency_key"] = idempotency_key(run_id or "", tool, args)
        self.calls += 1
        kw: dict = {"idempotent": not write and read_timeout is None}
        limit = read_timeout or SLOW_READ_TIMEOUT_S.get(tool)
        if limit and _takes_read_timeout(c):
            kw["read_timeout"] = limit
        t0 = time.monotonic()
        try:
            out = c.call_tool(tool, args, **kw)
        except Exception as e:                           # names and durations only, never arguments or tokens
            log.info("world.call tool=%s outcome=error:%s dur_ms=%d", tool, type(e).__name__, int((time.monotonic() - t0) * 1000))
            raise
        log.info("world.call tool=%s outcome=ok dur_ms=%d", tool, int((time.monotonic() - t0) * 1000))
        return out

    def list_tools(self) -> list[dict]:
        """tools/list on the open door (read-only): the real tool names and input schemas this token can call."""
        with self._lock:
            c = self._client
        if c is None:
            raise DoorError("the world door is closed (no session, no token, or stopped)")
        return c.list_tools()

    def status(self) -> dict:
        return {"open": self.is_open, "run_id": self.run_id, "opened": self.opened, "calls": self.calls}
