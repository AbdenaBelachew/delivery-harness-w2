"""Durable event bus + heartbeat. Events are deduplicated by event_id (INSERT OR IGNORE on the primary key). A tick claims due events atomically, hands
them to the Lead as one batch, then drains the task queue. Heartbeat derives follow-ups and risks from state; it never sends anything itself."""
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Callable

from operator_agent.db import OpDb, utcnow
from operator_agent.orchestration.orchestrator import RETRYABLE_TASKS
from operator_agent.services import reply_claims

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
MAX_TASK_RETRIES = 3               # re-runs of a specialist task whose MODEL call failed (timeout, invalid output, blocked): after that it stays failed and is reported as a risk
STALE_TASK_MINUTES = 30            # a task `running` longer than this has lost its worker (a run is capped at 30 s of model time, so this is far beyond any live run)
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
                self.orch.boundary()
                out = self.orch.ex.execute_approved(e["approval_id"])
                res["approved_actions"].append(out)
                if out["status"] == "denied" and any("kill switch" in r for r in out.get("reasons", [])):
                    self.bus.defer(e["event_id"]); continue            # the approval stays valid until it expires; try again after the switch is released
                if out["status"] in ("denied", "error"):               # B2: an approved action that did not run is audited here and shown as a heartbeat risk, never silent
                    self.db.audit("approved_action_not_executed", e["approval_id"], f"{out['status']}: {'; '.join(out.get('reasons') or [str(out.get('error', ''))])}"[:300])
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
        if not res["tasks"] and self.db.one("SELECT 1 FROM op_tasks WHERE status='queued'"):
            res["tasks"] = self.orch.drain()                  # tasks re-queued by the heartbeat retry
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
        reply_claims.repair_all(self.db)          # a send that completed but whose claim was not yet marked (crash window): bookkeeping only, nothing is sent
        emitted += self._retry_failed_replies()
        emitted += self._retry_stalled_pilots()
        emitted += self._retry_failed_model_tasks()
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
        stuck = self.db.one("SELECT COUNT(*) FROM op_approvals WHERE status='approved'")[0]
        if stuck:
            risks.append(f"{stuck} owner-approved action(s) have NOT been executed (blocked by policy or waiting): the owner should be told")
        failed_ap = self.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='approved_action_not_executed' AND detail LIKE 'error:%'")[0]
        if failed_ap:
            risks.append(f"{failed_ap} owner-approved action(s) failed while executing: the approval was used up but the action may not have happened")
        blocked_cl = self.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='claimed_body_blocked'")[0]
        if blocked_cl:
            risks.append(f"{blocked_cl} claimed reply body/bodies were not sent because current policy no longer permits them")
        failed = self.db.one("SELECT COUNT(*) FROM op_tasks WHERE status='failed'")[0]
        if failed:
            risks.append(f"{failed} failed task(s)")
        exhausted = self.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='task_retry_exhausted'")[0]
        if exhausted:
            risks.append(f"{exhausted} task(s) gave up after {MAX_TASK_RETRIES} retries: customer work was NOT done")
        open_c = reply_claims.open_claims(self.db, (now - timedelta(minutes=STALE_TASK_MINUTES)).isoformat())
        if open_c:
            risks.append(f"{open_c} reply claim(s) not completed: the customer may not have been answered; only the ORIGINAL claimed body and key will ever be sent")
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

    RETRY_STATUSES = ("model_error", "invalid_output", "blocked", "all_denied")

    def _retry_failed_model_tasks(self) -> int:
        """Recover customer work that was lost without anyone doing it: a specialist task that FAILED before doing anything (model_error / invalid_output / blocked /
        all_denied) or that was left `running` by a worker that died. Its event is already done, so nothing else would re-run it. The same task row is re-queued, at most
        MAX_TASK_RETRIES times in total. Retry state lives in op_audit (survives restarts). Each re-queue and its `task_retry` audit row are ONE transaction, and the UPDATE
        is conditional on the state that was read, so two workers cannot both re-queue it. Nothing is retried while the kill switch is engaged or for an opted-out prospect."""
        if self.policy.kill_engaged():
            return 0
        n = 0
        for tid, to, kind, payload, result, upd, state in self._recoverable_tasks():
            try:
                n += self._recover(tid, to, kind, payload, result, upd, state)
            except Exception as e:           # a rolled-back transition leaves the task exactly as it was; the next heartbeat tries again
                try:
                    self.db.audit("task_retry_error", tid, f"{type(e).__name__}: {str(e)[:120]}")
                except Exception:
                    pass
        return n

    def _recoverable_tasks(self) -> list:
        cutoff = (self.now() - timedelta(minutes=STALE_TASK_MINUTES)).isoformat()
        rows = [(*r, "failed") for r in self.db.all("SELECT task_id, to_agent, kind, payload, result, updated_at FROM op_tasks WHERE status='failed' ORDER BY created_at, task_id")]
        rows += [(*r, "running") for r in self.db.all("SELECT task_id, to_agent, kind, payload, result, updated_at FROM op_tasks WHERE status='running' AND updated_at<? ORDER BY created_at, task_id", (cutoff,))]
        return rows

    def _recover(self, tid, to, kind, payload, result, upd, state) -> int:
        try:
            pl = json.loads(payload)
            res = json.loads(result or "{}")
        except ValueError:
            return 0
        res = res if isinstance(res, dict) else {}
        pid = pl.get("prospect_id")
        if state == "failed":
            if (to, kind) not in RETRYABLE_TASKS or res.get("status") not in self.RETRY_STATUSES:
                return 0
            label = res["status"]
        else:
            label = "stale_running"
        guard = ("status=? AND updated_at=? AND COALESCE(result,'')=?", (state, upd, result or ""))      # compare-and-swap on exactly what was read
        if pid and self.db.one("SELECT 1 FROM op_optouts WHERE prospect_id=?", (pid,)):
            if state == "running":            # never re-run work for someone who opted out; close it so it does not hang
                with self.db.transaction():
                    if self.db.execute(f"UPDATE op_tasks SET status='rejected', result=?, updated_at=? WHERE task_id=? AND {guard[0]}", (json.dumps({"status": "abandoned", "reason": "prospect opted out"}), utcnow(), tid, *guard[1])).rowcount == 1:
                        self.db.audit("task_abandoned", tid, "stale running task of an opted-out prospect was closed, not re-run")
            return 0
        if state == "running" and kind == "customer_reply" and pl.get("external_id") and (self.db.one("SELECT 1 FROM op_replies WHERE in_reply_to=?", (pl["external_id"],)) or reply_claims.repair(self.db, pl["external_id"]) in ("sent", "repaired")):
            with self.db.transaction():       # the worker died AFTER replying: the work is done, do not run it again
                if self.db.execute(f"UPDATE op_tasks SET status='done', result=?, updated_at=? WHERE task_id=? AND {guard[0]}", (json.dumps({"status": "recovered_already_done"}), utcnow(), tid, *guard[1])).rowcount == 1:
                    self.db.audit("task_recovered_done", tid, "stale running task: the customer had already been answered")
            return 0
        if state == "running" and (to, kind) not in RETRYABLE_TASKS:
            with self.db.transaction():       # no automatic re-run for this kind (it has its own recovery): make the loss visible as a failed task
                if self.db.execute(f"UPDATE op_tasks SET status='failed', result=?, updated_at=? WHERE task_id=? AND {guard[0]}", (json.dumps({"status": "stale_running"}), utcnow(), tid, *guard[1])).rowcount == 1:
                    self.db.audit("task_stale_failed", tid, f"{to} {kind}: worker lost; marked failed")
            return 0
        tries = self.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='task_retry' AND ref=?", (tid,))[0]
        if tries >= MAX_TASK_RETRIES:
            with self.db.transaction():
                if state == "running" and self.db.execute(f"UPDATE op_tasks SET status='failed', result=?, updated_at=? WHERE task_id=? AND {guard[0]}", (json.dumps({"status": "stale_running"}), utcnow(), tid, *guard[1])).rowcount != 1:
                    return 0
                if not self.db.one("SELECT 1 FROM op_audit WHERE kind='task_retry_exhausted' AND ref=?", (tid,)):
                    self.db.audit("task_retry_exhausted", tid, f"{to} {kind}: still not done ({label}) after {tries} retries")
            return 0
        with self.db.transaction():           # re-queue + audit: both or neither
            if self.db.execute(f"UPDATE op_tasks SET status='queued', updated_at=? WHERE task_id=? AND {guard[0]}", (utcnow(), tid, *guard[1])).rowcount != 1:
                return 0
            self.db.audit("task_retry", tid, f"attempt {tries + 1} of {MAX_TASK_RETRIES} after {label}")
        return 1

    def _sync_memory(self, hb_id: str, risks: list) -> None:
        """Business/operational memory is derived data: if refreshing it fails, the heartbeat (follow-ups, risk checks) still completes. The failure is
        traced as an operational event, audited, logged and surfaced as a risk; the next heartbeat tries again."""
        try:
            self.memsync.run()
            from operator_agent.services import meeting_commitments
            meeting_commitments.reconcile(self.db, self.memsync.mem)           # a booking whose commitment was not written (crash, failure) is repaired here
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
            if self.db.one("SELECT 1 FROM op_replies WHERE in_reply_to=?", (ext,)) or reply_claims.repair(self.db, ext) in ("sent", "repaired"):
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
