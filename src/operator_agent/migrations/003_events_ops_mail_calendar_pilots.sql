CREATE TABLE IF NOT EXISTS op_events (event_id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL, due_at TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('queued','processing','done','failed')), created_at TEXT NOT NULL, processed_at TEXT);
CREATE INDEX IF NOT EXISTS op_events_due ON op_events(status, due_at);
CREATE TABLE IF NOT EXISTS op_operations (op_id TEXT PRIMARY KEY, kind TEXT NOT NULL, idem_key TEXT NOT NULL UNIQUE,
  state TEXT NOT NULL CHECK (state IN ('intent','executed','complete','unknown','failed')), request TEXT NOT NULL, external_ref TEXT, result TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS op_inbox (external_id TEXT PRIMARY KEY, prospect_id TEXT NOT NULL, thread_id TEXT NOT NULL, body TEXT NOT NULL,
  received_at TEXT NOT NULL, processed INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS op_meetings (meeting_id TEXT PRIMARY KEY, prospect_id TEXT NOT NULL, slot_start TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('proposed','booked','cancelled')), created_at TEXT NOT NULL, updated_at TEXT NOT NULL, cancelled_by TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS op_meetings_one_booking ON op_meetings(slot_start) WHERE status='booked';
CREATE TABLE IF NOT EXISTS op_pilots (pilot_id TEXT PRIMARY KEY, prospect_id TEXT NOT NULL, product_id TEXT NOT NULL, order_id TEXT NOT NULL UNIQUE, run_id TEXT NOT NULL,
  status TEXT NOT NULL, order_state TEXT, request_text TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, last_notified_state TEXT);
