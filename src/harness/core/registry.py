"""Product version registry with blue-green activation. Handlers are in-process callables (ASSUMPTION: the real system will
proxy to a separately started version process). Active pointer is persisted; the old version stays registered for rollback."""
from harness.core.db import Db, utcnow


class Registry:
    def __init__(self, db: Db):
        self.db, self.handlers, self.health = db, {}, {}

    def register(self, product_id: str, version: str, handler, health=lambda: True):
        """Start the new version alongside the current one; it receives no traffic until activate()."""
        self.handlers[(product_id, version)] = handler
        self.health[(product_id, version)] = health

    def active(self, product_id: str):
        with self.db.lock:
            r = self.db.conn.execute("SELECT active_version FROM products WHERE product_id=?", (product_id,)).fetchone()
        return r[0] if r and r[0] else None

    def activate(self, product_id: str, version: str) -> bool:
        """Switch traffic only if the new version is registered and healthy. Returns False (no switch) otherwise."""
        key = (product_id, version)
        if key not in self.handlers:
            return False
        try:
            if not self.health[key]():
                return False
        except Exception:
            return False
        with self.db.lock:
            cur = self.active(product_id)
            if cur == version:
                return True
            self.db.conn.execute(
                "INSERT INTO products (product_id,active_version,previous_version,updated_at) VALUES (?,?,?,?) "
                "ON CONFLICT(product_id) DO UPDATE SET active_version=excluded.active_version, previous_version=excluded.previous_version, updated_at=excluded.updated_at",
                (product_id, version, cur, utcnow()))
            self.db.conn.execute("INSERT INTO version_switches (product_id,from_version,to_version,kind,at) VALUES (?,?,?,?,?)",
                                 (product_id, cur, version, "activate", utcnow()))
        return True

    def rollback(self, product_id: str) -> bool:
        with self.db.lock:
            r = self.db.conn.execute("SELECT active_version, previous_version FROM products WHERE product_id=?", (product_id,)).fetchone()
            if not r or not r[1] or (product_id, r[1]) not in self.handlers:
                return False
            self.db.conn.execute("UPDATE products SET active_version=?, previous_version=?, updated_at=? WHERE product_id=?",
                                 (r[1], r[0], utcnow(), product_id))
            self.db.conn.execute("INSERT INTO version_switches (product_id,from_version,to_version,kind,at) VALUES (?,?,?,?,?)",
                                 (product_id, r[0], r[1], "rollback", utcnow()))
        return True

    def resolve(self, product_id: str):
        """(version, handler) for the currently active version, or None."""
        v = self.active(product_id)
        return (v, self.handlers[(product_id, v)]) if v and (product_id, v) in self.handlers else None
