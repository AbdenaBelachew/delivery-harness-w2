CREATE TABLE IF NOT EXISTS op_registry (kind TEXT NOT NULL, entry_id TEXT NOT NULL, version INTEGER NOT NULL, body TEXT NOT NULL,
  created_at TEXT NOT NULL, created_by TEXT NOT NULL, PRIMARY KEY (kind, entry_id, version));
CREATE TABLE IF NOT EXISTS op_audit (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, ref TEXT, detail TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS op_kill_switch (id INTEGER PRIMARY KEY CHECK (id = 1), engaged INTEGER NOT NULL, reason TEXT, changed_at TEXT NOT NULL);
INSERT OR IGNORE INTO op_kill_switch (id, engaged, reason, changed_at) VALUES (1, 0, NULL, '1970-01-01T00:00:00+00:00');
CREATE TABLE IF NOT EXISTS op_optouts (prospect_id TEXT PRIMARY KEY, reason TEXT, source TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS op_messages (message_id TEXT PRIMARY KEY, prospect_id TEXT NOT NULL, thread_id TEXT, template_id TEXT,
  body TEXT NOT NULL, status TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE, sent_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS op_approvals (approval_id TEXT PRIMARY KEY, action_type TEXT NOT NULL, action_hash TEXT NOT NULL, payload TEXT NOT NULL,
  requested_by TEXT NOT NULL, status TEXT NOT NULL CHECK (status IN ('pending','approved','rejected','expired','consumed')),
  requested_at TEXT NOT NULL, expires_at TEXT NOT NULL, decided_at TEXT, decided_by TEXT, reason TEXT, policy_version TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS op_approvals_hash ON op_approvals(action_hash, status);
CREATE TABLE IF NOT EXISTS op_policy_evals (id INTEGER PRIMARY KEY AUTOINCREMENT, action_type TEXT NOT NULL, agent_id TEXT, action_hash TEXT NOT NULL,
  outcome TEXT NOT NULL, tier TEXT NOT NULL, rule_ids TEXT NOT NULL, reasons TEXT NOT NULL, approval_id TEXT, policy_version TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS op_model_usage (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, agent_id TEXT, provider TEXT, model TEXT,
  tokens_in INTEGER, tokens_out INTEGER, cost_usd REAL, cost_basis TEXT NOT NULL CHECK (cost_basis IN ('actual','estimated','unavailable')), created_at TEXT NOT NULL);
