"""Durable relay inbox. A message is not replied until Sim Hours confirms the reply."""
import json

from harness.core.db import Db, utcnow

STATES = ("received", "persisted", "acknowledged", "processing", "reply_pending", "replied", "failed")
OPEN_STATES = ("received", "persisted", "acknowledged", "processing", "reply_pending")


def _safe_ids(item: dict) -> tuple[str, str, str, str]:
    args = item.get("arguments") or item.get("input") or item.get("args") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = {}
    if not isinstance(args, dict):
        args = {}
    return (
        str(item.get("kind") or ""),
        str(item.get("tool") or item.get("name") or item.get("method") or ""),
        str(args.get("run_id") or item.get("run_id") or ""),
        str(args.get("product_id") or item.get("product_id") or ""),
    )


class InboxStore:
    def __init__(self, db: Db):
        self.db = db

    def persist(self, item: dict) -> dict:
        mid = str(item["message_id"])
        kind, tool, run_id, product_id = _safe_ids(item)
        now = utcnow()
        with self.db.lock:
            row = self.db.conn.execute(
                "SELECT message_id,state,item_json,reply_json,attempts,error FROM relay_messages WHERE message_id=?",
                (mid,),
            ).fetchone()
            if row:
                return self._row(row)
            self.db.conn.execute(
                "INSERT INTO relay_messages (message_id,state,kind,tool,run_id,product_id,item_json,reply_json,attempts,error,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, "received", kind, tool, run_id, product_id, json.dumps(item), None, 0, None, now, now),
            )
            self.db.conn.execute(
                "UPDATE relay_messages SET state='persisted', updated_at=? WHERE message_id=?",
                (now, mid),
            )
        return {"message_id": mid, "state": "persisted", "item": item, "reply": None, "attempts": 0, "error": None}

    def get(self, message_id: str) -> dict | None:
        with self.db.lock:
            row = self.db.conn.execute(
                "SELECT message_id,state,item_json,reply_json,attempts,error FROM relay_messages WHERE message_id=?",
                (message_id,),
            ).fetchone()
        return self._row(row) if row else None

    def set_state(self, message_id: str, state: str, *, reply: dict | None = None, error: str | None = None, bump: bool = False) -> None:
        if state not in STATES:
            raise ValueError(state)
        now = utcnow()
        with self.db.lock:
            if bump:
                self.db.conn.execute(
                    "UPDATE relay_messages SET state=?, reply_json=COALESCE(?, reply_json), error=?, attempts=attempts+1, updated_at=? WHERE message_id=?",
                    (state, json.dumps(reply) if reply is not None else None, error, now, message_id),
                )
            else:
                self.db.conn.execute(
                    "UPDATE relay_messages SET state=?, reply_json=COALESCE(?, reply_json), error=?, updated_at=? WHERE message_id=?",
                    (state, json.dumps(reply) if reply is not None else None, error, now, message_id),
                )

    def open_messages(self) -> list[dict]:
        with self.db.lock:
            rows = self.db.conn.execute(
                "SELECT message_id,state,item_json,reply_json,attempts,error FROM relay_messages WHERE state IN (?,?,?,?,?) ORDER BY created_at",
                OPEN_STATES,
            ).fetchall()
        return [self._row(r) for r in rows]

    def counts(self) -> dict:
        with self.db.lock:
            rows = self.db.conn.execute("SELECT state, count(*) FROM relay_messages GROUP BY state").fetchall()
        out = {s: 0 for s in STATES}
        for state, n in rows:
            out[state] = n
        out["pending_replies"] = out["reply_pending"]
        out["failed"] = out["failed"]
        out["open"] = sum(out[s] for s in OPEN_STATES)
        return out

    @staticmethod
    def _row(row) -> dict:
        item = json.loads(row[2]) if row[2] else {}
        reply = json.loads(row[3]) if row[3] else None
        return {"message_id": row[0], "state": row[1], "item": item, "reply": reply, "attempts": row[4], "error": row[5]}
