import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
import pytest
from operator_agent.db import OpDb
from operator_agent.policy.engine import PolicyEngine
from operator_agent.registries.store import Registry

DATA = Path(__file__).resolve().parents[2] / "market" / "registries"


PG_DSN = os.environ.get("OPERATOR_PG_DSN")


@pytest.fixture(params=["sqlite", "postgresql"])
def db_factory(request, tmp_path):
    """Returns mk() -> a database handle onto THE SAME storage each call (call twice to simulate a process restart). Runs every dependent test on both backends."""
    if request.param == "postgresql":
        if not PG_DSN:
            pytest.skip("OPERATOR_PG_DSN not set: PostgreSQL backend not exercised")
        from operator_agent.db import PgDb
        schema = "t_" + uuid.uuid4().hex[:10]
        handles = []
        def mk():
            h = PgDb(PG_DSN, schema); handles.append(h); return h
        yield mk
        for h in handles:
            if not h.conn.closed:
                h.conn.close()
        import psycopg
        with psycopg.connect(PG_DSN, autocommit=True) as c:
            c.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
    else:
        path = str(tmp_path / "op.db")
        yield lambda: OpDb(path)


class Clock:
    def __init__(self): self.t = datetime(2026, 1, 5, 9, 0, tzinfo=timezone.utc)
    def __call__(self): return self.t


def load(name): return json.loads((DATA / name).read_text())


@pytest.fixture
def clock(): return Clock()


@pytest.fixture
def world(clock, db_factory):
    db = db_factory()
    reg = Registry(db)
    reg.publish("owner", load("owner.json"), "test")
    for f in ("product_delivery_harness.json", "product_compliance_reports.json"):
        reg.publish("product", load(f), "test")
    for a in load("agents.json"):
        reg.publish("agent", a, "test")
    owner = reg.get("owner", "owner-1")
    products = {i: reg.get("product", i) for i in reg.list_ids("product")}
    agents = {i: reg.get("agent", i) for i in reg.list_ids("agent")}
    eng = PolicyEngine(db, owner, products, agents, now=clock)
    return type("W", (), dict(db=db, reg=reg, eng=eng, owner=owner, products=products, agents=agents, clock=clock))()


class DictMarket:
    def __init__(self, companies): self.c = companies
    def get_company(self, pid): return self.c.get(pid)


COMPANY = {"name": "Acme Tools", "industry": "logistics", "team_size": 12, "backlog": ["refund desk", "report generator"], "budget_band": "adequate",
           "stack": ["Python", "SQLite"], "decision_makers": [{"name": "Dana", "role": "CTO", "public": True}]}


@pytest.fixture
def sysm(clock, db_factory):
    from operator_agent.assemble import build
    return build(db_factory(), market=DictMarket({"p1": COMPANY, "p2": {**COMPANY, "name": "Other Co", "team_size": 2}}), now=clock)


class CountingClient:
    """Wraps the harness TestClient and counts calls per path (to prove no duplicate submission)."""
    def __init__(self, c): self.c, self.n = c, {}
    def post(self, path, **kw):
        self.n[path] = self.n.get(path, 0) + 1
        return self.c.post(path, **kw)


@pytest.fixture
def harness():
    """The REAL Week 2 front door, in-process. Its build pipeline is a no-op stub (the real Pipeline needs a model and git); tests advance order state directly."""
    from fastapi.testclient import TestClient
    from harness.api.main import create_app
    from harness.core.config import Config
    from harness.core.db import Db
    db = Db()
    app = create_app(Config("", "", "", 0.0, "", "./workdir", 8080, "sekret"), db, pipeline=lambda oid: None)
    return type("H", (), dict(db=db, client=CountingClient(TestClient(app)), secret="sekret",
                              orders=lambda self: db.conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0],
                              set_state=lambda self, oid, st: db.conn.execute("UPDATE orders SET state=? WHERE order_id=?", (st, oid))))()


@pytest.fixture
def full(clock, harness, db_factory):
    from operator_agent.assemble import build
    from operator_agent.db import OpDb
    from operator_agent.integrations.factory import FactoryClient
    def make(hook=lambda p: None):
        return build(db_factory(), market=DictMarket({"p1": COMPANY}), factory=FactoryClient(harness.client, harness.secret), eo_hook=hook, now=clock)
    s = make()
    s.make, s.harness = make, harness
    return s


@pytest.fixture
def sim(clock, harness, db_factory):
    """Full stack on the real market + the real Week 2 front door (its build pipeline is a stub that advances one state per simulated day)."""
    from operator_agent.assemble import build
    from operator_agent.db import OpDb
    from operator_agent.integrations.factory import FactoryClient
    from operator_agent.market.sim import MarketSim
    from operator_agent.simulation.runner import SimRunner
    m = MarketSim()
    s = build(db_factory(), market=m, factory=FactoryClient(harness.client, harness.secret), now=clock)
    order = ["queued", "building", "testing", "deploying", "live"]
    def progress(day):
        for (oid, st) in harness.db.conn.execute("SELECT order_id, state FROM orders").fetchall():
            if st in order and st != "live":
                harness.set_state(oid, order[order.index(st) + 1])
    def make(**kw):
        return SimRunner(s, m, clock, factory_progress=progress, **kw), s
    make.harness = harness
    return make
