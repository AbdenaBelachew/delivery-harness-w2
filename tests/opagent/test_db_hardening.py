"""Database hardening: migrations (atomic, upgrade, race), memory-slot integrity, reconnect, concurrency across connections, DSN handling,
business/operational memory records. Tests marked PG need OPERATOR_PG_DSN (PostgreSQL 17); without it they are SKIPPED, not passed."""
import json
import threading
import uuid
from pathlib import Path

import pytest

import operator_agent.db as D
from operator_agent.assemble import build
from operator_agent.db import OpDb, PgDb
from conftest import PG_DSN, load

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def pg_schema():
    if not PG_DSN:
        pytest.skip("OPERATOR_PG_DSN not set: PostgreSQL backend not exercised")
    import psycopg
    schemas = []

    def new():
        s = "h_" + uuid.uuid4().hex[:10]; schemas.append(s); return s
    yield new
    with psycopg.connect(PG_DSN, autocommit=True) as c:
        for s in schemas:
            c.execute(f'DROP SCHEMA IF EXISTS "{s}" CASCADE')


def race(fns):
    b = threading.Barrier(len(fns)); out = [None] * len(fns)

    def run(i):
        b.wait()
        try:
            out[i] = fns[i]()
        except Exception as e:
            out[i] = e
    ts = [threading.Thread(target=run, args=(i,)) for i in range(len(fns))]
    [t.start() for t in ts]; [t.join() for t in ts]
    return out


def old_migrations(tmp_path, upto="005"):
    d = tmp_path / "mig"; d.mkdir()
    for f in sorted(D.MIGRATIONS.glob("*.sql")):
        if f.name < upto:
            (d / f.name).write_text(f.read_text())
    return d


# ---------------- gap 1: one valid record per memory slot ----------------
def test_unique_index_rejects_a_second_valid_record_for_a_slot(db_factory):
    db = db_factory()
    ins = "INSERT INTO op_memory VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,'valid',NULL,?)"
    db.execute(ins, ("m1", "prospect", "p1", "authority", "s", '"a"', "x", "inference", "t", "t", 1, "u"))
    with pytest.raises(db.IntegrityError):
        db.execute(ins, ("m2", "prospect", "p1", "authority", "s", '"b"', "x", "inference", "t", "t", 2, "u"))
    db.execute("UPDATE op_memory SET validity='superseded' WHERE memory_id='m1'")
    db.execute(ins, ("m2", "prospect", "p1", "authority", "s", '"b"', "x", "inference", "t", "t", 2, "u"))     # allowed once the first is no longer valid


def test_memory_write_still_supersedes_and_keeps_history(db_factory):
    s = build(db_factory())
    a = s.mem.write("prospect", "p1", "authority", {"v": 1}, "x", "inference", slot="s")
    b = s.mem.write("prospect", "p1", "authority", {"v": 2}, "x", "inference", slot="s")
    assert a != b and [r["content"] for r in s.mem.read("prospect", "p1", ["authority"])] == [{"v": 2}]
    assert [h["validity"] for h in s.mem.history("prospect", "p1", "authority")] == ["superseded", "valid"]
    assert s.mem.write("prospect", "p1", "authority", {"v": 2}, "x", "inference", slot="s") == b      # same fact: no new version


def test_concurrent_writes_to_one_slot_from_two_connections_leave_one_valid_record(pg_schema):
    sch = pg_schema()
    s1 = build(PgDb(PG_DSN, sch)); s2 = build(PgDb(PG_DSN, sch), seed=False)
    for i in range(25):
        slot = f"slot{i}"
        res = race([lambda: s1.mem.write("prospect", "m1", "authority", {"v": 1}, "x", "inference", slot=slot),
                    lambda: s2.mem.write("prospect", "m1", "authority", {"v": 2}, "x", "inference", slot=slot)])
        assert not any(isinstance(r, Exception) for r in res), res
        assert s1.db.one("SELECT COUNT(*) FROM op_memory WHERE entity_id='m1' AND slot=? AND validity='valid'", (slot,))[0] == 1


def test_upgrade_with_existing_duplicate_valid_records_keeps_the_newest(tmp_path, monkeypatch):
    """Migration 005 must succeed on data written by the old code, which could contain two valid records for one slot."""
    monkeypatch.setattr(D, "MIGRATIONS", old_migrations(tmp_path))
    path = str(tmp_path / "old.db")
    old = OpDb(path)
    ins = "INSERT INTO op_memory VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,'valid',NULL,?)"
    old.execute(ins, ("m1", "prospect", "p1", "authority", "s", '"old"', "x", "inference", "2026-01-01", "2026-01-01", 1, "u"))
    old.execute(ins, ("m2", "prospect", "p1", "authority", "s", '"new"', "x", "inference", "2026-01-02", "2026-01-02", 1, "u"))
    old.conn.close()
    monkeypatch.undo()
    up = OpDb(path)
    assert [r[0] for r in up.all("SELECT memory_id FROM op_memory WHERE validity='valid'")] == ["m2"]
    assert up.one("SELECT validity FROM op_memory WHERE memory_id='m1'")[0] == "superseded"


