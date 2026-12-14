import csv, json, subprocess, time, hashlib, hmac
from pathlib import Path
from fastapi.testclient import TestClient
from harness.config import Config
from harness.db import Db
from harness.evidence import generate, validate
from harness.main import create_app
from harness.routing import Router
from test_pipeline import mkpipe, mkorder, FakeWorld, FakeAgent

S = "sekret"; CFG = Config("", "", "", 0.0, "", "./workdir", 8080, S)
def post(c, body):
    raw = json.dumps(body).encode(); ts = int(time.time())
    sig = hmac.new(S.encode(), f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
    return c.post("/deliver", content=raw, headers={"Authorization": f"Bearer {S}", "X-SimHours-Signature": f"t={ts},v1={sig}"}).json()

def world(tmp_path):
    p, db, reg = mkpipe(tmp_path)
    mkorder(db, "o1"); p.run_order("o1")
    mkorder(db, "o2", "change", product_id="prod-o1", brief="holiday"); p.run_order("o2")
    app = create_app(CFG, db, registry=reg); c = TestClient(app)
    for rid in ("r1", "r2", "r1"):                      # r1 duplicated
        post(c, {"product_id": "prod-o1", "request_id": rid, "run_id": "run-7", "payload": {}})
    post(c, {"product_id": "ghost", "request_id": "g1", "run_id": "run-7"})
    r = Router(); r.change_route(3, "mid", "cheap failed twice", -0.01, 4.0, "none seen"); r.persist(db); r.persist(db)
    return p, db

def test_documents_generated_from_records(tmp_path):
    p, db = world(tmp_path); out = tmp_path / "out"
    issues = generate(db, p.workdir, str(out))
    assert issues == []
    rel = (out / "RELEASES.md").read_text()
    for v in ("v1", "v2"):
        sha = db.conn.execute("SELECT commit_sha FROM releases WHERE version=?", (v,)).fetchone()[0]
        assert sha in rel
    head = subprocess.run(["git", "rev-parse", "main"], cwd=p.git_remote, capture_output=True, text=True).stdout.strip()
    assert head in rel and "run-1" in rel and "conversations/o1.json" in rel and "| yes |" in rel   # change reported live
    res = (out / "RESULTS.md").read_text()
    total = db.conn.execute("SELECT SUM(cost_usd) FROM stage_ledger").fetchone()[0]
    assert f"{total:.6f}" in res and "ANALYSE" in res and "VERIFY" in res
    assert "cheap failed twice" in res and "-0.01" in res and "4.0" in res
    assert "Cost per accepted change" in res and "Accepted change orders | 1" in res

def test_cost_per_accepted_change_matches_ledger(tmp_path):
    p, db = world(tmp_path); out = tmp_path / "o"; generate(db, p.workdir, str(out))
    c2 = db.conn.execute("SELECT SUM(cost_usd) FROM stage_ledger WHERE order_id='o2'").fetchone()[0]
    assert f"{c2:.6f}" in (out / "RESULTS.md").read_text()

def test_deliveries_csv_one_row_per_event_with_version(tmp_path):
    p, db = world(tmp_path); out = tmp_path / "o"; generate(db, p.workdir, str(out))
    rows = list(csv.DictReader(open(out / "deliveries" / "run-7.csv")))
    assert [r["request_id"] for r in rows] == ["r1", "r2", "r1", "g1"]
    assert [r["replayed"] for r in rows] == ["0", "0", "1", "0"]
    assert rows[0]["serving_version"] == "v2" and rows[0]["status"] == "handled" and rows[3]["status"] == "rejected" and rows[3]["serving_version"] == ""
    assert rows[0]["time_utc"].endswith("+00:00")
    assert "run-7" in (out / "deliveries" / "INDEX.md").read_text()

def test_validation_detects_tampering(tmp_path):
    p, db = world(tmp_path)
    assert validate(db, p.workdir) == []
    db.conn.execute("UPDATE releases SET commit_sha='deadbeef' WHERE version='v1'")
    assert any("no matching RELEASE ledger" in i for i in validate(db, p.workdir))
    db.conn.execute("UPDATE releases SET commit_sha=(SELECT commit_sha FROM stage_ledger WHERE stage='RELEASE' AND outcome='live' LIMIT 1) WHERE version='v1'")
    f = Path(p.workdir, "ledger", "prod-o1.jsonl"); f.write_text(f.read_text().replace('"cost_usd": 0.01', '"cost_usd": 0.02', 1))
    assert any("file total" in i for i in validate(db, p.workdir))
    f2 = Path(p.workdir, "conversations", "o1.json"); f2.unlink()
    assert any("no conversation file" in i for i in validate(db, p.workdir))

def test_budget_check(tmp_path):
    p, db = world(tmp_path); assert any("exceeds budget" in i for i in validate(db, p.workdir, budget=0.001))

def test_empty_database_states_nothing_recorded(tmp_path):
    out = tmp_path / "o"; issues = generate(Db(), str(tmp_path / "wd"), str(out))
    assert issues == [] and "_none recorded_" in (out / "RELEASES.md").read_text()
    assert "No change order has reached live" in (out / "RESULTS.md").read_text()
    assert "n/a" in (out / "RESULTS.md").read_text()
