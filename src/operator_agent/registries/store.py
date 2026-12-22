"""Versioned registry store. publish() validates before writing; load() re-validates, so an invalid row can never be executed."""
import json
from pydantic import ValidationError
from operator_agent.db import OpDb, utcnow
from operator_agent.models.registries import AgentEntry, OwnerConfig, ProductEntry

SCHEMAS = {"owner": (OwnerConfig, "owner_id"), "product": (ProductEntry, "product_id"), "agent": (AgentEntry, "agent_id")}


class RegistryError(Exception):
    pass


class Registry:
    def __init__(self, db: OpDb):
        self.db = db

    def publish(self, kind: str, entry: dict, by: str):
        model, key = SCHEMAS[kind]
        try:
            obj = model.model_validate(entry)
        except ValidationError as e:
            self.db.audit("registry_rejected", f"{kind}:{entry.get(key)}", str(e)[:500])
            raise RegistryError(f"invalid {kind} entry: {e.error_count()} error(s)") from e
        eid = getattr(obj, key)
        for _ in range(3):
            try:
                with self.db.transaction():
                    cur = self.db.one("SELECT COALESCE(MAX(version),0) FROM op_registry WHERE kind=? AND entry_id=?", (kind, eid))[0]
                    self.db.execute("INSERT INTO op_registry VALUES (?,?,?,?,?,?)", (kind, eid, cur + 1, obj.model_dump_json(), utcnow(), by))
                    self.db.audit("registry_published", f"{kind}:{eid}", f"version {cur + 1} by {by}")
                break
            except self.db.IntegrityError as e:
                if not self.db.is_unique_violation(e):
                    raise
                continue                         # another publisher took this version number concurrently: recompute and retry
        else:
            raise RegistryError(f"could not publish {kind} {eid}: concurrent publishers kept taking the next version")
        return obj, cur + 1

    def get(self, kind: str, entry_id: str, version: int | None = None):
        model, _ = SCHEMAS[kind]
        if version is None:
            row = self.db.one("SELECT body, version FROM op_registry WHERE kind=? AND entry_id=? ORDER BY version DESC LIMIT 1", (kind, entry_id))
        else:
            row = self.db.one("SELECT body, version FROM op_registry WHERE kind=? AND entry_id=? AND version=?", (kind, entry_id, version))
        if not row:
            raise RegistryError(f"{kind} {entry_id} not found")
        try:
            return model.model_validate(json.loads(row[0]))
        except ValidationError as e:
            raise RegistryError(f"stored {kind} {entry_id} v{row[1]} is invalid and will not be used") from e

    def version(self, kind: str, entry_id: str) -> int:
        r = self.db.one("SELECT MAX(version) FROM op_registry WHERE kind=? AND entry_id=?", (kind, entry_id))
        return r[0] or 0

    def list_ids(self, kind: str) -> list[str]:
        return [r[0] for r in self.db.all("SELECT DISTINCT entry_id FROM op_registry WHERE kind=? ORDER BY entry_id", (kind,))]

    def history(self, kind: str, entry_id: str):
        return [(r[0], r[1], r[2]) for r in self.db.all(
            "SELECT version, created_at, created_by FROM op_registry WHERE kind=? AND entry_id=? ORDER BY version", (kind, entry_id))]