def test_upgrade_with_duplicates_on_postgresql(pg_schema, tmp_path, monkeypatch):
    sch = pg_schema()
    monkeypatch.setattr(D, "MIGRATIONS", old_migrations(tmp_path))
    old = PgDb(PG_DSN, sch)
    ins = "INSERT INTO op_memory VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,'valid',NULL,?)"
    old.execute(ins, ("m1", "prospect", "p1", "authority", "s", '"old"', "x", "inference", "2026-01-01", "2026-01-01", 1, "u"))
    old.execute(ins, ("m2", "prospect", "p1", "authority", "s", '"new"', "x", "inference", "2026-01-02", "2026-01-02", 1, "u"))
    monkeypatch.undo()
    up = PgDb(PG_DSN, sch)
    assert [r[0] for r in up.all("SELECT memory_id FROM op_memory WHERE validity='valid'")] == ["m2"]
    assert up.one("SELECT COUNT(*) FROM op_schema_version")[0] == len(list(D.MIGRATIONS.glob("*.sql")))


# ---------------- gap 3: atomic migrations, no start-up race ----------------
def _bad_dir(tmp_path):
    d = tmp_path / "bad"; d.mkdir()
    for f in D.MIGRATIONS.glob("*.sql"):
        (d / f.name).write_text(f.read_text())
    (d / "099_bad.sql").write_text("CREATE TABLE op_x1 (a TEXT PRIMARY KEY);\nALTER TABLE op_x1 ADD COLUMN b TEXT;\nALTER TABLE op_missing ADD COLUMN z TEXT;\n")
    return d


def test_failed_migration_leaves_nothing_behind_sqlite(tmp_path, monkeypatch):
    monkeypatch.setattr(D, "MIGRATIONS", _bad_dir(tmp_path))
    path = str(tmp_path / "m.db")
    with pytest.raises(Exception):
        OpDb(path)
    import sqlite3
    c = sqlite3.connect(path)
    assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='op_x1'").fetchone()
    assert not c.execute("SELECT 1 FROM op_schema_version WHERE name='099_bad.sql'").fetchone()
    monkeypatch.undo()
    assert OpDb(path).has_table("op_replies")          # the good migrations still apply on the next start


def test_failed_migration_leaves_nothing_behind_postgresql(pg_schema, tmp_path, monkeypatch):
    import psycopg
    sch = pg_schema()
    monkeypatch.setattr(D, "MIGRATIONS", _bad_dir(tmp_path))
    with pytest.raises(Exception):
        PgDb(PG_DSN, sch)
    with psycopg.connect(PG_DSN, autocommit=True) as c:
        assert not c.execute("select 1 from information_schema.tables where table_schema=%s and table_name='op_x1'", (sch,)).fetchone()
        assert not c.execute(f'select 1 from "{sch}".op_schema_version where name=%s', ("099_bad.sql",)).fetchone()
    monkeypatch.undo()
    assert PgDb(PG_DSN, sch).has_table("op_replies")


def test_concurrent_first_start_of_several_replicas_all_succeed(pg_schema):
    sch = pg_schema(); out = []
    res = race([lambda: PgDb(PG_DSN, sch) for _ in range(5)])
    assert not any(isinstance(r, Exception) for r in res), res
    assert res[0].one("SELECT COUNT(*) FROM op_schema_version")[0] == len(list(D.MIGRATIONS.glob("*.sql")))


def test_upgrade_from_an_older_schema_keeps_data_postgresql(pg_schema, tmp_path, monkeypatch):
    sch = pg_schema()
    monkeypatch.setattr(D, "MIGRATIONS", old_migrations(tmp_path, "004"))
    old = PgDb(PG_DSN, sch)
    old.execute("INSERT INTO op_audit (kind,ref,detail,created_at) VALUES ('k','r','kept','t')")
    assert not old.has_table("op_replies")
    monkeypatch.undo()
    up = PgDb(PG_DSN, sch)
    assert up.has_table("op_replies") and up.one("SELECT detail FROM op_audit")[0] == "kept"


