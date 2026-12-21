CREATE TABLE IF NOT EXISTS op_replies (in_reply_to TEXT PRIMARY KEY, prospect_id TEXT NOT NULL, message_id TEXT NOT NULL, created_at TEXT NOT NULL);
