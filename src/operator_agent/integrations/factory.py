"""Adapter around the REAL Week 2 Factory Contract v1 front door (src/harness/api/main.py): REST /submit_order and /order_status, Standard Webhooks signed.
Field names are exactly the ones the front door validates (see docs/week3/WEEK3_REPOSITORY_AUDIT.md section 2). The operator never touches Week 2 tables.
`client` is anything with .post(path, content=bytes, headers=dict) -> response with .status_code/.json(): a fastapi TestClient (in-process, used by tests and
the simulation) or an httpx.Client(base_url=...) for a deployed harness. Against a DEPLOYED harness this is UNVERIFIED: it was only exercised in-process."""
import itertools
import json
import time

from harness.core.auth import sign
from operator_agent.services.exactly_once import AmbiguousOutcome

_n = itertools.count(1)


class FactoryUnavailable(AmbiguousOutcome):
    """Transport/5xx failure: the outcome of the call is UNKNOWN and must be reconciled, never blindly retried."""


class FactoryRejected(Exception):
    """4xx: the front door definitively refused the request (nothing was created)."""


class SimulatedWorldCredentials:
    """TEST DOUBLE for the `world` block that Sim Hours would issue (mcp_url, factory_token, app_token, expires_at). Values are fake and labelled so."""
    label = "SIMULATED_NOT_LIVE"

    def issue(self) -> dict:
        return {"mcp_url": "https://simulated-world.invalid/mcp", "factory_token": "sim-factory-token", "app_token": "sim-app-token", "expires_at": "2099-01-01T00:00:00Z"}


class FactoryClient:
    def __init__(self, client, secret: str, now_iso=lambda: "2026-01-05T09:00:00Z"):
        self.client, self.secret, self.now_iso = client, secret, now_iso

    def _post(self, path: str, body: dict):
        raw = json.dumps(body).encode()
        ts = int(time.time()); wid = f"op-{ts}-{next(_n)}"
        try:
            r = self.client.post(path, content=raw, headers={"webhook-id": wid, "webhook-timestamp": str(ts), "webhook-signature": sign(self.secret, wid, ts, raw)})
        except Exception as e:
            raise FactoryUnavailable(f"{type(e).__name__}: {e}") from e
        if r.status_code >= 500:
            raise FactoryUnavailable(f"HTTP {r.status_code}")
        return r

    def submit_order(self, order_id: str, run_id: str, client_name: str, request_text: str, world: dict) -> dict:
        r = self._post("/submit_order", {"order_id": order_id, "run_id": run_id, "kind": "new_product", "client_name": client_name,
                                         "request_text": request_text, "virtual_now": self.now_iso(), "world": world})
        if r.status_code != 200:
            raise FactoryRejected(f"HTTP {r.status_code}: {r.text[:200]}")
        j = r.json()
        return {"accepted": j["accepted"], "order_id": j["order_id"], "state": j["state"], "duplicate": j["duplicate"], "external_ref": j["order_id"]}

    def order_status(self, order_id: str) -> dict | None:
        r = self._post("/order_status", {"order_id": order_id})
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise FactoryRejected(f"HTTP {r.status_code}")
        j = r.json()
        return {"order_id": j["order_id"], "state": j["state"], "external_ref": j["order_id"], **({"release": j["release"]} if "release" in j else {})}