# ---------------- gap 2: reconnect after a dropped connection ----------------
def _terminate(sch):
    import psycopg
    with psycopg.connect(PG_DSN, autocommit=True) as c:
        c.execute("select pg_terminate_backend(pid) from pg_stat_activity where pid<>pg_backend_pid() and datname=current_database() and "
                  "application_name='' and query not like '%pg_terminate_backend%' and usename=current_user")


def test_reads_recover_transparently_after_the_connection_is_killed(pg_schema):
    db = PgDb(PG_DSN, pg_schema()); db.RECONNECT_BACKOFF_S = 0
    db.execute("INSERT INTO op_audit (kind,ref,detail,created_at) VALUES ('a','r','before','t')")
    _terminate(db.schema)
    assert db.one("SELECT COUNT(*) FROM op_audit")[0] == 1            # reconnected, data intact


def test_a_write_on_a_dead_connection_raises_then_the_next_call_works(pg_schema):
    """A write that hit a broken connection has an unknown outcome, so it is NOT silently repeated."""
    import psycopg
    db = PgDb(PG_DSN, pg_schema()); db.RECONNECT_BACKOFF_S = 0
    _terminate(db.schema)
    with pytest.raises(psycopg.OperationalError):
        db.execute("INSERT INTO op_audit (kind,ref,detail,created_at) VALUES ('a','r','w','t')")
    db.execute("INSERT INTO op_audit (kind,ref,detail,created_at) VALUES ('a','r','w2','t')")
    assert [r[0] for r in db.all("SELECT detail FROM op_audit ORDER BY id")] == ["w2"]


def test_readiness_recovers_after_a_database_connection_drop(pg_schema):
    from fastapi.testclient import TestClient
    from operator_agent.api.app import Settings, create_app
    db = PgDb(PG_DSN, pg_schema()); db.RECONNECT_BACKOFF_S = 0
    with TestClient(create_app(Settings(admin_token="t"), db=db)) as c:
        assert c.get("/readyz").status_code == 200
        _terminate(db.schema)
        assert c.get("/readyz").status_code == 200


def test_statement_timeout_is_configured(pg_schema):
    db = PgDb(PG_DSN, pg_schema(), statement_timeout_ms=1500)
    assert db.one("SHOW statement_timeout")[0] == "1500ms"
    import psycopg
    with pytest.raises(psycopg.errors.QueryCanceled):
        db.one("SELECT pg_sleep(5)")


# ---------------- gap 4: connection settings with awkward passwords ----------------
AWKWARD = "p@ss/w0rd: 'q' \"d\" #%&=+ \\x"


def test_pg_settings_from_separate_fields_round_trip_any_password(monkeypatch):
    from psycopg.conninfo import conninfo_to_dict
    from operator_agent.api.app import Settings
    for k, v in {"OPERATOR_PG_HOST": "db.internal", "OPERATOR_PG_PORT": "5433", "OPERATOR_PG_USER": "op", "OPERATOR_PG_PASSWORD": AWKWARD, "OPERATOR_PG_DBNAME": "ops"}.items():
        monkeypatch.setenv(k, v)
    s = Settings.from_env()
    d = conninfo_to_dict(s.db)
    assert (d["host"], d["port"], d["user"], d["dbname"], d["password"]) == ("db.internal", "5433", "op", "ops", AWKWARD) and s.is_postgres


def test_settings_repr_never_shows_password_or_token(monkeypatch):
    from operator_agent.api.app import Settings
    monkeypatch.setenv("OPERATOR_PG_HOST", "h"); monkeypatch.setenv("OPERATOR_PG_PASSWORD", "hunter2-secret"); monkeypatch.setenv("OPERATOR_ADMIN_TOKEN", "tok-secret")
    r = repr(Settings.from_env())
    assert "hunter2" not in r and "tok-secret" not in r


def test_sqlite_path_and_url_are_still_recognised():
    from operator_agent.api.app import Settings
    assert not Settings(db="operator.db").is_postgres and Settings(db="postgresql://u:p@h/d").is_postgres


def test_service_connects_to_postgresql_with_an_awkward_password_via_conninfo(pg_schema):
    """libpq key/value strings carry any password; connect with one (the server user has none, so only the quoting/parsing path is exercised)."""
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    base = conninfo_to_dict(PG_DSN)
    dsn = make_conninfo(host=base["host"], port=base.get("port"), user=base["user"], password=base.get("password") or "x", dbname=base["dbname"])
    db = PgDb(dsn, pg_schema())
    assert db.one("SELECT 1")[0] == 1


