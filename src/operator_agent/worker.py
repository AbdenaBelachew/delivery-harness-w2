"""The service's run loop. Before this existed, nothing in the deployed service ticked the scheduler, ingested mail or recovered after a restart: those paths ran
only in tests and simulations. `Worker.recover()` runs once at start-up; `Worker.run_once()` is one cycle (ingest, heartbeat when due, tick); `start()` runs cycles on a
background thread until `stop()`.

Safe by construction: every cycle goes through the same scheduler, policy engine and kill switch as the tests (a cycle under the kill switch changes nothing and keeps
events queued), a failing cycle is logged, audited and survived, and the loop never decides anything itself. It cannot start a second cycle while one is running."""
import collections
import logging
import threading
import time
from datetime import datetime, timezone

from operator_agent.services import reply_claims

log = logging.getLogger("operator_agent.worker")


class WorkerBusy(RuntimeError):
    """A cycle is still running and the caller could not get the cycle lock in time."""


class Worker:
    def __init__(self, system, interval_s: float = 30.0, heartbeat_every_s: float = 300.0, clock=time.monotonic, now=lambda: datetime.now(timezone.utc)):
        self.s, self.interval_s, self.heartbeat_every_s, self.clock, self.now = system, interval_s, heartbeat_every_s, clock, now
        self._last_hb: float | None = None
        self._lock = threading.Lock()            # one cycle at a time
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.status = {"enabled": False, "cycles": 0, "last_cycle_at": None, "last_error": None, "recovery": None}
        self._pending: collections.deque = collections.deque()      # owner-change refreshes waiting for the next task boundary of a running cycle
        self.change_lock = threading.Lock()                          # one owner-change request at a time (read-merge-publish must not interleave)
        self.in_force: dict = {}                                     # (kind, entry_id) -> registry version the running objects were built from
        try:
            reg = system.reg
            self.in_force[("owner", system.owner.owner_id)] = reg.version("owner", system.owner.owner_id)
            for pid in system.products:
                self.in_force[("product", pid)] = reg.version("product", pid)
        except Exception:
            log.exception("could not read the registry versions in force")
        if getattr(system, "orch", None) is not None:
            system.orch.on_boundary = self.run_pending

    # ---------- restart recovery ----------
    def recover(self) -> dict:
        """After a restart: events left 'processing' go back to the queue, pilots left at 'intent' are resolved by lookup (never a blind retry), and reply claims whose send
        had completed are brought up to date. Nothing here sends anything. Stale tasks and expired approvals are handled by the heartbeat."""
        out = {"events_requeued": self.s.bus.recover_stuck(), "claims_repaired": reply_claims.repair_all(self.s.db), "pilots": 0}
        if self.s.pilots is not None:
            out["pilots"] = len(self.s.pilots.recover())
        if out["events_requeued"] or out["claims_repaired"] or out["pilots"]:
            self.s.db.audit("startup_recovery", None, str(out))
        self.status["recovery"] = out
        return out

    # ---------- one cycle ----------
    def run_once(self) -> dict:
        if not self._lock.acquire(blocking=False):
            return {"skipped": "a cycle is already running"}
        try:
            s = self.s
            self.run_pending()                                  # owner changes that arrived while the previous cycle was running
            out = {"ingested": s.sched.ingest_mail(s.mail)}
            t = self.clock()
            if self._last_hb is None or t - self._last_hb >= self.heartbeat_every_s:
                out["heartbeat"] = s.sched.heartbeat("hb-" + self.now().strftime("%Y%m%dT%H%M%S%f"))
                self._last_hb = t
            out["tick"] = s.sched.tick()
            self.status.update(cycles=self.status["cycles"] + 1, last_cycle_at=self.now().isoformat(), last_error=None)
            return out
        except Exception as e:
            msg = f"{type(e).__name__}: {str(e)[:200]}"
            self.status["last_error"] = msg
            log.exception("worker cycle failed")
            try:
                self.s.db.audit("worker_cycle_error", None, msg)
            except Exception:
                log.exception("could not audit the worker error (database unavailable?)")
            return {"error": msg}
        finally:
            self._lock.release()

    def request(self, fn, timeout_s: float = 2.0) -> bool:
        """Run `fn` as soon as no cycle is running. If a cycle is running, queue it: the cycle applies it at its next task boundary (between runs, never inside one), or
        the next cycle applies it first. Returns True if `fn` has run by the time this returns, False if it is still queued."""
        done: list = []

        def wrapped():
            fn()
            done.append(1)

        if self._lock.acquire(timeout=timeout_s):
            try:
                wrapped()
            finally:
                self._lock.release()
            return True
        self._pending.append(wrapped)
        if self._lock.acquire(blocking=False):             # the cycle ended while this was being queued
            try:
                self.run_pending()
            finally:
                self._lock.release()
        return bool(done)

    def run_pending(self) -> None:
        """Called by the cycle thread between runs (and at the start of each cycle). A failing change is audited and never breaks the cycle."""
        while True:
            try:
                fn = self._pending.popleft()
            except IndexError:
                return
            try:
                fn()
            except Exception as e:
                log.exception("queued owner change could not be applied")
                try:
                    self.s.db.audit("owner_change_refresh_failed", None, f"{type(e).__name__}: {str(e)[:200]}")
                except Exception:
                    log.exception("could not audit the failed owner change")

    def pending_count(self) -> int:
        return len(self._pending)

    # ---------- background thread ----------
    def start(self) -> None:
        if self._thread is not None or self.interval_s <= 0:
            return
        self.status["enabled"] = True
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="operator-worker", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.run_once()
            self._stop.wait(self.interval_s)

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None
        self.status["enabled"] = False
