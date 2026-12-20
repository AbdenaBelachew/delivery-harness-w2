"""Durable order jobs. pending -> running -> completed|failed|cancelled. Restart requeues running work."""
import json

from harness.core.db import Db, utcnow

JOB_STATES = ("pending", "running", "completed", "failed", "cancelled")
INTERRUPTED = ("discovering", "building", "testing", "deploying")


class JobStore:
    def __init__(self, db: Db):
        self.db = db

    def activate_run(self, run_id: str, expires_at: str | None) -> None:
        now = utcnow()
        with self.db.lock:
            self.db.conn.execute(
                "INSERT INTO runs (run_id,state,expires_at,updated_at) VALUES (?,?,?,?) "
                "ON CONFLICT(run_id) DO UPDATE SET state='active', expires_at=excluded.expires_at, updated_at=excluded.updated_at",
                (run_id, "active", expires_at, now))

    def end_run(self, run_id: str, state: str = "ended") -> None:
        if not run_id:
            return
        now = utcnow()
        with self.db.lock:
            self.db.conn.execute(
                "INSERT INTO runs (run_id,state,expires_at,updated_at) VALUES (?,?,NULL,?) "
                "ON CONFLICT(run_id) DO UPDATE SET state=excluded.state, updated_at=excluded.updated_at",
                (run_id, state, now))
            self.db.conn.execute(
                "UPDATE jobs SET state='cancelled', evidence=?, updated_at=? WHERE run_id=? AND state IN ('pending','running')",
                (state, now, run_id))

    def run_open(self, run_id: str | None) -> bool:
        if not run_id:
            return True
        with self.db.lock:
            row = self.db.conn.execute("SELECT state FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return row is None or row[0] == "active"

    def enqueue(self, order_id: str, run_id: str, kind: str) -> bool:
        """Insert a pending job. False if this order/run is already tracked."""
        now = utcnow()
        job_id = f"{order_id}:{run_id}"
        with self.db.lock:
            try:
                self.db.conn.execute(
                    "INSERT INTO jobs (job_id,order_id,run_id,kind,state,attempts,evidence,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (job_id, order_id, run_id, kind, "pending", 0, None, now, now))
                return True
            except Exception:
                return False

    def claim(self, order_id: str, run_id: str) -> bool:
        now = utcnow()
        with self.db.lock:
            if not self.run_open(run_id):
                self.db.conn.execute(
                    "UPDATE jobs SET state='cancelled', evidence='run_ended', updated_at=? WHERE order_id=? AND run_id=? AND state='pending'",
                    (now, order_id, run_id))
                return False
            return self.db.conn.execute(
                "UPDATE jobs SET state='running', attempts=attempts+1, updated_at=? WHERE order_id=? AND run_id=? AND state='pending'",
                (now, order_id, run_id)).rowcount == 1

    def finish(self, order_id: str, run_id: str, state: str, evidence: str | None = None) -> None:
        if state not in ("completed", "failed", "cancelled"):
            raise ValueError(state)
        with self.db.lock:
            self.db.conn.execute(
                "UPDATE jobs SET state=?, evidence=?, updated_at=? WHERE order_id=? AND run_id=? AND state IN ('pending','running')",
                (state, evidence, utcnow(), order_id, run_id))

    def run_state(self, run_id: str | None) -> str | None:
        if not run_id:
            return None
        with self.db.lock:
            row = self.db.conn.execute("SELECT state FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return None if row is None else row[0]

    def close_failed_runs(self) -> list[str]:
        """End active runs whose jobs are all terminal and at least one job failed."""
        closed = []
        now = utcnow()
        with self.db.lock:
            rows = self.db.conn.execute("SELECT run_id FROM runs WHERE state='active'").fetchall()
            for (run_id,) in rows:
                open_jobs = self.db.conn.execute(
                    "SELECT count(*) FROM jobs WHERE run_id=? AND state IN ('pending','running')", (run_id,)).fetchone()[0]
                failed = self.db.conn.execute(
                    "SELECT count(*) FROM jobs WHERE run_id=? AND state='failed'", (run_id,)).fetchone()[0]
                if failed and not open_jobs:
                    self.db.conn.execute(
                        "UPDATE runs SET state='ended', updated_at=? WHERE run_id=? AND state='active'", (now, run_id))
                    closed.append(run_id)
        return closed

    def get(self, order_id: str, run_id: str) -> dict | None:
        with self.db.lock:
            row = self.db.conn.execute(
                "SELECT job_id,order_id,run_id,kind,state,attempts,evidence FROM jobs WHERE order_id=? AND run_id=?",
                (order_id, run_id)).fetchone()
        if not row:
            return None
        return {"job_id": row[0], "order_id": row[1], "run_id": row[2], "kind": row[3], "state": row[4], "attempts": row[5], "evidence": row[6]}

    def recover(self) -> list[tuple[str, str]]:
        """Requeue interrupted work. Returns (order_id, run_id) pairs that should be scheduled."""
        now = utcnow()
        with self.db.lock:
            self.db.conn.execute("UPDATE jobs SET state='pending', updated_at=? WHERE state='running'", (now,))
            rows = self.db.conn.execute(
                "SELECT order_id, payload, state FROM orders").fetchall()
            pending = []
            for order_id, payload, state in rows:
                body = json.loads(payload) if payload else {}
                run_id = str(body.get("run_id") or "")
                kind = "change" if body.get("kind") == "change" else "new"
                if state in INTERRUPTED:
                    self.db.conn.execute("UPDATE orders SET state='queued', updated_at=? WHERE order_id=?", (now, order_id))
                    state = "queued"
                if state == "queued" and run_id:
                    self.enqueue(order_id, run_id, kind)
            jobs = self.db.conn.execute("SELECT order_id, run_id FROM jobs WHERE state='pending'").fetchall()
            pending.extend((oid, rid) for oid, rid in jobs)
        self.close_failed_runs()
        return pending
