CREATE TABLE IF NOT EXISTS products (product_id TEXT PRIMARY KEY, active_version TEXT, previous_version TEXT, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS version_switches (id INTEGER PRIMARY KEY, product_id TEXT NOT NULL, from_version TEXT, to_version TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('activate','rollback')), at TEXT NOT NULL);