def test_compose_has_restart_policies_no_literal_secrets_and_separate_pg_fields():
    txt = (ROOT / "docker-compose.yml").read_text()
    assert txt.count("restart: unless-stopped") == 2
    assert "OPERATOR_PG_PASSWORD: ${POSTGRES_PASSWORD}" in txt and "postgresql://operator:" not in txt
    assert "${POSTGRES_PASSWORD:?" in txt and "${OPERATOR_ADMIN_TOKEN:?" in txt and "volumes:" in txt and "pgdata" in txt


# ---------------- concurrency across connections (PostgreSQL) ----------------
def two_systems(pg_schema):
    from operator_agent.evals.cases import new_system
    sch = pg_schema()
    s1 = new_system(db=PgDb(PG_DSN, sch)); s2 = build(PgDb(PG_DSN, sch), now=s1.clock, seed=False); s2.clock = s1.clock
    return s1, s2


def test_an_approval_can_be_consumed_only_once_across_connections(pg_schema):
    from operator_agent.evals.cases import H
    from operator_agent.policy.engine import Action
    from operator_agent.services.owner import OwnerConsole
    s1, s2 = two_systems(pg_schema)
    for i in range(15):
        act = Action("offer_discount", "agent-sales", {"product_id": H, "prospect_id": f"a{i}", "discount_pct": 5})
        aid = s1.policy.request_approval(act); OwnerConsole(s1.policy, s1.bus).decide(aid, True)
        a2 = Action("offer_discount", "agent-sales", {"product_id": H, "prospect_id": f"a{i}", "discount_pct": 5}, approval_id=aid)
        res = race([lambda: s1.policy.evaluate(a2, consume_approval=True).outcome, lambda: s2.policy.evaluate(a2, consume_approval=True).outcome])
        assert sorted(res) == ["ALLOW_NOTIFY", "DENY"], res


def test_events_are_claimed_by_exactly_one_worker(pg_schema):
    s1, s2 = two_systems(pg_schema)
    for i in range(120):
        s1.bus.publish("heartbeat", {"n": i}, f"ev-{i}")
    got = [[], []]

    def claim(k):
        while True:
            e = (s1 if k == 0 else s2).bus.claim_due(10)
            if not e:
                break
            got[k] += [x["event_id"] for x in e]
    race([lambda: claim(0), lambda: claim(1)])
    ids = got[0] + got[1]
    assert len(ids) == len(set(ids)) and {f"ev-{i}" for i in range(120)} <= set(ids)


def test_the_same_message_sent_from_two_connections_is_stored_once(pg_schema):
    from operator_agent.evals.cases import seed_prospect
    s1, s2 = two_systems(pg_schema); seed_prospect(s1)
    res = race([lambda: s1.messenger.send("p1", "tpl-reply-v1", "Hello there", None), lambda: s2.messenger.send("p1", "tpl-reply-v1", "Hello there", None)])
    assert not any(isinstance(r, Exception) for r in res), res
    assert s1.db.one("SELECT COUNT(*) FROM op_messages WHERE prospect_id='p1'")[0] == 1


def test_one_slot_cannot_be_booked_twice_across_connections(pg_schema):
    s1, s2 = two_systems(pg_schema)
    for pid, mid in (("q1", "m-a"), ("q2", "m-b")):
        s1.db.execute("INSERT INTO op_meetings (meeting_id,prospect_id,slot_start,status,created_at,updated_at) VALUES (?,?,?,?,?,?)", (mid, pid, "2026-02-02T10:00:00+00:00", "proposed", "t", "t"))
    book = lambda s, m: (lambda: s.db.execute("UPDATE op_meetings SET status='booked' WHERE meeting_id=?", (m,)))
    res = race([book(s1, "m-a"), book(s2, "m-b")])
    assert sum(isinstance(r, Exception) for r in res) == 1
    assert s1.db.one("SELECT COUNT(*) FROM op_meetings WHERE status='booked'")[0] == 1


def test_concurrent_registry_publish_yields_distinct_versions(pg_schema):
    s1, s2 = two_systems(pg_schema)
    own = load("owner.json")
    res = race([lambda: s1.reg.publish("owner", {**own, "identity": "A"}, "t1"), lambda: s2.reg.publish("owner", {**own, "identity": "B"}, "t2")])
    assert not any(isinstance(r, Exception) for r in res), res
    assert [r[0] for r in s1.db.all("SELECT version FROM op_registry WHERE kind='owner' ORDER BY version")] == [1, 2, 3]


def test_many_threads_on_one_connection_lose_no_writes(db_factory):
    s = build(db_factory())
    race([lambda i=i: [s.mem.write("prospect", "t1", "note", {"i": i, "j": j}, "x", "inference", slot=f"s{i}-{j}") for j in range(8)] for i in range(8)])
    assert s.db.one("SELECT COUNT(*) FROM op_memory WHERE entity_id='t1' AND validity='valid'")[0] == 64


