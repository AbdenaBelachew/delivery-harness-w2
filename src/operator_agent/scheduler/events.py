"""Durable event bus + heartbeat. Events are deduplicated by event_id (INSERT OR IGNORE on the primary key). A tick claims due events atomically, hands
them to the Lead as one batch, then drains the task queue. Heartbeat derives follow-ups and risks from state; it never sends anything itself."""
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Callable

from operator_agent.db import OpDb, utcnow

log = logging.getLogger("operator_agent.scheduler")

KINDS = ("new_prospect", "outreach_due", "customer_reply", "follow_up_due", "owner_approval", "owner_rejection", "price_change", "policy_change",
         "pilot_accepted", "pilot_status_changed", "system_recovery", "heartbeat", "sales_review")
DIRECT = {"owner_approval", "owner_rejection"}
ROUTED = {"new_prospect", "outreach_due", "customer_reply", "sales_review", "follow_up_due", "pilot_accepted", "pilot_status_changed", "system_recovery"}
MAX_FOLLOWUPS = 2
PLAN_BATCH = 8
MAX_OUTREACH_ATTEMPTS = 3
MAX_FOLLOWUP_ATTEMPTS = 3          # attempts per follow-up slot, counting the first
MAX_REPLY_RETRIES = 2
MAX_PILOT_RETRIES = 3
STALL_DAYS = 10


