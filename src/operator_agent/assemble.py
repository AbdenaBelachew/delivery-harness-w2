"""Wires the operator from the registries. Everything is loaded from the registry store (validated), nothing is hardcoded here."""
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from operator_agent.agents.executor import Executor
from operator_agent.agents.tools import default_tools
from operator_agent.context.builder import ContextBuilder
from operator_agent.db import OpDb
from operator_agent.memory.manager import MemoryManager
from operator_agent.memory.sync import MemorySync
from operator_agent.services.optout import OptOutService
from operator_agent.models.provider import ScriptedProvider
from operator_agent.observability.traces import TraceManager
from operator_agent.orchestration.orchestrator import Orchestrator
from operator_agent.policy.engine import PolicyEngine
from operator_agent.registries.store import Registry
from operator_agent.agents.integration_tools import integration_tools
from operator_agent.integrations.calendar import CalendarSandbox
from operator_agent.integrations.mail import MailSandbox
from operator_agent.integrations.factory import SimulatedWorldCredentials
from operator_agent.scheduler.events import EventBus, Scheduler
from operator_agent.services import meeting_commitments
from operator_agent.services.exactly_once import ExactlyOnce
from operator_agent.services.messenger import Messenger
from operator_agent.services.pilots import PilotService

DATA = Path(__file__).resolve().parents[2] / "market" / "registries"


def seed_registries(reg: Registry, data: Path = DATA, by: str = "seed"):
    reg.publish("owner", json.loads((data / "owner.json").read_text()), by)
    for f in sorted(data.glob("product_*.json")):
        reg.publish("product", json.loads(f.read_text()), by)
    for a in json.loads((data / "agents.json").read_text()):
        reg.publish("agent", a, by)


@dataclass
class System:
    db: OpDb; reg: Registry; owner: object; products: dict; agents: dict; policy: PolicyEngine; mem: MemoryManager
    builder: ContextBuilder; executor: Executor; orch: Orchestrator; traces: TraceManager; tools: dict; provider: object
    bus: EventBus = None; optout: OptOutService = None; memsync: MemorySync = None; sched: Scheduler = None; mail: MailSandbox = None; cal: CalendarSandbox = None; eo: ExactlyOnce = None; messenger: Messenger = None; pilots: PilotService = None


def build(db: OpDb | None = None, provider=None, market=None, factory=None, eo_hook=lambda p: None, now=lambda: datetime.now(timezone.utc), seed: bool = True, data: Path = DATA) -> System:
    from operator_agent.agents.brains import BRAINS
    from operator_agent.db import set_clock
    set_clock(now)
    db = db or OpDb(":memory:")
    reg = Registry(db)
    if seed and not reg.list_ids("owner"):
        seed_registries(reg, data)
    owner_id = reg.list_ids("owner")[0]
    owner = reg.get("owner", owner_id)
    products = {i: reg.get("product", i) for i in reg.list_ids("product")}
    agents = {i: reg.get("agent", i) for i in reg.list_ids("agent")}
    policy = PolicyEngine(db, owner, products, agents, now=now)
    mem = MemoryManager(db)
    recipes = json.loads((data / "context_recipes.json").read_text())
    versions = lambda: {"owner": reg.version("owner", owner_id), **{f"product:{i}": reg.version("product", i) for i in products}}
    builder = ContextBuilder(db, mem, owner, products, recipes, market, versions, agents)
    provider = provider or ScriptedProvider(BRAINS)
    traces = TraceManager(db)
    bus = EventBus(db, now)
    mail, cal, eo = MailSandbox(db, now), CalendarSandbox(db, now), ExactlyOnce(db, eo_hook)
    cal.on_change = lambda meeting_id: meeting_commitments.record(db, mem, meeting_id)      # a booking or cancellation becomes a commitment in the prospect's memory
    messenger = Messenger(mail, eo, mem, policy)
    pilots = PilotService(db, mem, factory, eo, bus, messenger, SimulatedWorldCredentials(), products) if factory else None
    tools = integration_tools(db, mem, products, bus, mail, cal, messenger, pilots, default_tools(db, mem, agents, products))
    ex = Executor(db, owner, agents, policy, builder, provider, tools, traces, now)
    orch = Orchestrator(db, ex)
    memsync = MemorySync(db, mem, owner, products, reg)
    optout = OptOutService(db, mem, traces)
    return System(db, reg, owner, products, agents, policy, mem, builder, ex, orch, traces, tools, provider, bus, optout, memsync, Scheduler(db, bus, orch, policy, now, memsync, optout), mail, cal, eo, messenger, pilots)
