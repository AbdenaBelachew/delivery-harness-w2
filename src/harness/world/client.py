"""Sim Hours world client: MCP (Streamable HTTP, JSON-RPC) with Authorization: Bearer <token>.

Tool names and argument names come from the official brief: view, ask_person(persona_id, question<=500 chars),
mark_build_complete(order_id, release), report_change_live(order_id, version, commit_sha, endpoints), practice_reset.
UNVERIFIED: the exact shape of `view` and of ask_person replies is not specified in the brief, so those are parsed
defensively (see _people / _reply) and must be checked against a real run.
"""
import json
import logging
import random
import threading
import time
from typing import Protocol
from urllib.parse import urlparse

import httpx

log = logging.getLogger("harness.mcp")
# The relay publishes a poll cap, not a session cap. Initialize one session at a time so a cold
# start cannot open several handshakes that the server then leaves unanswered.
_INIT_SLOTS = threading.BoundedSemaphore(1)
_RETRY_STATUS = {429, 502, 503, 504}
BACKOFF_S = (2.0, 4.0, 8.0)
_TERMINAL_CODES = {"auth", "token_expired", "run_ended", "run_expired"}
_HTTPS = "https://"
_READ_ONLY_METHODS = {"initialize", "tools/list", "ping"}
_READ_ONLY_TOOLS = {"view"}
_CONNECT_FAILURES = {"ConnectTimeout", "ConnectError"}
_AMBIGUOUS_TRANSPORT = {"RemoteProtocolError", "ReadError"}


def https_url(url: str | None) -> str:
    """Return a contract-legal HTTPS URL, or empty when the value must be omitted."""
    raw = (url or "").strip()
    if raw.startswith(_HTTPS) and " " not in raw and 8 < len(raw) <= 500:
        return raw
    return ""


def https_endpoints(endpoints: dict | None) -> dict:
    if not isinstance(endpoints, dict):
        return {}
    out = {}
    for key, value in endpoints.items():
        url = https_url(value if isinstance(value, str) else "")
        if isinstance(key, str) and key and url:
            out[key] = url
    return out


def release_urls(public_url: str, product_id: str) -> tuple[str, dict]:
    base = https_url((public_url or "").rstrip("/"))
    if not base:
        return "", {}
    return f"{base}/webhooks/{product_id}", {"health": f"{base}/healthz"}


def world_mcp_url(payload: dict | None) -> str:
    world = payload.get("world") if isinstance(payload, dict) else None
    if not isinstance(world, dict):
        return ""
    return str(world.get("mcp_url") or "").strip()


def background_world_allowed(payload: dict | None) -> bool:
    """Background World calls require an https:// URL. Check-contract orders may carry a synthetic value.

    Orders with no world object keep the injected test double. A present non-HTTPS URL is never rewritten
    and is never passed to McpWorld.
    """
    world = payload.get("world") if isinstance(payload, dict) else None
    if not isinstance(world, dict):
        return True
    return world_mcp_url(payload).startswith(_HTTPS)


class World(Protocol):
    def brief(self, order_id: str) -> dict:
        return _brief(self.view())

    def ask(self, order_id: str, person_id: str, question: str) -> str: ...

    def report_change_live(self, order_id: str, product_id: str, version: str, commit: str, endpoints: dict | None = None) -> None: ...


class WorldError(Exception):
    def __init__(self, msg: str, code: str = ""):
        super().__init__(msg)
        self.code = code


class _Retry(Exception):
    """A transient HTTP status. Not a failure until the retry budget is spent."""

    def __init__(self, category: str, status: int):
        self.category, self.status = category, status


