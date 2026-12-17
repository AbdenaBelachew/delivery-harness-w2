"""Sim Hours world client: MCP (Streamable HTTP, JSON-RPC) with Authorization: Bearer <token>.

Tool names and argument names come from the official brief: view, ask_person(persona_id, question<=500 chars),
mark_build_complete(order_id, release), report_change_live(order_id, version, commit_sha, endpoints), practice_reset.
UNVERIFIED: the exact shape of `view` and of ask_person replies is not specified in the brief, so those are parsed
defensively (see _people / _reply) and must be checked against a real run.
"""
import json
import time
from typing import Protocol

import httpx


class World(Protocol):
    def brief(self, order_id: str) -> dict:
        v = self.view()
        b = v.get("brief") or (v.get("scenario") if isinstance(v.get("scenario"), str) else None)
        summary = b if isinstance(b, str) else json.dumps(b) if b else ""
        return {"client": str(v.get("client") or v.get("client_name") or ""), "summary": summary, "people": _people(v), "raw": v}

    def ask(self, order_id: str, person_id: str, question: str) -> str: ...

    def report_change_live(self, order_id: str, product_id: str, version: str, commit: str) -> None: ...


class WorldError(Exception):
    def __init__(self, msg: str, code: str = ""):
        super().__init__(msg)
        self.code = code


class McpWorld:
    def __init__(self, mcp_url: str, factory_token: str, *, timeout: float = 30.0, retries: int = 3,
                 client: httpx.Client | None = None, sleep=time.sleep):
        if not mcp_url or not factory_token:
            raise ValueError("mcp_url and factory_token required")
        self.url, self._token = mcp_url, factory_token  # token never logged or put in errors
        self.http = client or httpx.Client(timeout=timeout)
        self.retries, self.sleep = retries, sleep
        self._session: str | None = None
        self._ready = False
        self._id = 0

    # ---------- transport ----------
    def _headers(self) -> dict:
        h = {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json",
             "Accept": "application/json, text/event-stream"}
        if self._session:
            h["Mcp-Session-Id"] = self._session
        return h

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

    def _post(self, msg: dict) -> dict | None:
        last = ""
        for i in range(self.retries):
            try:
                r = self.http.post(self.url, json=msg, headers=self._headers())
            except httpx.HTTPError as e:
                last = type(e).__name__
            else:
                if r.status_code in (429, 502, 503, 504):
                    last = f"http {r.status_code}"
                elif r.status_code >= 400:
                    raise WorldError(f"world http {r.status_code}")
                else:
                    if "mcp-session-id" in r.headers:
                        self._session = r.headers["mcp-session-id"]
                    return self._parse(r, msg.get("id"))
            self.sleep(0.2 * 2 ** i)
        raise WorldError(f"world unavailable: {last}")

    def _rpc(self, method: str, params: dict | None = None) -> dict:
        if not self._ready and method != "initialize":
            self._ready = True  # set first: initialize path below does not recurse
            self._rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                     "clientInfo": {"name": "verified-delivery-harness", "version": "0.1.0"}})
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._id += 1
        m = self._post({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}})
        if not m:
            raise WorldError("empty response")
        if "error" in m:
            raise WorldError(f"rpc error {m['error'].get('code')}: {m['error'].get('message')}")
        return m.get("result") or {}

    def call_tool(self, name: str, args: dict | None = None) -> dict:
        """Call a world tool. The world wraps every result as {"ok","data","error":{"code","message"},"grade"}: return `data`,
        raise WorldError(code=...) on ok=false or isError."""
        res = self._rpc("tools/call", {"name": name, "arguments": args or {}})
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

    def report_change_live(self, order_id: str, product_id: str, version: str, commit: str) -> None:
        args = {"order_id": order_id, "version": version}
        if commit:
            args["commit_sha"] = commit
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
