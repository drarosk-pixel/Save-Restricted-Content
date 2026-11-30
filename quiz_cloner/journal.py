import hashlib
import json
import secrets
import sqlite3


class Journal:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sent (old INTEGER PRIMARY KEY, new INTEGER NOT NULL UNIQUE,
                kind TEXT NOT NULL, edit TEXT, pin INTEGER NOT NULL, finished INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS topics (old INTEGER PRIMARY KEY, settings TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS indexes (old INTEGER PRIMARY KEY, result TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS notes (old INTEGER, detail TEXT, PRIMARY KEY(old, detail));
        """)
        if not self.get("seed"):
            self.set("seed", secrets.token_hex(16))

    def get(self, key, default=None):
        row = self.db.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, json.dumps(value)))

    def mapped(self, old):
        row = self.db.execute("SELECT new FROM sent WHERE old=?", (old,)).fetchone()
        return row[0] if row else None

    def random_id(self, old):
        key = bytes.fromhex(self.get("seed"))
        digest = hashlib.blake2b(str(old).encode(), key=key, digest_size=8).digest()
        return int.from_bytes(digest, "big", signed=True) or 1

    def complete(self, ids):
        items = self.get("pending")
        if not items or len(ids) != len(items) or len(set(ids)) != len(ids) or any(i <= 0 for i in ids):
            raise ValueError("Destination IDs must match the complete pending delivery.")
        with self.db:
            for item, new in zip(items, ids):
                payload = item.get("edit")
                self.db.execute("INSERT INTO sent(old,new,kind,edit,pin) VALUES(?,?,?,?,?)",
                                (item["old"], new, item["kind"], json.dumps(payload) if payload else None, bool(item.get("pin"))))
            self.db.execute("DELETE FROM meta WHERE k='pending'")

    def note(self, old, detail):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO notes VALUES(?,?)", (old, detail))

    def topic(self, old, settings):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO topics VALUES(?,?)", (old, json.dumps(settings)))

    def counts(self):
        rows = self.db.execute("SELECT kind,count(*) FROM sent GROUP BY kind")
        return dict(rows), self.db.execute("SELECT count(*) FROM notes").fetchone()[0]
