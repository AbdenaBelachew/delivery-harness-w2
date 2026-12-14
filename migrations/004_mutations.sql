CREATE TABLE IF NOT EXISTS mutation_records (id INTEGER PRIMARY KEY, order_id TEXT NOT NULL, product_id TEXT NOT NULL, version TEXT NOT NULL,
  file TEXT NOT NULL, line INTEGER, planted_bug TEXT NOT NULL, planted INTEGER NOT NULL DEFAULT 0, expected TEXT NOT NULL,
  killed INTEGER NOT NULL, detected_by TEXT, created_at TEXT NOT NULL);