class McpWorld:
    def __init__(self, mcp_url: str, factory_token: str, *, timeout: float = 30.0, retries: int = 4,
                 client: httpx.Client | None = None, sleep=time.sleep, connect_timeout: float = 5.0,
                 read_timeout: float | None = None, expires_at: str | None = None):
        if not mcp_url or not factory_token:
            raise ValueError("mcp_url and factory_token required")
        self.url, self._token = mcp_url, factory_token  # token never logged or put in errors
        self.expires_at = expires_at
        self.read_timeout = float(read_timeout if read_timeout is not None else timeout)
        self.connect_timeout = float(connect_timeout)
        self._owns_client = client is None
        self.http = client or self._new_http()
        self.retries, self.sleep = retries, sleep
        self._session: str | None = None
        self._ready = False
        self._id = 0
        self._init_lock = threading.Lock()
        self._call_lock = threading.Lock()
        self._http_lock = threading.Lock()

    def close(self):
        self.reset_session()
        if self._owns_client:
            self.http.close()

    def reset_session(self):
        """Drop a session that failed or was rejected. The next call initializes again."""
        self._ready = False
        self._session = None

    def _new_http(self) -> httpx.Client:
        return httpx.Client(
            timeout=httpx.Timeout(connect=self.connect_timeout, read=self.read_timeout, write=10.0, pool=5.0),
            follow_redirects=False, limits=httpx.Limits(max_connections=2, max_keepalive_connections=2))

    def recover_connection(self, reason: str = ""):
        """Drop a broken session and, when this client owns the HTTP pool, open a fresh connection."""
        self.reset_session()
        log.info("mcp.connection.reset reason=%s", reason or "-")
        if not self._owns_client:
            return
        with self._http_lock:
            old = self.http
            self.http = self._new_http()
        try:
            old.close()
        except Exception:
            pass

    @staticmethod
    def read_only(method: str, tool: str = "", *, notification: bool = False, idempotent: bool = False) -> bool:
        """True when repeating the call cannot change world state."""
        if idempotent or notification or method in _READ_ONLY_METHODS:
            return True
        return method == "tools/call" and tool in _READ_ONLY_TOOLS

    # ---------- transport ----------
    def _headers(self) -> dict:
        h = {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json",
             "Accept": "application/json, text/event-stream"}
        if self._session:
            h["Mcp-Session-Id"] = self._session
        return h

    def _note(self, method, rid, dur_ms, status, category, retry, session_present, tool=""):
        log.info("mcp method=%s tool=%s id=%s status=%s dur_ms=%s session=%s retry=%s category=%s",
                 method, tool or "-", rid if rid is not None else "-", status if status is not None else "-",
                 dur_ms, "yes" if session_present else "no", retry, category)

    @staticmethod
    def _parse(resp: httpx.Response, rid) -> dict | None:
        if resp.status_code == 202 or not resp.content:
            return None
        if "text/event-stream" in resp.headers.get("content-type", ""):
            for line in resp.text.splitlines():
                if line.startswith("data:"):
                    try:
                        m = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    if isinstance(m, dict) and m.get("id") == rid:
                        return m
            raise WorldError("no response message in event stream")
        m = resp.json()
        return m if isinstance(m, dict) else None

    def _finish(self, r: httpx.Response, method, rid, notification, had_session, t0, attempt, deadline=None, tool=""):
        status = r.status_code
        dur = int((time.monotonic() - t0) * 1000)
        if status in (401, 403):
            r.read()
            self.reset_session()
            self._note(method, rid, dur, status, "auth", attempt, had_session, tool)
            raise WorldError(f"world http {status}", "auth")
        if status == 404 and had_session:
            r.read()
            self.reset_session()
            self._note(method, rid, dur, status, "session_expired", attempt, had_session, tool)
            raise WorldError("world http 404", "session_expired")
        if status in _RETRY_STATUS:
            r.read()
            self._note(method, rid, dur, status, f"http_{status}", attempt, had_session, tool)
            raise _Retry(f"http_{status}", status)
        if status >= 400:
            r.read()
            self._note(method, rid, dur, status, f"http_{status}", attempt, had_session, tool)
            raise WorldError(f"world http {status}", f"http_{status}")
        if "mcp-session-id" in r.headers:
            self._session = r.headers["mcp-session-id"]
        ctype = r.headers.get("content-type", "")
        if "text/event-stream" in ctype:
            parsed = self._sse(r, rid, deadline)
        else:
            if deadline is not None and time.monotonic() > deadline:
                raise WorldError("world unavailable: ReadTimeout", "ReadTimeout")
            parsed = self._body(status, r.read(), rid)
            if deadline is not None and time.monotonic() > deadline:
                raise WorldError("world unavailable: ReadTimeout", "ReadTimeout")
        self._note(method, rid, dur, status, "ok", attempt, had_session, tool)
        if parsed is None and not notification and status != 202:
            raise WorldError("empty response", "empty")
        return parsed

    @staticmethod
    def _sse(r: httpx.Response, rid, deadline=None) -> dict | None:
        """Stop at the matching JSON-RPC event. Do not wait for the server to close the stream.
        Keepalive comments must not extend the call past the read deadline: a health check only waits a few seconds."""
        if r.status_code == 202:
            return None
        for line in r.iter_lines():
            if deadline is not None and time.monotonic() > deadline:
                raise WorldError("world unavailable: ReadTimeout", "ReadTimeout")
            if not line.startswith("data:"):
                continue
            try:
                message = json.loads(line[5:].strip())
            except ValueError:
                continue
            if isinstance(message, dict) and (rid is None or message.get("id") == rid):
                return message
        if rid is None:
            return None
        raise WorldError("no response message in event stream", "invalid_response")

    @staticmethod
    def _body(status: int, raw: bytes, rid) -> dict | None:
        if status == 202 or not raw:
            return None
        try:
            message = json.loads(raw)
        except ValueError:
            raise WorldError("invalid response format", "invalid_response") from None
        return message if isinstance(message, dict) else None

    def _timeout(self, read: float | None) -> httpx.Timeout:
        return httpx.Timeout(connect=self.connect_timeout, read=float(read or self.read_timeout), write=10.0, pool=5.0)

    def _safe_to_retry(self, method: str, tool: str, notification: bool, idempotent: bool, category: str) -> bool:
        """Connect failures never reached the server. Ambiguous transport and 5xx may have executed."""
        if category in _CONNECT_FAILURES:
            return True
        if not self.read_only(method, tool, notification=notification, idempotent=idempotent):
            return False
        return category in _AMBIGUOUS_TRANSPORT or str(category).startswith("http_")

    def _outcome(self, method, tool, attempts, category, t0, outcome):
        log.info("mcp.outcome method=%s tool=%s attempts=%s outcome=%s category=%s dur_ms=%s",
                 method, tool or "-", attempts, outcome, category, int((time.monotonic() - t0) * 1000))

    def _post(self, msg: dict, *, read_timeout: float | None = None, idempotent: bool = False) -> dict | None:
        """One HTTP POST. Read-only calls retry connect failures, RemoteProtocolError, ReadError and
        429/502/503/504 with the configured backoff. Mutating calls retry only when the connection never
        opened. A transport error is not treated as proof that a mutating call did not execute. A read
        timeout is not retried: the server may already have accepted the call."""
        self._refuse_if_expired()
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        tool = str(params.get("name") or "") if method == "tools/call" else ""
        rid = msg.get("id")
        notification = "id" not in msg
        last = "unknown"
        call_t0 = time.monotonic()
        for attempt in range(self.retries):
            scheme = urlparse(self.url).scheme
            if scheme not in ("http", "https"):
                raise WorldError("world url is not http(s)", "protocol")
            had_session = self._session is not None
            t0 = time.monotonic()
            status = None
            category = "unknown"
            limit = float(read_timeout or self.read_timeout)
            try:
                with self.http.stream("POST", self.url, json=msg, headers=self._headers(), timeout=self._timeout(read_timeout)) as r:
                    parsed = self._finish(r, method, rid, notification, had_session, t0, attempt, t0 + limit, tool)
                self._outcome(method, tool, attempt + 1, "ok", call_t0, "ok")
                return parsed
            except httpx.UnsupportedProtocol:
                self._note(method, rid, 0, None, "protocol", attempt, had_session, tool)
                self._outcome(method, tool, attempt + 1, "protocol", call_t0, "failed")
                raise WorldError("world url is not http(s)", "protocol") from None
            except httpx.ConnectTimeout:
                category = "ConnectTimeout"
            except httpx.ReadTimeout:
                self._note(method, rid, int((time.monotonic() - t0) * 1000), None, "ReadTimeout", attempt, had_session, tool)
                self._outcome(method, tool, attempt + 1, "ReadTimeout", call_t0, "failed")
                raise WorldError("world unavailable: ReadTimeout", "ReadTimeout") from None
            except WorldError as e:
                if e.code == "ReadTimeout":
                    self._note(method, rid, int((time.monotonic() - t0) * 1000), None, "ReadTimeout", attempt, had_session, tool)
                self._outcome(method, tool, attempt + 1, e.code or type(e).__name__, call_t0, "failed")
                raise
            except httpx.ConnectError:
                category = "ConnectError"
            except (httpx.RemoteProtocolError, httpx.ReadError) as e:
                category = type(e).__name__
            except httpx.HTTPError as e:
                category = type(e).__name__
            except _Retry as retry:
                category = retry.category
                status = retry.status
            last = category
            dur = int((time.monotonic() - t0) * 1000)
            self._note(method, rid, dur, status, category, attempt, had_session, tool)
            retryable = self._safe_to_retry(method, tool, notification, idempotent, category)
            if category in _CONNECT_FAILURES or category in _AMBIGUOUS_TRANSPORT or str(category).startswith("http_"):
                if category in _CONNECT_FAILURES or category in _AMBIGUOUS_TRANSPORT:
                    self.recover_connection(category)
            if not retryable:
                ambiguous = category in _AMBIGUOUS_TRANSPORT or str(category).startswith("http_")
                self._outcome(method, tool, attempt + 1, category, call_t0, "ambiguous" if ambiguous else "failed")
                suffix = "; remote outcome unknown" if ambiguous else ""
                raise WorldError(f"world unavailable: {category}{suffix}", category)
            if attempt + 1 >= self.retries:
                break
            delay = BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)]
            self.sleep(delay * (0.5 + random.random()))
            if method != "initialize" and not notification and not self._ready:
                self._ensure(read_timeout)
        self._outcome(method, tool, self.retries, last, call_t0, "failed")
        raise WorldError(f"world unavailable: {last}", last)

    def _refuse_if_expired(self):
        if not self.expires_at:
            return
        try:
            from datetime import datetime, timezone
            raw = self.expires_at.replace("Z", "+00:00")
            when = datetime.fromisoformat(raw)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
        except ValueError:
            return
        if datetime.now(timezone.utc) >= when:
            raise WorldError("world token expired", "token_expired")

    def _ensure(self, read_timeout: float | None = None):
        """Initialize once per client. Concurrent callers share that one handshake. A failed handshake
        leaves the client uninitialized so the next call can try again with a new session."""
        if self._ready:
            return
        with self._init_lock:
            if self._ready:
                return
            self._session = None
            with _INIT_SLOTS:
                self._id += 1
                init_id = self._id
                try:
                    result = self._post({
                        "jsonrpc": "2.0", "id": init_id, "method": "initialize",
                        "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                                   "clientInfo": {"name": "verified-delivery-harness", "version": "0.1.0"}},
                    }, read_timeout=min(self.read_timeout, 25.0), idempotent=True)
                    if not result or "error" in result:
                        raise WorldError("initialize rejected", "protocol")
                    self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, idempotent=True)
                except Exception:
                    self.reset_session()
                    raise
                self._ready = True

    def _rpc(self, method: str, params: dict | None = None, *, read_timeout: float | None = None, idempotent: bool = False) -> dict:
        if method != "initialize":
            self._ensure(read_timeout)
        with self._call_lock:
            self._id += 1
            rid = self._id
            msg = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}
        try:
            m = self._post(msg, read_timeout=read_timeout, idempotent=idempotent)
        except WorldError as e:
            if e.code != "session_expired":
                raise
            self._ensure(read_timeout)
            m = self._post(msg, read_timeout=read_timeout, idempotent=idempotent)
        if not m:
            raise WorldError("empty response", "empty")
        if "error" in m:
            raise WorldError(f"rpc error {m['error'].get('code')}: {m['error'].get('message')}", "rpc")
        return m.get("result") or {}

    def call_tool(self, name: str, args: dict | None = None, *, read_timeout: float | None = None, idempotent: bool = False) -> dict:
        """Call a world tool. The world wraps every result as {"ok","data","error":{"code","message"},"grade"}: return `data`,
        raise WorldError(code=...) on ok=false or isError. Non-idempotent tools are not retried after a timeout."""
        res = self._rpc("tools/call", {"name": name, "arguments": args or {}}, read_timeout=read_timeout, idempotent=idempotent)
        data = res.get("structuredContent")
        if data is None:
            text = "".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
            try:
                data = json.loads(text)
            except ValueError:
                data = {"text": text}
        for _ in range(3):  # envelopes nest: {"ok","data":{"status","response","tool"}}
            if isinstance(data, dict) and "ok" in data and ("data" in data or "error" in data):
                if data.get("ok") is False or res.get("isError"):
                    e = data.get("error") or {}
                    code = str(e.get("code") or "")
                    if code in ("run_ended", "run_expired"):
                        raise WorldError(f"{name} failed: {code}", code)
                    raise WorldError(f"{name} failed: {e.get('code')}: {str(e.get('message'))[:200]}", str(e.get("code") or ""))
                data = data.get("data")
            elif isinstance(data, dict) and "response" in data and "tool" in data:  # scenario-service envelope
                r = data["response"]
                if str(data.get("status", "ok")) != "ok" or res.get("isError"):
                    code = r.get("error") if isinstance(r, dict) else None
                    raise WorldError(f"{name} failed: {code or data.get('status')}", str(code or data.get("status")))
                data = r
            else:
                break
        if res.get("isError") and not isinstance(data, dict):
            raise WorldError(f"{name} failed")
        return data if isinstance(data, dict) else {"value": data}

    def list_tools(self) -> list[dict]:
        """Dynamic tool discovery: the tools (and schemas) this token can call."""
        return self._rpc("tools/list", idempotent=True).get("tools", [])

    def verify_tools(self) -> list[str]:
        """tools/list -> problems (empty when every tool the factory flow needs exists)."""
        from harness.world.contract import check_tools
        return check_tools(self.list_tools())

    # ---------- world tools ----------
    def view(self) -> dict:
        return self.call_tool("view", idempotent=True)

    def brief(self, order_id: str) -> dict:
        return _brief(self.view())

    def ask_detail(self, order_id: str, person_id: str, question: str) -> tuple[str, dict]:
        """Reply text plus the full structured reply, so discovery can persist every field the persona returned."""
        raw = self.call_tool("ask_person", {"persona_id": person_id, "question": question[:500]})
        return _reply(raw), raw

    def ask(self, order_id: str, person_id: str, question: str) -> str:
        return self.ask_detail(order_id, person_id, question)[0]

    def mark_build_complete(self, order_id: str, release: dict) -> dict:
        return self.call_tool("mark_build_complete", {"order_id": order_id, "release": release}, idempotent=True)  # repeat returns first result

    def report_change_live(self, order_id: str, product_id: str, version: str, commit: str, endpoints: dict | None = None) -> dict:
        args = {"order_id": order_id, "version": version}
        if commit:
            args["commit_sha"] = commit
        clean = https_endpoints(endpoints)
        if clean:
            args["endpoints"] = clean
        return self.call_tool("report_change_live", args)

    def practice_reset(self) -> dict:
        return self.call_tool("practice_reset")


