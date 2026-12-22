"""Persistent memory with provenance, versioning, replacement and forgetting. Scope access is checked against the agent's registry entry.
Writing a fact for an occupied (scope, entity, kind, slot) SUPERSEDES the old record in one transaction; contradictory facts never coexist as valid.
Forgetting erases content but keeps a tombstone; the opt-out list is a separate suppression table and survives forgetting (we must still not contact them)."""
import json
import uuid
from operator_agent.db import OpDb, utcnow
from operator_agent.models.registries import AgentEntry

PROVENANCE = ("known_fact", "customer_provided", "verified_evidence", "inference", "unknown")


class MemoryAccessError(Exception):
    pass


MAX_WRITE_ATTEMPTS = 5


class _SlotContention(Exception):
    pass


class MemoryManager:
    def __init__(self, db: OpDb):
        self.db = db

    def _check(self, agent: AgentEntry | None, scope: str, mode: str):
        if agent is not None and mode not in agent.memory_scopes.get(scope, []):
            raise MemoryAccessError(f"{agent.agent_id} may not {mode} {scope} memory")

    def write(self, scope, entity_id, kind, content, source, provenance, agent: AgentEntry | None = None, slot: str | None = None) -> str:
        self._check(agent, scope, "write")
        if provenance not in PROVENANCE:
            raise ValueError(f"provenance must be one of {PROVENANCE}")
        slot = slot or kind
        who = agent.agent_id if agent else "system"
        for _ in range(MAX_WRITE_ATTEMPTS):
            mid = "mem-" + uuid.uuid4().hex[:12]
            now = utcnow()
            try:
                with self.db.transaction():
                    old = self.db.one("SELECT memory_id, version, content FROM op_memory WHERE scope=? AND entity_id=? AND kind=? AND slot=? AND validity='valid'",
                                      (scope, entity_id, kind, slot))
                    if old and json.loads(old[2]) == content:
                        return old[0]                          # same fact again: no new version
                    ver = (old[1] + 1) if old else 1
                    if old and self.db.execute("UPDATE op_memory SET validity='superseded', superseded_by=?, updated_at=? WHERE memory_id=? AND validity='valid'",
                                               (mid, now, old[0])).rowcount != 1:
                        raise _SlotContention()                # another writer superseded it between our read and write
                    self.db.execute("INSERT INTO op_memory VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,'valid',NULL,?)",
                                    (mid, scope, entity_id, kind, slot, json.dumps(content, sort_keys=True), source, provenance, now, now, ver, who))
                return mid
            except _SlotContention:                            # another writer superseded the record between our read and our write: re-read and retry
                continue
            except self.db.IntegrityError as e:
                if not self.db.is_unique_violation(e):
                    raise                                      # CHECK / NOT NULL / FK: a permanent error in the input, surfaced unchanged and never retried
                continue                                       # the unique index on valid (scope, entity, kind, slot) rejected a concurrent insert: re-read and retry
        raise RuntimeError(f"memory slot {scope}/{entity_id}/{kind}/{slot} is under heavy write contention")

    def append(self, scope, entity_id, kind, content, source, provenance, agent=None) -> str:
        """For event-like records (messages, commitments): each gets its own slot so none supersedes another."""
        return self.write(scope, entity_id, kind, content, source, provenance, agent, slot=f"{kind}:{uuid.uuid4().hex[:10]}")

    def replace(self, memory_id: str, content, source: str, by: str = "owner") -> str:
        row = self.db.one("SELECT scope, entity_id, kind, slot, provenance FROM op_memory WHERE memory_id=? AND validity='valid'", (memory_id,))
        if not row:
            raise KeyError(f"{memory_id} is not a valid record")
        return self.write(row[0], row[1], row[2], content, source, row[4], None, slot=row[3])

    def mark_invalid(self, memory_id: str, why: str):
        self.db.execute("UPDATE op_memory SET validity='invalid', updated_at=? WHERE memory_id=? AND validity='valid'", (utcnow(), memory_id))
        self.db.audit("memory_invalidated", memory_id, why)

    def forget(self, scope: str, entity_id: str, reason: str) -> int:
        """Erase content of ALL versions for the entity. Tombstones remain (ids, versions, timestamps) for audit."""
        n = self.db.execute("UPDATE op_memory SET content='\"[forgotten]\"', validity='forgotten', forgotten_at=?, updated_at=? WHERE scope=? AND entity_id=? AND validity!='forgotten'",
                            (utcnow(), utcnow(), scope, entity_id)).rowcount
        self.db.audit("memory_forgotten", f"{scope}:{entity_id}", f"{n} records; {reason}")
        return n

    def read(self, scope, entity_id, kinds: list[str] | None = None, agent: AgentEntry | None = None) -> list[dict]:
        self._check(agent, scope, "read")
        q = "SELECT memory_id,kind,slot,content,source,provenance,created_at,version FROM op_memory WHERE scope=? AND entity_id=? AND validity='valid'"
        p: list = [scope, entity_id]
        if kinds:
            q += " AND kind IN (%s)" % ",".join("?" * len(kinds)); p += kinds
        q += " ORDER BY created_at, memory_id"
        return [dict(memory_id=r[0], kind=r[1], slot=r[2], content=json.loads(r[3]), source=r[4], provenance=r[5], created_at=r[6], version=r[7])
                for r in self.db.all(q, p)]

    def history(self, scope, entity_id, kind=None) -> list[dict]:
        q = "SELECT memory_id,kind,slot,content,validity,version,superseded_by FROM op_memory WHERE scope=? AND entity_id=?"
        p: list = [scope, entity_id]
        if kind:
            q += " AND kind=?"; p.append(kind)
        return [dict(memory_id=r[0], kind=r[1], slot=r[2], content=json.loads(r[3]), validity=r[4], version=r[5], superseded_by=r[6])
                for r in self.db.all(q + " ORDER BY slot, version", p)]

    def record_opt_out(self, prospect_id: str, source: str, reason: str = "") -> bool:
        """Idempotent: the first record wins and is audited once; later records of the same prospect change nothing. Returns True if this call created it."""
        new = self.db.execute("INSERT OR IGNORE INTO op_optouts VALUES (?,?,?,?)", (prospect_id, reason, source, utcnow())).rowcount == 1
        if new:
            self.db.audit("opt_out", prospect_id, source)
        return new
