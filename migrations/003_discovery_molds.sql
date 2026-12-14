CREATE TABLE IF NOT EXISTS discovery_log (id INTEGER PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(order_id), topic TEXT NOT NULL,
  person_id TEXT, question TEXT NOT NULL, answer TEXT, error TEXT, asked_at TEXT NOT NULL, UNIQUE (order_id, person_id, question));
CREATE TABLE IF NOT EXISTS verification_records (id INTEGER PRIMARY KEY, order_id TEXT NOT NULL, product_id TEXT NOT NULL, version TEXT NOT NULL,
  check_id TEXT NOT NULL, category TEXT, passed INTEGER NOT NULL, run_no INTEGER NOT NULL, created_at TEXT NOT NULL);
