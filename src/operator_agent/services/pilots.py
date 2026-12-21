"""Pilot orders. Flow: validate -> persist pilot row (intent) -> ExactlyOnce(Factory submit_order, lookup=order_status) -> persist order id/state -> track -> notify.
ONE order_id and ONE run_id per pilot for its whole life (the front door RESETS an order if the same order_id arrives with a new run_id)."""
import json
from operator_agent.db import OpDb, utcnow
from operator_agent.integrations.factory import FactoryClient, FactoryRejected
from operator_agent.memory.manager import MemoryManager
from operator_agent.models.registries import ProductEntry
from operator_agent.scheduler.events import EventBus
from operator_agent.services.exactly_once import ExactlyOnce
from operator_agent.services.messenger import Messenger

TERMINAL = ("live", "failed")


class PilotRefused(Exception):
    pass


class PilotService:
    def __init__(self, db: OpDb, mem: MemoryManager, factory: FactoryClient, eo: ExactlyOnce, bus: EventBus, messenger: Messenger, world_creds, products: dict[str, ProductEntry]):
        self.db, self.mem, self.factory, self.eo, self.bus, self.msg, self.creds, self.products = db, mem, factory, eo, bus, messenger, world_creds, products

    @staticmethod
    def _run_id(pilot_ref: str) -> str:
        """Stable per pilot: the Week 2 front door RESETS an order that is re-submitted with a new run_id."""
        return "run-" + pilot_ref

    def validate(self, p: dict) -> dict:
        pid, prod = p["prospect_id"], self.products.get(p["product_id"])
        if prod is None or prod.status != "active":
            raise PilotRefused("unknown or inactive product")
        if prod.delivery_channel != "factory_contract_v1":
            raise PilotRefused(f"product delivery channel is {prod.delivery_channel}; no Factory order applies")
        ag = {r["slot"]: r["content"] for r in self.mem.read("prospect", pid, ["agreement"])}.get("agreement")
        if not ag or not ag.get("acceptance_ref") or not ag.get("request_text", "").strip():
            raise PilotRefused("no recorded customer acceptance with a written request")
        auth = [r["content"] for r in self.mem.read("prospect", pid, ["authority"])]
        if not auth or auth[0].get("status") != "confirmed":
            raise PilotRefused("buying authority not confirmed")
        if p["customer_acceptance_ref"] != ag["acceptance_ref"]:
            raise PilotRefused("acceptance reference does not match the recorded agreement")
        active = self.db.one("SELECT COUNT(*) FROM op_pilots WHERE product_id=? AND status NOT IN ('failed','refused') AND pilot_id!=?", (prod.product_id, "pilot-" + p["pilot_ref"]))[0]
        if active >= prod.capacity:
            raise PilotRefused("product capacity reached")
        return ag

    def submit(self, p: dict) -> dict:
        ag = self.validate(p)
        pilot_id = "pilot-" + p["pilot_ref"]
        order_id, run_id = pilot_id, self._run_id(p["pilot_ref"])
        company = next((r["content"].get("name") for r in self.mem.read("prospect", p["prospect_id"], ["company"])), p["prospect_id"])
        self.db.execute("INSERT OR IGNORE INTO op_pilots VALUES (?,?,?,?,?,'intent',NULL,?,?,?,NULL)", (pilot_id, p["prospect_id"], p["product_id"], order_id, run_id, ag["request_text"], utcnow(), utcnow()))
        world = self.creds.issue()
        res = self.eo.run("factory_submit", f"factory:{order_id}", {"order_id": order_id, "run_id": run_id},
                          lambda k: self.factory.submit_order(order_id, run_id, company, ag["request_text"], world), lambda k: self.factory.order_status(order_id))
        self.db.execute("UPDATE op_pilots SET status='submitted', order_state=?, updated_at=? WHERE pilot_id=?", (res["state"], utcnow(), pilot_id))
        return {"pilot_id": pilot_id, "order_id": order_id, "state": res["state"], "replayed": res.get("replayed", False), "reconciled": res.get("reconciled", False)}

    def recover(self) -> list[dict]:
        """After a restart: any pilot still at 'intent' had an unknown outcome. Resolve through lookup-then-execute (ExactlyOnce), never a blind retry."""
        out = []
        for (pid, prospect, product, ref_text) in self.db.all("SELECT pilot_id, prospect_id, product_id, request_text FROM op_pilots WHERE status='intent'"):
            ref = pid[len("pilot-"):]
            ag = {r["slot"]: r["content"] for r in self.mem.read("prospect", prospect, ["agreement"])}.get("agreement", {})
            out.append(self.submit({"prospect_id": prospect, "product_id": product, "pilot_ref": ref, "customer_acceptance_ref": ag.get("acceptance_ref")}))
        return out

    def track(self, policy=None) -> list[dict]:
        changes = []
        for pilot_id, prospect, product, state, notified in self.db.all("SELECT pilot_id, prospect_id, product_id, order_state, last_notified_state FROM op_pilots WHERE status='submitted'"):
            st = self.factory.order_status(self.db.one("SELECT order_id FROM op_pilots WHERE pilot_id=?", (pilot_id,))[0])
            if st is None:
                continue
            if st["state"] != state:
                self.db.execute("UPDATE op_pilots SET order_state=?, updated_at=? WHERE pilot_id=?", (st["state"], utcnow(), pilot_id))
                self.bus.publish("pilot_status_changed", {"prospect_id": prospect, "product_id": product, "pilot_id": pilot_id, "state": st["state"]}, f"pilot-status:{pilot_id}:{st['state']}")
                changes.append({"pilot_id": pilot_id, "from": state, "to": st["state"]})
            if st["state"] != notified:
                body = f"Update on your pilot: the order is now {st['state']}."
                try:
                    r = self.msg.send_checked("agent-pilot", prospect, "tpl-pilot-status-v1", body, product, "notify_customer")
                except Exception as e:      # a notification failure must not stop tracking; last_notified_state stays old so the next pass retries
                    self.db.audit("pilot_notify_failed", pilot_id, f"{type(e).__name__}: {e}")
                    r = {"sent": False}
                if r["sent"]:
                    self.db.execute("UPDATE op_pilots SET last_notified_state=? WHERE pilot_id=?", (st["state"], pilot_id))
            if st["state"] in TERMINAL:
                self.db.execute("UPDATE op_pilots SET status=? WHERE pilot_id=?", (st["state"] if st["state"] == "failed" else "live", pilot_id))
                self.db.execute("INSERT INTO op_pipeline VALUES (?,?,NULL,?,'agent-pilot') ON CONFLICT(prospect_id) DO UPDATE SET stage=excluded.stage, updated_at=excluded.updated_at",
                                (prospect, "pilot_live" if st["state"] == "live" else "pilot_failed", utcnow()))
        return changes
