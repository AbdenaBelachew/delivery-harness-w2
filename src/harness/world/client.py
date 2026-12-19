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
_HTTPS = "https://"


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
        v = self.view()
        b = v.get("brief") or (v.get("scenario") if isinstance(v.get("scenario"), str) else None)
        summary = b if isinstance(b, str) else json.dumps(b) if b else ""
        return {"client": str(v.get("client") or v.get("client_name") or ""), "summary": summary, "people": _people(v), "raw": v}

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
    def __init__(self, mcp_url: str, factory_token: str, *, timeout: float = 30.0, retries: int = 3,
                 client: httpx.Client | None = None, sleep=time.sleep, connect_timeout: float = 5.0,
                 read_timeout: float | None = None):
        if not mcp_url or not factory_token:
            raise ValueError("mcp_url and factory_token required")
        self.url, self._token = mcp_url, factory_token  # token never logged or put in errors
        self.read_timeout = float(read_timeout if read_timeout is not None else timeout)
        self.connect_timeout = float(connect_timeout)
        self.http = client or httpx.Client(
            timeout=httpx.Timeout(connect=self.connect_timeout, read=self.read_timeout, write=10.0, pool=5.0),
            follow_redirects=False, limits=httpx.Limits(max_connections=2, max_keepalive_connections=2))
        self._owns_client = client is None
        self.retries, self.sleep = retries, sleep
        self._session: str | None = None
        self._ready = False
        self._id = 0
        self._init_lock = threading.Lock()
        self._call_lock = threading.Lock()

    def close(self):
        self.reset_session()
        if self._owns_client:
            self.http.close()

    def reset_session(self):
        """Drop a session that failed or was rejected. The next call initializes again."""
        self._ready = False
        self._session = None

    # ---------- transport ----------
    def _headers(self) -> dict:
        h = {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json",
             "Accept": "application/json, text/event-stream"}
        if self._session:
            h["Mcp-Session-Id"] = self._session
        return h

    def _note(self, method, rid, dur_ms, status, category, retry, session_present):
        log.info("mcp method=%s id=%s status=%s dur_ms=%s session=%s retry=%s category=%s",
                 method, rid if rid is not None else "-", status if status is not None else "-",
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

    def _finish(self, r: httpx.Response, method, rid, notification, had_session, t0, attempt):
        status = r.status_code
        dur = int((time.monotonic() - t0) * 1000)
        if status in (401, 403):
            r.read()
            self.reset_session()
            self._note(method, rid, dur, status, "auth", attempt, had_session)
            raise WorldError(f"world http {status}", "auth")
        if status == 404 and had_session:
            r.read()
            self.reset_session()
            self._note(method, rid, dur, status, "session_expired", attempt, had_session)
            raise WorldError("world http 404", "session_expired")
        if status in _RETRY_STATUS:
            r.read()
            self._note(method, rid, dur, status, f"http_{status}", attempt, had_session)
            raise _Retry(f"http_{status}", status)
        if status >= 400:
            r.read()
            self._note(method, rid, dur, status, f"http_{status}", attempt, had_session)
            raise WorldError(f"world http {status}", f"http_{status}")
        if "mcp-session-id" in r.headers:
            self._session = r.headers["mcp-session-id"]
        ctype = r.headers.get("content-type", "")
        if "text/event-stream" in ctype:
            parsed = self._sse(r, rid)
        else:
            parsed = self._body(status, r.read(), rid)
        self._note(method, rid, dur, status, "ok", attempt, had_session)
        if parsed is None and not notification and status != 202:
            raise WorldError("empty response", "empty")
        return parsed

    @staticmethod
    def _sse(r: httpx.Response, rid) -> dict | None:
        """Stop at the matching JSON-RPC event. Do not wait for the server to close the stream."""
        if r.status_code == 202:
            return None
        for line in r.iter_lines():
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

    def _post(self, msg: dict, *, read_timeout: float | None = None, idempotent: bool = False) -> dict | None:
        """One HTTP POST. Retries only connect failures and explicit 429/502/503/504. A read timeout is not
        retried: the server may already have accepted the call. Auth and protocol errors are not retried."""
        method = str(msg.get("method") or "")
        rid = msg.get("id")
        notification = "id" not in msg
        last = "unknown"
        for attempt in range(self.retries):
            scheme = urlparse(self.url).scheme
            if scheme not in ("http", "https"):
                raise WorldError("world url is not http(s)", "protocol")
            had_session = self._session is not None
            t0 = time.monotonic()
            status = None
            try:
                with self.http.stream("POST", self.url, json=msg, headers=self._headers(), timeout=self._timeout(read_timeout)) as r:
                    return self._finish(r, method, rid, notification, had_session, t0, attempt)
            except httpx.UnsupportedProtocol:
                self._note(method, rid, 0, None, "protocol", attempt, had_session)
                raise WorldError("world url is not http(s)", "protocol") from None
            except httpx.ConnectTimeout:
                category = "ConnectTimeout"
            except httpx.ReadTimeout:
                self._note(method, rid, int((time.monotonic() - t0) * 1000), None, "ReadTimeout", attempt, had_session)
                raise WorldError("world unavailable: ReadTimeout", "ReadTimeout") from None
            except httpx.ConnectError:
                category = "ConnectError"
            except httpx.HTTPError as e:
                category = type(e).__name__
            except _Retry as retry:
                category = retry.category
                status = retry.status
                last = category
            if category in ("ConnectTimeout", "ConnectError") or str(category).startswith("http_"):
                last = category
                self._note(method, rid, int((time.monotonic() - t0) * 1000), status, category, attempt, had_session)
                retryable = idempotent or notification or method == "initialize" or category.startswith("http_")
                if category in ("ConnectTimeout", "ConnectError") and not retryable:
                    raise WorldError(f"world unavailable: {category}", category)
            else:
                self._note(method, rid, int((time.monotonic() - t0) * 1000), status, category, attempt, had_session)
                raise WorldError(f"world unavailable: {category}", category)
            if attempt + 1 >= self.retries:
                break
            self.sleep(min(2.0, 0.2 * 2 ** attempt) * (0.5 + random.random()))
        raise WorldError(f"world unavailable: {last}", last)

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
                    }, read_timeout=min(self.read_timeout, 15.0), idempotent=True)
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
        return self._rpc("tools/list").get("tools", [])

    def verify_tools(self) -> list[str]:
        """tools/list -> problems (empty when every tool the factory flow needs exists)."""
        from harness.world.contract import check_tools
        return check_tools(self.list_tools())

    # ---------- world tools ----------
    def view(self) -> dict:
        return self.call_tool("view")

    def brief(self, order_id: str) -> dict:
        v = self.view()
        b = v.get("brief")
        summary = b if isinstance(b, str) else json.dumps(b) if b else ""
        return {"client": str(v.get("client") or v.get("client_name") or ""), "summary": summary, "people": _people(v), "raw": v}

    def ask(self, order_id: str, person_id: str, question: str) -> str:
        return _reply(self.call_tool("ask_person", {"persona_id": person_id, "question": question[:500]}))

    def mark_build_complete(self, order_id: str, release: dict) -> dict:
        return self.call_tool("mark_build_complete", {"order_id": order_id, "release": release})  # repeat returns first result

    def report_change_live(self, order_id: str, product_id: str, version: str, commit: str, endpoints: dict | None = None) -> None:
        args = {"order_id": order_id, "version": version}
        if commit:
            args["commit_sha"] = commit
        clean = https_endpoints(endpoints)
        if clean:
            args["endpoints"] = clean
        self.call_tool("report_change_live", args)

    def practice_reset(self) -> dict:
        return self.call_tool("practice_reset")


def _people(v: dict) -> list[dict]:
    raw = v.get("people") or v.get("personas") or []
    raw = list(raw.values()) if isinstance(raw, dict) else raw
    out = []
    for p in raw if isinstance(raw, list) else []:
        if isinstance(p, dict):
            pid = p.get("id") or p.get("persona_id")
            if pid:
                hints = [str(q) for q in (p.get("suggested_questions") or []) if isinstance(q, str)]
                out.append({"id": str(pid), "name": str(p.get("name") or p.get("display_name") or ""), "role": " ".join(str(x) for x in (p.get("role", ""), p.get("display_name", "")) if x).replace("-", " "),
                            "hints": hints})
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
        return McpWorld(w.get("mcp_url", ""), w.get("factory_token", ""), client=client)
    return make
