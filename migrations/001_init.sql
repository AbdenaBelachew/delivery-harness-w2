-- Skeleton schema (UTC ISO-8601 timestamps). Extend per DEVELOPMENT_PLAN.md phase 2.
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS orders (order_id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL
  CHECK (state IN ('queued','discovering','building','testing','deploying','live','failed')),
  payload TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS molds (product_id TEXT NOT NULL, version INTEGER NOT NULL, body TEXT NOT NULL,
  created_at TEXT NOT NULL, PRIMARY KEY (product_id, version));
CREATE TABLE IF NOT EXISTS stage_ledger (id INTEGER PRIMARY KEY, product_id TEXT NOT NULL, stage TEXT NOT NULL, agent TEXT, model TEXT,
  tokens_in INTEGER, tokens_out INTEGER, cost_usd REAL, duration_ms INTEGER, outcome TEXT, commit_sha TEXT,
  retry_count INTEGER DEFAULT 0, simhours_run_id TEXT, created_at TEXT NOT NULL,
  input_ref TEXT, output_ref TEXT, error TEXT, order_id TEXT, model_label TEXT);
CREATE TABLE IF NOT EXISTS deliveries (request_id TEXT PRIMARY KEY, product_id TEXT NOT NULL, serving_version TEXT,
  status TEXT CHECK (status IN ('handled','deferred','rejected')), response TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS releases (release_id TEXT PRIMARY KEY, product_id TEXT NOT NULL, version TEXT NOT NULL, commit_sha TEXT NOT NULL,
  repo TEXT NOT NULL, simhours_run_id TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit_events (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, ref TEXT, detail TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS idem (key TEXT PRIMARY KEY, state TEXT NOT NULL CHECK (state IN ('started','done')),
  result TEXT, ts TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS approvals (approval_id TEXT PRIMARY KEY, request_id TEXT, operation TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending','rejected','executed','expired')), created_at TEXT NOT NULL, expires_at TEXT);
CREATE TABLE IF NOT EXISTS approval_events (event_id TEXT PRIMARY KEY, approval_id TEXT NOT NULL REFERENCES approvals(approval_id),
  approved INTEGER NOT NULL, received_at TEXT NOT NULL);
