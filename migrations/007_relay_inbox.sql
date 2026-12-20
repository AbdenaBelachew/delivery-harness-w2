CREATE TABLE IF NOT EXISTS relay_messages (
  message_id TEXT PRIMARY KEY,
  state TEXT NOT NULL CHECK (state IN ('received','persisted','acknowledged','processing','reply_pending','replied','failed')),
  kind TEXT,
  tool TEXT,
  run_id TEXT,
  product_id TEXT,
  item_json TEXT NOT NULL,
  reply_json TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS relay_messages_state ON relay_messages(state);