def _brief(v: dict) -> dict:
    """Parse view defensively: client and people may sit on the root or inside a brief object."""
    nested = v.get("brief") if isinstance(v.get("brief"), dict) else {}
    raw_brief = v.get("brief")
    if isinstance(raw_brief, str) and raw_brief.strip():
        summary = raw_brief
    elif nested:
        summary = str(nested.get("summary") or nested.get("text") or nested.get("order") or nested.get("brief") or "") or json.dumps(nested)
    elif isinstance(v.get("scenario"), str):
        summary = v.get("scenario") or ""
    else:
        summary = ""
    client = str(
        v.get("client") or v.get("client_name") or nested.get("client") or nested.get("client_name") or nested.get("name") or ""
    )
    people = _people(v) or _people(nested)
    return {"client": client, "summary": summary, "people": people, "raw": v}


def _role_hints(role: str) -> list[str]:
    low = (role or "").lower()
    if "kitchen" in low:
        return ["Ask me about the kitchen, cutoffs or what goes in a box."]
    if any(k in low for k in ("care", "support", "customer")):
        return ["Ask me about skips, pauses and address changes."]
    if any(k in low for k in ("refund", "credit", "invoice", "billing")):
        return ["Ask me about refunds, credits or invoices."]
    if any(k in low for k in ("account", "office", "finance")):
        return ["Ask me about billing and office accounts."]
    return []