class EventBus:
    def __init__(self, db: OpDb, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.db, self.now = db, now

    def publish(self, kind: str, payload: dict, event_id: str, due_at: datetime | None = None) -> bool:
        if kind not in KINDS:
            raise ValueError(f"unknown event kind {kind}")
        n = self.db.execute("INSERT OR IGNORE INTO op_events VALUES (?,?,?,?,'queued',?,NULL)",
                            (event_id, kind, json.dumps(payload, sort_keys=True), (due_at or self.now()).isoformat(), utcnow())).rowcount
        return n == 1            # False = duplicate event, ignored

    def claim_due(self, limit: int = 100) -> list[dict]:
        rows = self.db.all("SELECT event_id, kind, payload FROM op_events WHERE status='queued' AND due_at<=? ORDER BY due_at, rowid LIMIT ?", (self.now().isoformat(), limit))
        out = []
        for eid, kind, pl in rows:
            if self.db.execute("UPDATE op_events SET status='processing' WHERE event_id=? AND status='queued'", (eid,)).rowcount == 1:
                out.append({"event_id": eid, "kind": kind, **json.loads(pl)})
        return out

    def defer(self, event_id: str, hours: float = 1.0):
        """Put a claimed event back, due later (transient block such as the kill switch or a budget limit): never lost, not retried in a tight loop."""
        self.db.execute("UPDATE op_events SET status='queued', due_at=? WHERE event_id=?", ((self.now() + timedelta(hours=hours)).isoformat(), event_id))

    def finish(self, event_id: str, ok: bool = True):
        self.db.execute("UPDATE op_events SET status=?, processed_at=? WHERE event_id=?", ("done" if ok else "failed", utcnow(), event_id))

    def recover_stuck(self) -> int:
        """After a crash, events left 'processing' go back to the queue (specialist tasks are deduplicated by dedupe_key, so this cannot double-delegate)."""
        return self.db.execute("UPDATE op_events SET status='queued' WHERE status='processing'").rowcount


class Scheduler:
    def __init__(self, db: OpDb, bus: EventBus, orchestrator, policy, now: Callable[[], datetime], memsync=None, optout=None):
        self.db, self.bus, self.orch, self.policy, self.now = db, bus, orchestrator, policy, now
        self.optout = optout            # deterministic opt-out detector: screens inbound messages before any agent or model sees them
        self.memsync = memsync          # refreshes business and operational memory records on every heartbeat

    def tick(self) -> dict:
        evs = self.bus.claim_due()
        if self.optout:                                       # customer_reply events published without going through the mailbox are screened too
            for e in evs:
                if e["kind"] == "customer_reply" and e.get("text") is not None and self.optout.screen(e["prospect_id"], e.get("external_id"), e["text"]).kind == "confirmed":
                    self.bus.finish(e["event_id"])
            evs = [e for e in evs if not (e["kind"] == "customer_reply" and self.db.one("SELECT status FROM op_events WHERE event_id=?", (e["event_id"],))[0] == "done")]
        routed = [e for e in evs if e["kind"] in ROUTED]
        res = {"events": len(evs), "plan": None, "tasks": [], "approved_actions": []}
        for e in evs:
            if e["kind"] == "owner_approval":
                out = self.orch.ex.execute_approved(e["approval_id"])
                res["approved_actions"].append(out)
                if out["status"] == "denied" and any("kill switch" in r for r in out.get("reasons", [])):
                    self.bus.defer(e["event_id"]); continue            # the approval stays valid until it expires; try again after the switch is released
            elif e["kind"] == "owner_rejection":
                self.orch.ex.traces.record("owner-decisions", trigger_name="owner_rejection", event="owner_rejection", reason=e.get("reason", ""), approval_ref=e.get("approval_id"))
            if e["kind"] not in ROUTED:                     # direct kinds (owner decisions, heartbeat, price/policy changes) are complete once handled above
                self.bus.finish(e["event_id"])
        if routed:
            plans = [self.orch.plan(routed[i:i + PLAN_BATCH]) for i in range(0, len(routed), PLAN_BATCH)]     # batches stay under the executor's action cap
            res["plan"] = next((p for p in plans if p["status"] != "ok"), plans[0])
            if all(p["status"] == "ok" for p in plans):
                res["tasks"] = self.orch.drain()
            claimed = {t for a in self.orch.ex.agents.values() if a.enabled and a.role == "specialist" for t in a.triggers}
            res["undelegated"] = 0
            for e in routed:        # an event is finished only if its delegated task exists; otherwise it stays queued (nothing is silently dropped)
                key = f"{e['kind']}:{e.get('prospect_id')}:{e['event_id']}"
                if e["kind"] not in claimed:
                    self.bus.finish(e["event_id"], ok=False)
                elif self.db.one("SELECT 1 FROM op_tasks WHERE dedupe_key=?", (key,)):
                    self.bus.finish(e["event_id"])
                else:
                    self.bus.defer(e["event_id"]); res["undelegated"] += 1
        return res

    def heartbeat(self, hb_id: str) -> dict:
        """Check followups, approvals, stalled prospects, pilots, spend and failures; emit follow_up_due events and a risk list."""
        now = self.now()
        risks = []
        expired = self.policy.expire_stale()
        if expired:
            risks.append(f"{expired} approval(s) expired unanswered")
        emitted = 0
        for (pid,) in self.db.all("SELECT prospect_id FROM op_pipeline WHERE stage='qualified'"):
            if not self.db.one("SELECT 1 FROM op_optouts WHERE prospect_id=?", (pid,)) and not self.db.one("SELECT 1 FROM op_messages WHERE prospect_id=?", (pid,)):
                tried = self.db.one("SELECT COUNT(*) FROM op_events WHERE kind='outreach_due' AND payload LIKE ?", (f'%"prospect_id": "{pid}"%',))[0]
                waiting = self.db.one("SELECT 1 FROM op_events WHERE kind='outreach_due' AND status IN ('queued','processing') AND payload LIKE ?", (f'%"prospect_id": "{pid}"%',))
                if not waiting and tried < MAX_OUTREACH_ATTEMPTS:     # first attempt, or a retry after a failed send (outage); bounded
                    if self.bus.publish("outreach_due", {"prospect_id": pid, "product_id": self._product(pid)}, f"outreach:{pid}" if tried == 0 else f"outreach:{pid}:retry{tried}"):
                        emitted += 1
        emitted += self._retry_failed_replies()
        emitted += self._retry_stalled_pilots()
        for (pid,) in self.db.all("SELECT prospect_id FROM op_pipeline WHERE stage IN ('qualified','contacted','needs_other_approver','engaged')"):
            if self.db.one("SELECT 1 FROM op_optouts WHERE prospect_id=?", (pid,)):
                continue
            last_out = self.db.one("SELECT MAX(sent_at) FROM op_messages WHERE prospect_id=? AND status!='failed' AND template_id!='tpl-pilot-status-v1'", (pid,))[0]
            if not last_out:
                continue
            n_out = self.db.one("SELECT COUNT(*) FROM op_messages WHERE prospect_id=? AND status!='failed' AND template_id IN ('tpl-intro-v1','tpl-followup-v1')", (pid,))[0]
            last_in = self.db.one("SELECT MAX(received_at) FROM op_inbox WHERE prospect_id=?", (pid,))[0]
            waiting = last_in is None or last_in < last_out
            due = datetime.fromisoformat(last_out) + timedelta(hours=self.policy.owner.contact_limits.min_hours_between_messages)
            if waiting and n_out - 1 < MAX_FOLLOWUPS and now >= due and n_out >= 1:
                base = f"followup:{pid}:{n_out}"       # n_out counts SUCCESSFUL sends, so a failed follow-up (mail outage) leaves the same base key: retry under a new key, bounded
                tried = self.db.one("SELECT COUNT(*) FROM op_events WHERE kind='follow_up_due' AND (event_id=? OR event_id LIKE ?)", (base, base + ":retry%"))[0]
                pending = self.db.one("SELECT 1 FROM op_events WHERE kind='follow_up_due' AND status IN ('queued','processing') AND (event_id=? OR event_id LIKE ?)", (base, base + ":retry%"))
                last = base if tried <= 1 else f"{base}:retry{tried - 1}"
                last_res = self.db.one("SELECT result FROM op_tasks WHERE dedupe_key=?", (f"follow_up_due:{pid}:{last}",))
                failed_send = bool(last_res and last_res[0] and '"outcome": "ERROR"' in last_res[0])     # transient send error only: a policy denial or a suppressed duplicate is final, not retried
                if not pending and tried < MAX_FOLLOWUP_ATTEMPTS and (tried == 0 or failed_send):
                    if self.bus.publish("follow_up_due", {"prospect_id": pid, "product_id": self._product(pid)}, base if tried == 0 else f"{base}:retry{tried}"):
                        emitted += 1
        for pid, stage, upd in self.db.all("SELECT prospect_id, stage, updated_at FROM op_pipeline WHERE stage NOT IN ('opted_out','low_fit','disqualified','pilot_live','lost')"):
            if now - datetime.fromisoformat(upd) > timedelta(days=STALL_DAYS):
                risks.append(f"prospect {pid} stalled in {stage} for over {STALL_DAYS} days")
        pend = self.db.one("SELECT COUNT(*) FROM op_approvals WHERE status='pending'")[0]
        if pend:
            risks.append(f"{pend} approval(s) waiting for the owner")
        failed = self.db.one("SELECT COUNT(*) FROM op_tasks WHERE status='failed'")[0]
        if failed:
            risks.append(f"{failed} failed task(s)")
        unk = self.db.one("SELECT COUNT(*) FROM op_operations WHERE state IN ('intent','executed','unknown')")[0]
        if unk:
            risks.append(f"{unk} external operation(s) not completed; reconciliation needed")
        spent = self.db.one("SELECT COALESCE(SUM(cost_usd),0) FROM op_model_usage WHERE substr(created_at,1,10)=?", (now.date().isoformat(),))[0]
        if spent >= 0.8 * self.policy.owner.budget.daily_model_usd:
            risks.append(f"model spend {spent:.2f} is at least 80% of the daily budget")
        if self.memsync:
            self._sync_memory(hb_id, risks)
        self.bus.publish("heartbeat", {"risks": risks}, hb_id)
        return {"followups_emitted": emitted, "risks": risks}

    def _sync_memory(self, hb_id: str, risks: list) -> None:
        """Business/operational memory is derived data: if refreshing it fails, the heartbeat (follow-ups, risk checks) still completes. The failure is
        traced as an operational event, audited, logged and surfaced as a risk; the next heartbeat tries again."""
        try:
            self.memsync.run()
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"[:300]
            risks.append(f"memory sync failed: {msg}")
            log.exception("memory sync failed during heartbeat %s", hb_id)
            try:
                self.orch.ex.traces.record("memory-sync", trigger_name="heartbeat", agent_id="memory-sync", event="memory_sync_failed", error=msg,
                                           reason="business/operational memory refresh failed; heartbeat continued")
                self.db.audit("memory_sync_failed", hb_id, msg)
            except Exception:
                log.exception("could not record the memory sync failure (database unavailable?)")

    def _retry_stalled_pilots(self) -> int:
        """A prospect that accepted (stage pilot_accepted) with no pilot, no open approval and no queued event: its approval expired or was blocked. Re-raise the event (bounded)."""
        n = 0
        for (pid,) in self.db.all("SELECT prospect_id FROM op_pipeline WHERE stage='pilot_accepted'"):
            ag = self.db.one("SELECT content FROM op_memory WHERE scope='prospect' AND entity_id=? AND kind='agreement' AND validity='valid'", (pid,))
            if not ag or self.db.one("SELECT 1 FROM op_pilots WHERE prospect_id=?", (pid,)):
                continue
            ag = json.loads(ag[0]); ref = f"{pid}-{ag['product_id']}"
            if self.db.one("SELECT 1 FROM op_approvals WHERE action_type='submit_pilot_order' AND status IN ('pending','approved') AND payload LIKE ?", (f'%"pilot_ref": "{ref}"%',)):
                continue
            if self.db.one("SELECT 1 FROM op_events WHERE kind='pilot_accepted' AND status IN ('queued','processing') AND payload LIKE ?", (f'%"pilot_ref": "{ref}"%',)):
                continue
            tries = self.db.one("SELECT COUNT(*) FROM op_events WHERE event_id LIKE ?", (f"pilot_accepted:{pid}:%",))[0]
            if tries < MAX_PILOT_RETRIES:
                if self.bus.publish("pilot_accepted", {"prospect_id": pid, "product_id": ag["product_id"], "customer_acceptance_ref": ag["acceptance_ref"], "terms_price_id": ag["price_id"], "pilot_ref": ref},
                                    f"pilot_accepted:{pid}:{ag['product_id']}:retry{tries}"):
                    n += 1
        return n

    def _retry_failed_replies(self) -> int:
        """A customer message whose reply send FAILED (trace action_error carrying its in_reply_to) and that has no reply yet is re-queued, at most MAX_REPLY_RETRIES times.
        Re-processing is safe: message memory is keyed by external_id, approvals are idempotent, sends are keyed."""
        n = 0
        for ext, pid in self.db.all("SELECT external_id, prospect_id FROM op_inbox WHERE processed=1"):
            if self.db.one("SELECT 1 FROM op_replies WHERE in_reply_to=?", (ext,)):
                continue
            if not self.db.one("SELECT 1 FROM op_traces WHERE event='action_error' AND proposed_action LIKE ?", (f'%"in_reply_to": "{ext}"%',)):
                continue
            tries = self.db.one("SELECT COUNT(*) FROM op_events WHERE event_id LIKE ?", (f"reply:{ext}:retry%",))[0]
            pending = self.db.one("SELECT 1 FROM op_events WHERE kind='customer_reply' AND status IN ('queued','processing') AND payload LIKE ?", (f'%"external_id": "{ext}"%',))
            if tries < MAX_REPLY_RETRIES and not pending:
                body = self.db.one("SELECT body FROM op_inbox WHERE external_id=?", (ext,))[0]
                if self.bus.publish("customer_reply", {"prospect_id": pid, "product_id": self._product(pid), "text": body, "external_id": ext}, f"reply:{ext}:retry{tries + 1}"):
                    n += 1
        return n

    def _product(self, pid):
        r = self.db.one("SELECT content FROM op_memory WHERE scope='prospect' AND entity_id=? AND kind='company' AND validity='valid' LIMIT 1", (pid,))
        pr = self.db.one("SELECT content FROM op_memory WHERE scope='prospect' AND entity_id=? AND kind='interest' AND validity='valid' LIMIT 1", (pid,))
        return json.loads(pr[0]).get("product_id") if pr else "prod-delivery-harness"

    def ingest_mail(self, mail) -> int:
        """Turn unprocessed inbound mail into customer_reply events (deduplicated by the mail external_id)."""
        n = 0
        for m in mail.unprocessed():
            payload = {"prospect_id": m["prospect_id"], "product_id": self._product(m["prospect_id"]), "text": m["body"], "external_id": m["external_id"]}
            d = self.optout.screen(m["prospect_id"], m["external_id"], m["body"]) if self.optout else None
            if d is not None and d.kind == "confirmed":
                mail.mark_processed(m["external_id"])        # recorded and acted on deterministically: no agent run, no model call
                continue
            if d is not None and d.kind == "ambiguous":
                payload["optout_signal"] = "ambiguous"       # the agent sees the hint; nothing was recorded
            if self.bus.publish("customer_reply", payload, f"reply:{m['external_id']}"):
                n += 1
            mail.mark_processed(m["external_id"])
        return n
