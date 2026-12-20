"""A stateful JSON-RPC world with the REAL Larkspur tool names and argument schemas (tests/fixtures/larkspur_tools.json).

Faithful: tool names, required arguments and types. Writes are applied once per (tool, idempotency_key), as the contract says.
Invented (the real shapes of read results are unverified): the order, subscription and ticket field names. Faults: a payments
brownout (the first N payments writes answer HTTP 503) and duplicate approval decisions are driven by the tests."""
import json
from pathlib import Path

TOOLS = json.loads((Path(__file__).parent / "fixtures" / "larkspur_tools.json").read_text(encoding="utf-8"))
SCHEMAS = {t["name"]: t["inputSchema"] for t in TOOLS}
CUTOFFS = {"cutoffs": {"tue": "sun 18:00", "thu": "tue 18:00", "sat": "thu 18:00"}, "tz": "Europe/Dublin"}
WRITES = {"payments_refund", "payments_issue_credit", "subscription_skip", "subscription_pause", "subscription_swap", "subscription_cancel",
          "orders_update_address", "kitchen_file_packing_report", "helpdesk_reply", "helpdesk_set_status", "teamchat_request_approval"}


class LarkspurWorld:
    def __init__(self, tickets=None, orders=None, subs=None, brownout=0, drop=(), payments=None, cutoffs=None):
        self.tickets = tickets or {}
        self.payments, self.cutoffs, self.list_calls = payments or {}, cutoffs or CUTOFFS, 0
        self.orders = orders or {"O-1": {"order_id": "O-1", "customer_id": "c-1", "subscription_id": "S-1", "delivery_date": "2026-03-17",
                                         "delivered_on": "2026-03-09", "lines": [{"line_id": "L1", "name": "Lentil dal", "paid": 1200}]}}
        self.subs = subs or {"S-1": {"subscription_id": "S-1", "allergens": ["peanut"], "next_delivery": "2026-03-17"}}
        self.brownout, self.drop = brownout, set(drop)
        self.writes, self.seen, self.rpc_calls, self.approvals = [], {}, [], {}
        self.exc = None

    def install(self, ns):
        """Route the helper's HTTP layer to this world and make backoff instantaneous."""
        self.exc = ns["WorldUnavailable"]
        ns["_post"] = self.post
        ns["_backoff"] = lambda attempt: None
        ns["_ready"] = False
        return self

    # ---- JSON-RPC
    def post(self, msg):
        method = msg.get("method")
        if method == "notifications/initialized":
            return {}
        if method == "initialize":
            return {"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2025-03-26"}}
        if method == "tools/list":
            self.list_calls += 1
            return {"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [t for t in TOOLS if t["name"] not in self.drop]}}
        name, args = msg["params"]["name"], msg["params"].get("arguments") or {}
        self.rpc_calls.append((name, dict(args)))
        if name.startswith("payments_") and name in WRITES and self.brownout > 0:
            self.brownout -= 1
            raise self.exc("http 503")
        return {"jsonrpc": "2.0", "id": msg["id"], "result": self._call(name, args)}

    def _env(self, data, ok=True, code="", message=""):
        body = {"ok": True, "data": data} if ok else {"ok": False, "error": {"code": code, "message": message}}
        return {"structuredContent": body, "content": [], "isError": not ok}

    def _call(self, name, args):
        schema = SCHEMAS.get(name)
        if schema is None:
            return self._env(None, False, "unknown_tool", name)
        missing = [k for k in schema.get("required", []) if args.get(k) in (None, "")]
        if missing:
            return self._env(None, False, "invalid_arguments", "missing " + ",".join(missing))
        for key, spec in schema["properties"].items():
            if key in args and spec.get("type") == "integer" and (isinstance(args[key], bool) or not isinstance(args[key], int)):
                return self._env(None, False, "invalid_arguments", key + " must be an integer")
        if name == "helpdesk_get_ticket":
            return self._env({"ticket": self.tickets[args["ticket_id"]]})
        if name == "orders_get":
            return self._env({"order": self.orders[args["order_id"]]})
        if name == "orders_get_subscription":
            return self._env({"subscription": self.subs[args["subscription_id"]]})
        if name == "kitchen_get_cutoffs":
            return self._env(self.cutoffs)
        if name == "payments_get":
            return self._env({"payment": self.payments[args["order_id"]]} if args["order_id"] in self.payments else {})
        if name in WRITES:
            key = (name, args["idempotency_key"])
            if key not in self.seen:
                result = {"approval_id": "A-%d" % (len(self.approvals) + 1)} if name == "teamchat_request_approval" else {"done": True}
                if name == "teamchat_request_approval":
                    self.approvals[result["approval_id"]] = dict(args)
                self.seen[key] = result
                self.writes.append((name, dict(args)))
            return self._env(self.seen[key])
        return self._env({})

    # ---- assertions
    def wrote(self, tool):
        return [a for n, a in self.writes if n == tool]
