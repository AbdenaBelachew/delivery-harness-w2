CREATE TABLE IF NOT EXISTS op_memory (memory_id TEXT PRIMARY KEY, scope TEXT NOT NULL CHECK (scope IN ('prospect','operational','business')),
  entity_id TEXT NOT NULL, kind TEXT NOT NULL, slot TEXT NOT NULL, content TEXT NOT NULL, source TEXT NOT NULL,
  provenance TEXT NOT NULL CHECK (provenance IN ('known_fact','customer_provided','verified_evidence','inference','unknown')),
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, version INTEGER NOT NULL, superseded_by TEXT,
  validity TEXT NOT NULL CHECK (validity IN ('valid','superseded','invalid','forgotten')), forgotten_at TEXT, written_by TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS op_memory_entity ON op_memory(scope, entity_id, kind, validity);
CREATE TABLE IF NOT EXISTS op_pipeline (prospect_id TEXT PRIMARY KEY, stage TEXT NOT NULL, score REAL, updated_at TEXT NOT NULL, updated_by TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS op_tasks (task_id TEXT PRIMARY KEY, parent_task TEXT, from_agent TEXT NOT NULL, to_agent TEXT NOT NULL, kind TEXT NOT NULL,
  payload TEXT NOT NULL, status TEXT NOT NULL CHECK (status IN ('queued','running','done','failed','rejected')), result TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  dedupe_key TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS op_traces (trace_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, ts TEXT NOT NULL, trigger_name TEXT, agent_id TEXT, agent_version INTEGER,
  provider TEXT, model TEXT, context_manifest TEXT, tokens_in INTEGER, tokens_out INTEGER, cost_usd REAL, cost_basis TEXT, tool_calls TEXT,
  proposed_action TEXT, policy_evaluation TEXT, approval_ref TEXT, execution_result TEXT, error TEXT, reason TEXT, event TEXT);
CREATE INDEX IF NOT EXISTS op_traces_run ON op_traces(run_id);
