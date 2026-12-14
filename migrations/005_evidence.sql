CREATE TABLE IF NOT EXISTS delivery_events (id INTEGER PRIMARY KEY, request_id TEXT NOT NULL, product_id TEXT NOT NULL, simhours_run_id TEXT,
  serving_version TEXT, status TEXT NOT NULL, replayed INTEGER NOT NULL DEFAULT 0, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS routing_changes (id INTEGER PRIMARY KEY, route_index INTEGER, previous_model TEXT NOT NULL, new_model TEXT NOT NULL,
  reason TEXT NOT NULL, cost_effect REAL, time_effect REAL, quality_impact TEXT, created_at TEXT NOT NULL);