# ---------------- persistence and recovery on both backends ----------------
def test_state_survives_reopening_the_database(db_factory):
    s = build(db_factory())
    s.mem.write("prospect", "p1", "authority", {"status": "confirmed"}, "x", "customer_provided", slot="buying_authority")
    s.policy.set_kill(True, "persistence check")
    s.sched.heartbeat("hb-1")
    n = s.db.one("SELECT COUNT(*) FROM op_memory")[0]
    s2 = build(db_factory(), seed=False)                      # a process restart: same storage, new handle
    assert s2.mem.read("prospect", "p1", ["authority"])[0]["content"]["status"] == "confirmed"
    assert s2.policy.kill_engaged() and s2.db.one("SELECT COUNT(*) FROM op_memory")[0] == n
    assert s2.db.one("SELECT COUNT(*) FROM op_registry")[0] == s.db.one("SELECT COUNT(*) FROM op_registry")[0]       # nothing re-seeded


# ---------------- gap 5: business and operational memory are scoped records with provenance ----------------
def test_business_memory_holds_registry_facts_with_provenance_and_tracks_a_price_change(db_factory):
    s = build(db_factory()); oid = s.owner.owner_id
    s.sched.heartbeat("hb-1")
    price = next(r for r in s.mem.read("business", oid, ["pricing"]) if r["slot"] == "prod-delivery-harness")
    assert price["content"]["approved_prices"][0]["amount_cents"] == 250000 and price["provenance"] == "known_fact" and price["source"].startswith("registry:product:prod-delivery-harness@v")
    assert {r["kind"] for r in s.mem.read("business", oid)} >= {"goal", "rule", "pricing", "claim", "feedback", "performance"}
    claim = next(r for r in s.mem.read("business", oid, ["claim"]) if r["slot"] == "prod-delivery-harness")
    assert all(c["evidence"] for c in claim["content"]["claims"])
    changed = {**load("product_delivery_harness.json")}
    changed["approved_prices"] = [{**changed["approved_prices"][0], "amount_cents": 275000}]
    s.reg.publish("product", changed, "owner")
    s.products = {**s.products, "prod-delivery-harness": s.reg.get("product", "prod-delivery-harness")}
    s.memsync.products = s.products
    s.sched.heartbeat("hb-2")
    now = next(r for r in s.mem.read("business", oid, ["pricing"]) if r["slot"] == "prod-delivery-harness")
    assert now["content"]["approved_prices"][0]["amount_cents"] == 275000 and now["version"] == price["version"] + 1
    assert [h["validity"] for h in s.mem.history("business", oid, "pricing") if h["slot"] == "prod-delivery-harness"] == ["superseded", "valid"]


def test_operational_memory_records_execution_failures_and_is_idempotent(db_factory):
    from operator_agent.evals.cases import customer_says, new_system, seed_prospect
    s = new_system(db=db_factory()); seed_prospect(s)
    customer_says(s, "How much does the pilot cost?")
    s.sched.heartbeat("hb-1")
    recs = {(r["kind"], r["slot"]): r for r in s.mem.read("operational", "operator")}
    assert recs[("agent_execution", "agent-conversation")]["content"]["model_calls"] >= 1
    assert recs[("agent_execution", "agent-conversation")]["provenance"] == "verified_evidence"
    assert any(x["action"] == "quote_price" for x in recs[("tool_usage", "tools")]["content"])
    before = s.db.one("SELECT COUNT(*) FROM op_memory")[0]
    s.memsync.run(); s.memsync.run()
    assert s.db.one("SELECT COUNT(*) FROM op_memory")[0] == before          # unchanged facts create no new versions


def test_memory_scope_permissions_still_apply_to_agents(db_factory):
    from operator_agent.memory.manager import MemoryAccessError
    s = build(db_factory())
    with pytest.raises(MemoryAccessError):
        s.mem.write("business", s.owner.owner_id, "goal", {"x": 1}, "agent", "inference", s.agents["agent-research"], slot="goals")      # research may only READ business memory


