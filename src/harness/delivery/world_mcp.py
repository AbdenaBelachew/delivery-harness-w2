"""Stdlib MCP helper copied into each generated product as world_mcp.py.

The live process may call the scenario with WORLD_MCP_URL and WORLD_APP_TOKEN only.
When those variables are absent the helper refuses to open a socket, so tests and the
examiner stay offline. The factory token is never read here.
"""
HELPER = r'''"""Scenario MCP client for the live product. Uses WORLD_MCP_URL and WORLD_APP_TOKEN only."""
import json
import os
import urllib.error
import urllib.request

_session = None
_ready = False
_id = 0


class WorldUnavailable(Exception):
    pass


def available() -> bool:
    return bool(os.environ.get("WORLD_MCP_URL") and os.environ.get("WORLD_APP_TOKEN"))


def _headers():
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
         "Authorization": "Bearer " + os.environ["WORLD_APP_TOKEN"]}
    if _session:
        h["Mcp-Session-Id"] = _session
    return h


def _post(msg):
    global _session
    req = urllib.request.Request(os.environ["WORLD_MCP_URL"], data=json.dumps(msg).encode(), headers=_headers(), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            sid = resp.headers.get("Mcp-Session-Id")
            if sid:
                _session = sid
            raw = resp.read().decode()
    except urllib.error.HTTPError as e:
        raise WorldUnavailable(f"http {e.code}") from None
    except OSError as e:
        raise WorldUnavailable(type(e).__name__) from None
    if not raw.strip():
        return {}
    if raw.lstrip().startswith("event:") or "\ndata:" in raw:
        chunks = [line[5:].strip() for line in raw.splitlines() if line.startswith("data:")]
        raw = chunks[-1] if chunks else "{}"
    try:
        return json.loads(raw)
    except ValueError:
        raise WorldUnavailable("bad json") from None


def _ensure():
    global _ready, _id
    if _ready:
        return
    if not available():
        raise WorldUnavailable("WORLD_MCP_URL and WORLD_APP_TOKEN are not set")
    _id += 1
    init = _post({"jsonrpc": "2.0", "id": _id, "method": "initialize",
                  "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                             "clientInfo": {"name": "generated-product", "version": "1"}}})
    if not init or init.get("error"):
        raise WorldUnavailable("initialize rejected")
    _post({"jsonrpc": "2.0", "method": "notifications/initialized"})
    _ready = True


def _rpc(method, params=None):
    global _id
    _ensure()
    _id += 1
    msg = _post({"jsonrpc": "2.0", "id": _id, "method": method, "params": params or {}})
    if not msg:
        raise WorldUnavailable("empty response")
    if msg.get("error"):
        raise WorldUnavailable(str(msg["error"].get("message") or "rpc error")[:200])
    return msg.get("result") or {}


def list_tools():
    return _rpc("tools/list").get("tools") or []


def call_tool(name, arguments=None):
    res = _rpc("tools/call", {"name": name, "arguments": arguments or {}})
    data = res.get("structuredContent")
    if data is None:
        text = "".join(c.get("text", "") for c in res.get("content") or [] if c.get("type") == "text")
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            data = {"text": text}
    for _ in range(3):
        if isinstance(data, dict) and "ok" in data and ("data" in data or "error" in data):
            if data.get("ok") is False or res.get("isError"):
                err = data.get("error") or {}
                raise WorldUnavailable(f"{name} failed: {err.get('code')}: {str(err.get('message'))[:200]}")
            data = data.get("data")
        elif isinstance(data, dict) and "response" in data and "tool" in data:
            body = data["response"]
            if str(data.get("status", "ok")) != "ok" or res.get("isError"):
                raise WorldUnavailable(f"{name} failed: {data.get('status')}")
            data = body
        else:
            break
    return data if isinstance(data, dict) else {"value": data}
'''