def _people(v: dict) -> list[dict]:
    raw = v.get("people") or v.get("personas") or []
    raw = list(raw.values()) if isinstance(raw, dict) else raw
    out = []
    for p in raw if isinstance(raw, list) else []:
        if isinstance(p, dict):
            pid = p.get("id") or p.get("persona_id")
            if pid:
                raw_hints = p.get("suggested_questions") or p.get("hints") or p.get("hint") or []
                if isinstance(raw_hints, str):
                    raw_hints = [raw_hints]
                hints = [str(q) for q in raw_hints if isinstance(q, str)]
                role = " ".join(str(x) for x in (p.get("role", ""), p.get("display_name", ""), p.get("title", "")) if x).replace("-", " ")
                # `suggested` holds ONLY what the world itself sent; `hints` may fall back to harness-written role text
                out.append({"id": str(pid), "name": str(p.get("name") or p.get("display_name") or ""), "role": role,
                            "hints": hints or _role_hints(role), "suggested": hints})
    return out


def _reply(d: dict) -> str:
    for k in ("reply", "answer", "response", "text", "message", "value"):
        if isinstance(d.get(k), str):
            return d[k]
    return json.dumps(d)


def world_factory(client: httpx.Client | None = None):
    """payload (as sent in submit_order) -> McpWorld using that order's world credentials."""
    def make(payload: dict) -> McpWorld:
        w = payload.get("world") or {}
        return McpWorld(w.get("mcp_url", ""), w.get("factory_token", ""), client=client, expires_at=w.get("expires_at"))
    return make