# ---------------- gap 6: backup and restore ----------------
def test_sqlite_backup_restore_round_trip_and_verify(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("operator_backup", ROOT / "scripts" / "operator_backup.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    live = tmp_path / "live.db"
    s = build(OpDb(str(live)))
    s.mem.write("prospect", "p1", "authority", {"status": "confirmed"}, "x", "customer_provided", slot="buying_authority")
    s.sched.heartbeat("hb-1")
    dump = tmp_path / "backup.db"
    m.backup_sqlite(str(live), str(dump))
    s.db.conn.close(); live.unlink()
    for ext in ("-wal", "-shm"):
        (tmp_path / f"live.db{ext}").unlink(missing_ok=True)
    m.restore_sqlite(str(dump), str(live))
    rep = m.verify(OpDb(str(live)))
    assert rep["ok"] and rep["migrations"] == len(list(D.MIGRATIONS.glob("*.sql"))) and rep["duplicate_valid_memory_slots"] == 0
    assert build(OpDb(str(live)), seed=False).mem.read("prospect", "p1", ["authority"])[0]["content"]["status"] == "confirmed"
    with pytest.raises(FileExistsError):
        m.restore_sqlite(str(dump), str(live))                   # never overwrite a live database silently


def test_backup_restore_document_exists_and_names_the_verified_commands():
    t = (ROOT / "docs" / "week3" / "BACKUP_RESTORE.md").read_text()
    for needle in ("pg_dump", "pg_restore", "operator_backup.py", "verify"):
        assert needle in t


# ================= review corrections =================
def _unique_violation(db):
    if db.backend == "postgresql":
        import psycopg
        return psycopg.errors.UniqueViolation("duplicate key value violates unique constraint (simulated)")
    import sqlite3
    return sqlite3.IntegrityError("UNIQUE constraint failed: op_memory.scope, op_memory.entity_id (simulated)")


def _check_violation(db):
    if db.backend == "postgresql":
        import psycopg
        return psycopg.errors.CheckViolation("new row violates check constraint (simulated)")
    import sqlite3
    return sqlite3.IntegrityError("CHECK constraint failed: scope IN (...) (simulated)")


def _count_inserts(db, raise_for):
    """Wrap db.execute: count INSERTs into op_memory and raise exceptions produced by raise_for(attempt_number) (or None to let it through)."""
    real, state = db.execute, {"n": 0}

    def wrapped(sql, params=()):
        if sql.lstrip().upper().startswith("INSERT INTO OP_MEMORY"):
            state["n"] += 1
            exc = raise_for(state["n"])
            if exc:
                raise exc
        return real(sql, params)
    db.execute = wrapped
    return state


def test_invalid_scope_raises_the_original_database_error_and_is_not_retried(db_factory):
    s = build(db_factory())
    state = _count_inserts(s.db, lambda n: None)
    with pytest.raises(s.db.IntegrityError) as ei:
        s.mem.write("bogus_scope", "p1", "k", {"a": 1}, "x", "inference", slot="s")
    assert not s.db.is_unique_violation(ei.value) and "heavy write contention" not in str(ei.value)
    assert "check" in str(ei.value).lower()
    assert state["n"] == 1                                      # one attempt: a permanent error is not retried


def test_permanent_integrity_errors_are_never_reported_as_contention(db_factory):
    s = build(db_factory())
    state = _count_inserts(s.db, lambda n: _check_violation(s.db))
    with pytest.raises(s.db.IntegrityError):
        s.mem.write("prospect", "p1", "k", {"a": 1}, "x", "inference", slot="s")
    assert state["n"] == 1


def test_genuine_contention_is_retried_a_bounded_number_of_times_then_reported(db_factory):
    from operator_agent.memory.manager import MAX_WRITE_ATTEMPTS
    s = build(db_factory())
    state = _count_inserts(s.db, lambda n: _unique_violation(s.db))
    with pytest.raises(RuntimeError, match="heavy write contention"):
        s.mem.write("prospect", "p1", "k", {"a": 1}, "x", "inference", slot="s")
    assert state["n"] == MAX_WRITE_ATTEMPTS


def test_transient_unique_conflicts_resolve_on_retry(db_factory):
    s = build(db_factory())
    state = _count_inserts(s.db, lambda n: _unique_violation(s.db) if n <= 2 else None)
    mid = s.mem.write("prospect", "p1", "k", {"a": 1}, "x", "inference", slot="s")
    assert state["n"] == 3 and s.db.one("SELECT COUNT(*) FROM op_memory WHERE slot='s' AND validity='valid'")[0] == 1
    assert s.mem.read("prospect", "p1", ["k"])[0]["memory_id"] == mid


def test_registry_publish_retries_unique_conflicts_but_not_permanent_errors(db_factory):
    s = build(db_factory())
    own = load("owner.json")
    real, n = s.db.execute, {"i": 0}

    def flaky(sql, params=()):
        if sql.lstrip().upper().startswith("INSERT INTO OP_REGISTRY"):
            n["i"] += 1
            if n["i"] == 1:
                raise _unique_violation(s.db)
        return real(sql, params)
    s.db.execute = flaky
    _, v = s.reg.publish("owner", {**own, "identity": "retry"}, "t")
    assert n["i"] == 2 and v == 2
    n["i"] = 0

    def permanent(sql, params=()):
        if sql.lstrip().upper().startswith("INSERT INTO OP_REGISTRY"):
            n["i"] += 1
            raise _check_violation(s.db)
        return real(sql, params)
    s.db.execute = permanent
    with pytest.raises(s.db.IntegrityError):
        s.reg.publish("owner", {**own, "identity": "perm"}, "t")
    assert n["i"] == 1


# ---------------- heartbeat resilience ----------------
def _due_followup_system(db_factory):
    from datetime import timedelta
    from operator_agent.evals.cases import new_system, seed_prospect
    s = new_system(db=db_factory()); seed_prospect(s)
    s.db.execute("INSERT INTO op_messages (message_id,prospect_id,thread_id,template_id,body,status,idempotency_key,sent_at) VALUES ('m0','p1','t','tpl-intro-v1','hi','sent','k0',?)", (s.clock().isoformat(),))
    s.clock.t += timedelta(days=4)
    return s


def test_heartbeat_continues_when_memory_sync_fails_and_records_it(db_factory):
    s = _due_followup_system(db_factory)

    def boom():
        raise RuntimeError("derived-memory failure (simulated)")
    s.memsync.run = boom
    out = s.sched.heartbeat("hb-fail")
    assert out["followups_emitted"] == 1 and any("memory sync failed" in r for r in out["risks"])          # follow-ups and risk checks still ran
    assert s.db.one("SELECT 1 FROM op_events WHERE event_id='followup:p1:1'")                              # the follow-up event exists
    assert s.db.one("SELECT 1 FROM op_events WHERE event_id='hb-fail' AND kind='heartbeat'")               # the heartbeat itself completed
    tr = s.db.one("SELECT agent_id, error, reason FROM op_traces WHERE event='memory_sync_failed'")
    assert tr and tr[0] == "memory-sync" and "derived-memory failure" in tr[1]                              # operational trace
    assert s.db.one("SELECT COUNT(*) FROM op_audit WHERE kind='memory_sync_failed' AND ref='hb-fail'")[0] == 1


def test_heartbeat_survives_even_if_the_failure_cannot_be_recorded(db_factory):
    s = _due_followup_system(db_factory)
    s.memsync.run = lambda: (_ for _ in ()).throw(RuntimeError("sync down"))
    s.orch.ex.traces.record = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("trace store down"))
    out = s.sched.heartbeat("hb-fail2")
    assert out["followups_emitted"] == 1 and s.db.one("SELECT 1 FROM op_events WHERE event_id='hb-fail2'")


def test_memory_sync_recovers_on_the_next_heartbeat(db_factory):
    s = _due_followup_system(db_factory)
    real = s.memsync.run
    s.memsync.run = lambda: (_ for _ in ()).throw(RuntimeError("once"))
    s.sched.heartbeat("hb-1")
    s.memsync.run = real
    out = s.sched.heartbeat("hb-2")
    assert not any("memory sync failed" in r for r in out["risks"])
    assert s.mem.read("business", s.owner.owner_id, ["pricing"])                                           # derived records now exist


# ---------------- migration lock is bounded ----------------
def test_migration_lock_wait_is_bounded_and_recovers_when_released(pg_schema):
    import time
    import psycopg
    sch = pg_schema()
    holder = psycopg.connect(PG_DSN, autocommit=True)
    holder.execute("SELECT pg_advisory_lock(hashtext(%s))", (f"operator-migrate:{sch}",))
    t0 = time.monotonic()
    with pytest.raises(RuntimeError, match="migration lock"):
        PgDb(PG_DSN, sch, migration_lock_timeout_s=1)
    assert time.monotonic() - t0 < 8
    holder.close()                                              # a crashed or finished holder releases the lock with its session
    assert PgDb(PG_DSN, sch, migration_lock_timeout_s=1).has_table("op_replies")


# ---------------- migration rollback procedure (documented SQL is executed) ----------------
def _documented_rollback_sql():
    t = (ROOT / "docs" / "week3" / "BACKUP_RESTORE.md").read_text(encoding="utf-8")
    block = t.split("```sql", 1)[1].split("```", 1)[0]
    stmts = [x.strip().rstrip(";") for x in block.split(";") if x.strip()]
    assert len(stmts) == 2 and stmts[0].startswith("DROP INDEX") and stmts[1].startswith("DELETE FROM op_schema_version")
    return stmts


def test_documented_rollback_of_migration_005_works_and_old_write_order_needs_it(db_factory):
    ins = "INSERT INTO op_memory VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,'valid',NULL,?)"
    row = lambda mid, v, ver: (mid, "prospect", "p1", "authority", "s", json.dumps({"v": v}), "x", "inference", "t", "t", ver, "u")
    db = db_factory()
    assert db.one("SELECT COUNT(*) FROM op_schema_version WHERE name='005_memory_one_valid_per_slot.sql'")[0] == 1
    # OLD application write order: insert the new valid record first, then supersede the old one
    db.execute(ins, row("m1", 1, 1))                                                    # a first write works against schema 005
    with pytest.raises(db.IntegrityError) as ei:
        db.execute(ins, row("m2", 2, 2))                                                # an update does not
    assert db.is_unique_violation(ei.value)
    for stmt in _documented_rollback_sql():
        db.execute(stmt)
    assert db.one("SELECT COUNT(*) FROM op_schema_version WHERE name='005_memory_one_valid_per_slot.sql'")[0] == 0
    db.execute(ins, row("m2", 2, 2))                                                    # the old write order works again
    db.execute("UPDATE op_memory SET validity='superseded', superseded_by='m2' WHERE memory_id='m1'")
    up = db_factory()                                                                   # roll forward again: 005 is re-applied cleanly
    assert up.one("SELECT COUNT(*) FROM op_schema_version WHERE name='005_memory_one_valid_per_slot.sql'")[0] == 1
    with pytest.raises(up.IntegrityError):
        up.execute(ins, row("m3", 3, 3))


def test_rollback_roll_forward_with_duplicates_created_by_old_code(db_factory):
    ins = "INSERT INTO op_memory VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,'valid',NULL,?)"
    db = db_factory()
    for stmt in _documented_rollback_sql():
        db.execute(stmt)
    db.execute(ins, ("m1", "prospect", "p1", "authority", "s", '"a"', "x", "inference", "2026-01-01", "2026-01-01", 1, "u"))
    db.execute(ins, ("m2", "prospect", "p1", "authority", "s", '"b"', "x", "inference", "2026-01-02", "2026-01-02", 1, "u"))     # what the old code could produce in a race
    up = db_factory()
    assert [r[0] for r in up.all("SELECT memory_id FROM op_memory WHERE validity='valid'")] == ["m2"]


def test_compose_password_escaping_is_documented():
    for f in ("docker-compose.yml", ".env.example", "docs/week3/BACKUP_RESTORE.md"):
        assert "$$" in (ROOT / f).read_text(encoding="utf-8"), f


# ---------------- snapshot manifests: exact bytes ----------------
def test_manifest_verifier_is_strict_about_bytes_and_explains_crlf(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("verify_manifest", ROOT / "scripts" / "verify_manifest.py")
    vm = importlib.util.module_from_spec(spec); spec.loader.exec_module(vm)
    import hashlib
    wk = tmp_path / "week_1"; wk.mkdir()
    body = b'{\n "a": 1\n}'
    (wk / "x.json").write_bytes(body)
    (wk / "MANIFEST.json").write_bytes(json.dumps({"files": {"x.json": {"sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)}}}).encode())
    assert vm.verify(tmp_path) == []
    (wk / "x.json").write_bytes(body.replace(b"\n", b"\r\n"))                            # same text, different bytes: must NOT pass
    problems = vm.verify(tmp_path)
    assert len(problems) == 1 and "CRLF" in problems[0]
    (wk / "x.json").write_bytes(body.replace(b"1", b"2"))                                # tampered content
    assert vm.verify(tmp_path) and "CRLF" not in vm.verify(tmp_path)[0]


def test_simulation_snapshots_are_written_as_exact_lf_bytes_and_verify(tmp_path):
    import importlib.util
    from operator_agent.simulation.four_week import run
    spec = importlib.util.spec_from_file_location("verify_manifest", ROOT / "scripts" / "verify_manifest.py")
    vm = importlib.util.module_from_spec(spec); spec.loader.exec_module(vm)
    run(out_root=tmp_path, write_outputs=True)
    files = list((tmp_path / "memory").glob("week_*/*.json"))
    assert len(files) == 20 and all(b"\r\n" not in f.read_bytes() for f in files)
    assert vm.verify(tmp_path / "memory") == []


def test_committed_snapshots_match_their_manifests():
    import importlib.util
    spec = importlib.util.spec_from_file_location("verify_manifest", ROOT / "scripts" / "verify_manifest.py")
    vm = importlib.util.module_from_spec(spec); spec.loader.exec_module(vm)
    assert vm.verify(ROOT / "memory") == []


def test_gitattributes_protects_snapshot_bytes():
    t = (ROOT / ".gitattributes").read_text()
    assert "memory/**/*.json -text" in t
