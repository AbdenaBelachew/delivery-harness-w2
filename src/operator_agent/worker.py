"""The service's run loop. Before this existed, nothing in the deployed service ticked the scheduler, ingested mail or recovered after a restart: those paths ran
only in tests and simulations. `Worker.recover()` runs once at start-up; `Worker.run_once()` is one cycle (ingest, heartbeat when due, tick); `start()` runs cycles on a
background thread until `stop()`.

Safe by construction: every cycle goes through the same scheduler, policy engine and kill switch as the tests (a cycle under the kill switch changes nothing and keeps
events queued), a failing cycle is logged, audited and survived, and the loop never decides anything itself. It cannot start a second cycle while one is running."""
import logging
import threading
import time
from datetime import datetime, timezone

from operator_agent.services import reply_claims

log = logging.getLogger("operator_agent.worker")


class Worker:
    def __init__(self, system, interval_s: float = 30.0, heartbeat_every_s: float = 300.0, clock=time.monotonic, now=lambda: datetime.now(timezone.utc)):
        self.s, self.interval_s, self.heartbeat_every_s, self.clock, self.now = system, interval_s, heartbeat_every_s, clock, now
        self._last_hb: float | None = None
        self._lock = threading.Lock()            # one cycle at a time
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.status = {"enabled": False, "cycles": 0, "last_cycle_at": None, "last_error": None, "recovery": None}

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
