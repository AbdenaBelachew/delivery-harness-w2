"""Structured traces (one row per agent step or event) plus JSON-lines mirror. Secrets are redacted before anything is stored."""
import json
import re
import uuid
from operator_agent.db import OpDb, utcnow

SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_-]{8,}|whsec_[A-Za-z0-9+/=]{8,}|Bearer\s+[A-Za-z0-9._-]{8,}|(?:api[_-]?key|password|token|secret)\s*[:=]\s*\S+)", re.I)


def redact(x):
    if isinstance(x, str):
        return SECRET_RE.sub("[REDACTED]", x)
    if isinstance(x, dict):
        return {k: redact(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [redact(v) for v in x]
    return x


class TraceManager:
    COLS = ("trigger_name", "agent_id", "agent_version", "provider", "model", "context_manifest", "tokens_in", "tokens_out", "cost_usd", "cost_basis",
            "tool_calls", "proposed_action", "policy_evaluation", "approval_ref", "execution_result", "error", "reason", "event")

    def __init__(self, db: OpDb):
        self.db = db

    def record(self, run_id: str, **f) -> str:
        tid = "tr-" + uuid.uuid4().hex[:12]
        vals = []
        for c in self.COLS:
            v = redact(f.get(c))
            vals.append(json.dumps(v, default=str, sort_keys=True) if isinstance(v, (dict, list)) else v)
        self.db.execute(f"INSERT INTO op_traces (trace_id,run_id,ts,{','.join(self.COLS)}) VALUES (?,?,?,{','.join('?' * len(self.COLS))})", (tid, run_id, utcnow(), *vals))
        return tid

    def for_run(self, run_id: str) -> list[dict]:
        cur = self.db.execute("SELECT * FROM op_traces WHERE run_id=? ORDER BY rowid", (run_id,))
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]

    def events(self, event: str) -> list[dict]:
        cur = self.db.execute("SELECT * FROM op_traces WHERE event=? ORDER BY rowid", (event,))
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]
