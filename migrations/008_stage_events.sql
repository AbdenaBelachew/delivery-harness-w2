-- Observable pipeline: one row when a stage starts and one when it completes or fails. Additive; no existing data is touched.
CREATE TABLE IF NOT EXISTS stage_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  order_id TEXT NOT NULL,
  run_id TEXT,
  stage TEXT NOT NULL,
  event TEXT NOT NULL CHECK (event IN ('start','complete','fail')),
  attempt INTEGER NOT NULL DEFAULT 0,
  detail TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS stage_events_order ON stage_events(order_id, id);
