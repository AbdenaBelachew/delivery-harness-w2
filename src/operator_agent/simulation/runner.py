"""Day-stepped, deterministic simulation driver. One `step()` = one simulated day: owner script -> customer replies -> heartbeat -> scheduler ticks -> delivery tracking.
No wall-clock time, no randomness here (the market is seeded). Everything it does goes through the same System objects the live operator uses."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from operator_agent.assemble import System
from operator_agent.db import utcnow
from operator_agent.market.sim import MarketSim
from operator_agent.services.owner import OwnerConsole


def reload_registries(s: System):
    """Re-read validated registry entries into the live (shared) objects after an owner change."""
    oid = s.reg.list_ids("owner")[0]
    s.owner = s.reg.get("owner", oid)
    for obj in (s.policy, s.builder, s.executor):
        obj.owner = s.owner
    for i in s.reg.list_ids("product"):
        s.products[i] = s.reg.get("product", i)
    for i in s.reg.list_ids("agent"):
        s.agents[i] = s.reg.get("agent", i)


class SimRunner:
    def __init__(self, s: System, market: MarketSim, clock, owner_script: list[dict] | None = None, discovery: dict[int, list[str]] | None = None,
                 product_for=lambda cid: "prod-delivery-harness", factory_progress=None, auto_approve: set[str] | None = None):
        self.s, self.m, self.clock = s, market, clock
        self.start = clock.t
        self.day = 0
        self.owner = OwnerConsole(s.policy, s.bus)
        self.script = owner_script or []
        self.discovery = discovery or {}
        self.product_for, self.factory_progress = product_for, factory_progress
        self.auto_approve = auto_approve if auto_approve is not None else set()
        self.log: list[dict] = []
        self.dup_ignored = 0                     # duplicate customer deliveries the mail sandbox ignored

    # ---------- owner ----------
    def _owner_actions(self):
        for it in [x for x in self.script if x["day"] == self.day]:
            do = it["do"]
            if do in ("approve", "reject"):
                for p in self.owner.pending():
                    if all(p.get(k) == v for k, v in it.get("match", {}).items() if k in ("action", "requested_by")):
                        self.owner.decide(p["approval_id"], do == "approve", it.get("reason", "owner script"))
            elif do == "price_change":
                prod = self.s.reg.get("product", it["product_id"]).model_dump()
                for pr in prod["approved_prices"]:
                    if pr["price_id"] == it["price_id"]:
                        pr["amount_cents"] = it["amount_cents"]
                self.s.reg.publish("product", prod, "owner-script"); reload_registries(self.s)
                self.s.bus.publish("price_change", it, f"price_change:{self.day}:{it['price_id']}")
            elif do == "policy_change":
                o = self.s.reg.get("owner", self.s.owner.owner_id).model_dump(); o["contact_limits"].update(it["contact_limits"])
                self.s.reg.publish("owner", o, "owner-script"); reload_registries(self.s)
                self.s.bus.publish("policy_change", it, f"policy_change:{self.day}")
            elif do == "budget_change":
                o = self.s.reg.get("owner", self.s.owner.owner_id).model_dump(); o["budget"].update(it["budget"])
                self.s.reg.publish("owner", o, "owner-script"); reload_registries(self.s)
            elif do == "kill_switch":
                self.s.policy.set_kill(it["engaged"], it.get("reason", "owner script"))
            self.log.append({"day": self.day, "owner": it})
        for p in self.owner.pending():                                   # standing decisions
            if p["action"] in self.auto_approve:
                self.owner.decide(p["approval_id"], True, "standing owner decision")

    # ---------- customers ----------
    def _customers(self):
        now = self.clock.t
        for cid, in self.s.db.all("SELECT DISTINCT prospect_id FROM op_messages WHERE template_id IN ('tpl-intro-v1')"):
            first = self.s.db.one("SELECT MIN(sent_at) FROM op_messages WHERE prospect_id=? AND template_id='tpl-intro-v1'", (cid,))[0]
            texts = [r[0] for r in self.s.db.all("SELECT body FROM op_messages WHERE prospect_id=? ORDER BY rowid", (cid,))]
            for m in self.m.poll(cid, now, datetime.fromisoformat(first), texts):
                for _ in range(m["duplicates"]):
                    if not self.s.mail.receive(cid, m["text"], m["external_id"]):      # duplicate deliveries are ignored by the sandbox
                        self.dup_ignored += 1

    def step(self, days: int = 1):
        for _ in range(days):
            self.day += 1
            self.clock.t = self.start + timedelta(days=self.day)
            self._owner_actions()
            for cid in self.discovery.get(self.day, []):
                self.s.bus.publish("new_prospect", {"prospect_id": cid, "product_id": self.product_for(cid)}, f"discover:{cid}")
            self._customers()
            self.s.sched.ingest_mail(self.s.mail)
            self.s.sched.heartbeat(f"hb-{self.day}")
            for _ in range(6):                                            # settle: events can create further events
                r = self.s.sched.tick()
                if r["events"] == 0:
                    break
                self.s.sched.ingest_mail(self.s.mail)
            self.s.mail.deliver_pending()
            if self.s.pilots:
                if self.factory_progress:
                    self.factory_progress(self.day)
                self.s.pilots.track()
                for _ in range(2):
                    self.s.sched.tick()
        return self

    def run(self, days: int):
        return self.step(days)
