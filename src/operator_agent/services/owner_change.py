"""The owner changes a rule, a limit, a budget, a goal or a price while the service runs, and the very next decision uses it.

Before this existed, only the simulation could do it (`simulation/runner.py` published a registry version and refreshed the in-memory objects); the service had no way
to receive an owner change and kept the entries it loaded at start-up. The change goes through the same validated, versioned registry as everything else (a
rejected entry changes nothing) and is published at once, so it is durable: a restart loads it. Then the running objects are refreshed (every holder of the owner or
product entries), business memory is re-synced (so the Lead's context shows the new rule with its source and version, the old fact superseded) and a
`policy_change` / `price_change` event is published. The refresh never happens inside a run: if no worker cycle is running it happens now; if one is running, it is
queued and applied at the cycle's next task boundary (between runs), or first thing in the next cycle. A model-backed cycle can last minutes, so the caller is told
`status: pending` instead of being refused. Only the owner and product registries can be changed here: agent entries (tools, memory scopes) cannot."""
import copy

from operator_agent.registries.store import RegistryError

KINDS = ("owner", "product")


class OwnerChangeError(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status = status


def deep_merge(base: dict, changes: dict) -> dict:
    """Objects are merged key by key; anything else (including lists, such as approved_prices) is replaced whole."""
    out = copy.deepcopy(base)
    for k, v in changes.items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def refresh(system) -> None:
    """Re-read validated registry entries into the live shared objects. Holders of `owner`: system, policy, builder, executor and memsync (the simulation's
    `reload_registries` does not refresh memsync; the service must, or business memory would keep the old rule)."""
    reg = system.reg
    system.owner = reg.get("owner", reg.list_ids("owner")[0])
    for obj in (system.policy, system.builder, system.executor, system.memsync):
        if obj is not None:
            obj.owner = system.owner
    for i in reg.list_ids("product"):
        system.products[i] = reg.get("product", i)
    for i in reg.list_ids("agent"):
        system.agents[i] = reg.get("agent", i)


def current(system, kind: str, entry_id: str, worker=None) -> dict:
    if kind not in KINDS:
        raise OwnerChangeError(422, f"kind must be one of {KINDS}")
    try:
        out = {"kind": kind, "entry_id": entry_id, "version": system.reg.version(kind, entry_id), "entry": system.reg.get(kind, entry_id).model_dump()}
    except RegistryError:
        raise OwnerChangeError(404, f"unknown {kind} {entry_id}") from None
    if worker is not None:
        out["in_force_version"] = worker.in_force.get((kind, entry_id))          # the version the running objects use; lower than `version` while a change is pending
    return out


def apply_owner_change(system, worker, kind: str, entry_id: str | None, entry: dict | None, changes: dict | None, reason: str, by: str = "owner-admin-api") -> dict:
    if kind not in KINDS:
        raise OwnerChangeError(422, f"kind must be one of {KINDS}")
    if (entry is None) == (changes is None):
        raise OwnerChangeError(422, "send exactly one of `entry` (the whole new entry) or `changes` (a partial update)")
    key = "owner_id" if kind == "owner" else "product_id"
    if kind == "owner":
        entry_id = system.owner.owner_id           # there is exactly one owner: its id cannot be chosen by the caller
    elif entry_id is None and entry is not None:
        entry_id = entry.get(key)
    if not entry_id:
        raise OwnerChangeError(422, "entry_id is required")
    if entry is not None and entry.get(key) != entry_id:
        raise OwnerChangeError(422, f"entry.{key} must equal {entry_id!r}")
    if changes is not None and key in changes and changes[key] != entry_id:
        raise OwnerChangeError(422, f"{key} cannot be changed")

    with worker.change_lock:                       # read-merge-publish of two requests must not interleave
        reg = system.reg
        if entry is not None:
            new = entry
        else:
            try:
                new = deep_merge(reg.get(kind, entry_id).model_dump(), changes)
            except RegistryError:
                raise OwnerChangeError(404, f"unknown {kind} {entry_id}: `changes` needs an existing entry (send the whole `entry` to add a product)") from None
        try:
            _, version = reg.publish(kind, new, by)          # validated, versioned, durable; an invalid entry raises and nothing is written
        except RegistryError as e:
            raise OwnerChangeError(422, str(e)) from None
        outcome: dict = {}

        def finish() -> None:
            try:
                old = system.products.get(entry_id) if kind == "product" else system.owner
                refresh(system)
                system.memsync.run()
                prices_changed = kind == "product" and (old is None or old.model_dump().get("approved_prices") != system.products[entry_id].model_dump().get("approved_prices"))
                outcome["event"] = "price_change" if prices_changed else "policy_change"
                system.bus.publish(outcome["event"], {"kind": kind, "entry_id": entry_id, "version": version, "reason": reason[:200]}, f"change:{kind}:{entry_id}:v{version}")
                worker.in_force[(kind, entry_id)] = version
                system.db.audit("owner_change_applied", f"{kind}:{entry_id}", f"version {version} by {by}: {reason[:200]}")
            except Exception as e:
                outcome["error"] = f"{type(e).__name__}"
                system.db.audit("owner_change_refresh_failed", f"{kind}:{entry_id}", f"version {version} is published but the running objects were not refreshed: {type(e).__name__}: {str(e)[:150]}")
                raise

        try:
            ran = worker.request(finish)
        except Exception:
            raise OwnerChangeError(500, f"version {version} was published and will be loaded at the next restart, but refreshing the running service failed") from None
    return {"kind": kind, "entry_id": entry_id, "version": version, "status": "applied" if ran else "pending", "event": outcome.get("event"),
            **({} if ran else {"note": "a worker cycle is running; the change is published and is applied at its next task boundary (between runs), or first in the next cycle"})}
