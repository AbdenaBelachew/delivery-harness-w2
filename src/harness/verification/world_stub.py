"""In-memory scenario world for the independent examiner.

The live desk reads tickets, orders and subscriptions from the scenario world and writes through its tools, so a check that only sends
a payload cannot exercise a rule such as "office customers need approval" or "never swap into an allergen". A check may therefore carry
a `world` fixture (tickets, orders, subscriptions, cutoffs). This stub serves that fixture over the same JSON-RPC shape the scenario
uses, validates every call against the real tools/list schemas discovered from the scenario, applies a keyed write once, and records the
writes so a check can assert what the product DID, not only what it replied.

It opens no socket: the runner replaces world_mcp._post with StubWorld.post. This file is embedded verbatim in the examiner's runner,
so it must use nothing but the standard library and define no top-level name that the runner uses.
"""
import json


class StubWorld:
    READS = {"helpdesk_get_ticket": ("tickets", "ticket_id", "ticket"), "orders_get": ("orders", "order_id", "order"),
             "payments_get_order": ("orders", "order_id", "order"), "payments_get": ("orders", "order_id", "order"),
             "orders_get_subscription": ("subscriptions", "subscription_id", "subscription")}

    def __init__(self, fixture, tools):
        self.fx = fixture if isinstance(fixture, dict) else {}
        self.schemas = {t["name"]: (t.get("inputSchema") or {}) for t in tools if isinstance(t, dict) and t.get("name")}
        self.tools = [t for t in tools if isinstance(t, dict) and t.get("name")]
        self.writes, self.seen, self.approvals = [], {}, 0

    # ---- JSON-RPC (the world_mcp helper's transport)
    def post(self, msg):
        method = msg.get("method")
        if method == "notifications/initialized":
            return {}
        if method == "initialize":
            return {"jsonrpc": "2.0", "id": msg.get("id"), "result": {"protocolVersion": "2025-03-26"}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg.get("id"), "result": {"tools": self.tools}}
        params = msg.get("params") or {}
        return {"jsonrpc": "2.0", "id": msg.get("id"), "result": self.call(str(params.get("name")), params.get("arguments") or {})}

    def _env(self, data=None, code="", message=""):
        if code:
            return {"structuredContent": {"ok": False, "error": {"code": code, "message": message}}, "content": [], "isError": True}
        return {"structuredContent": {"ok": True, "data": data if data is not None else {}}, "content": [], "isError": False}

    def call(self, name, args):
        schema = self.schemas.get(name)
        if schema is None:
            return self._env(code="unknown_tool", message=name)
        if not isinstance(args, dict):
            return self._env(code="invalid_arguments", message="arguments must be an object")
        missing = [k for k in schema.get("required", []) if args.get(k) in (None, "")]
        if missing:
            return self._env(code="invalid_arguments", message="missing " + ",".join(missing))
        for key, spec in (schema.get("properties") or {}).items():
            kind = spec.get("type") if isinstance(spec, dict) else None
            if key in args and kind == "integer" and (isinstance(args[key], bool) or not isinstance(args[key], int)):
                return self._env(code="invalid_arguments", message=key + " must be an integer")
            if key in args and kind == "string" and not isinstance(args[key], str):
                return self._env(code="invalid_arguments", message=key + " must be a string")
        if name in self.READS:
            bucket, field, wrap = self.READS[name]
            entity = (self.fx.get(bucket) or {}).get(str(args.get(field)))
            if entity is None:
                return self._env(code="not_found", message=f"{bucket[:-1]} {args.get(field)}")
            return self._env({wrap: entity})
        if name == "kitchen_get_cutoffs":
            return self._env(self.fx.get("cutoffs") or {})
        props = schema.get("properties") or {}
        if "idempotency_key" in props:
            key = (name, str(args["idempotency_key"]))
            if key not in self.seen:
                result = {"done": True}
                if name == "teamchat_request_approval":
                    self.approvals += 1
                    result = {"approval_id": "A-%d" % self.approvals}
                self.seen[key] = result
                self.writes.append({"tool": name, "args": json.loads(json.dumps(args))})
            return self._env(self.seen[key])
        return self._env({})

    def take_writes(self):
        out, self.writes = self.writes, []
        return out
