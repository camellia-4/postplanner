"""Tiny database layer.

- Online (Render): set DATABASE_URL to a Postgres link (e.g. from Neon) -> data is permanent.
- Locally / in tests: no DATABASE_URL -> a SQLite file is used.

SQL in the app is written once with `?` placeholders; they are converted for Postgres.
"""
import os
import sqlite3

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
IS_PG = DATABASE_URL.startswith(("postgres://", "postgresql://"))
SQLITE_PATH = os.environ.get("DATABASE_PATH",
                             os.path.join(os.path.dirname(os.path.abspath(__file__)), "postplanner.db"))

_ID = "BIGSERIAL PRIMARY KEY" if IS_PG else "INTEGER PRIMARY KEY AUTOINCREMENT"
_BIG = "BIGINT" if IS_PG else "INTEGER"

SCHEMA = [
    f"""CREATE TABLE IF NOT EXISTS users (
        id {_ID},
        email TEXT UNIQUE NOT NULL,
        display_name TEXT,
        created_at TEXT NOT NULL,
        last_login_at TEXT)""",
    f"""CREATE TABLE IF NOT EXISTS login_codes (
        id {_ID},
        email TEXT NOT NULL,
        code_hash TEXT NOT NULL,
        created_ts {_BIG} NOT NULL,
        expires_ts {_BIG} NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        used INTEGER NOT NULL DEFAULT 0)""",
    "CREATE INDEX IF NOT EXISTS idx_login_codes_email ON login_codes (email)",
    f"""CREATE TABLE IF NOT EXISTS businesses (
        id {_ID},
        user_id {_BIG} NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        name TEXT NOT NULL, city TEXT NOT NULL, country_code TEXT NOT NULL,
        business_type TEXT NOT NULL, menu TEXT NOT NULL, offers TEXT,
        tone TEXT NOT NULL, language TEXT NOT NULL, created_at TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_businesses_user ON businesses (user_id)",
    f"""CREATE TABLE IF NOT EXISTS plans (
        id {_ID},
        business_id {_BIG} NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
        created_at TEXT NOT NULL,
        created_ts {_BIG} NOT NULL,
        summary TEXT,
        posts_json TEXT NOT NULL,
        tool_log_json TEXT NOT NULL,
        source TEXT,
        ai_error TEXT)""",
    "CREATE INDEX IF NOT EXISTS idx_plans_business ON plans (business_id)",
]


class DB:
    def __init__(self):
        if IS_PG:
            import psycopg
            from psycopg.rows import dict_row
            self.conn = psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=20)
        else:
            self.conn = sqlite3.connect(SQLITE_PATH)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA foreign_keys = ON")

    @staticmethod
    def _q(sql):
        return sql.replace("?", "%s") if IS_PG else sql

    def all(self, sql, params=()):
        return [dict(r) for r in self.conn.execute(self._q(sql), params).fetchall()]

    def one(self, sql, params=()):
        row = self.conn.execute(self._q(sql), params).fetchone()
        return dict(row) if row else None

    def value(self, sql, params=()):
        row = self.one(sql, params)
        return next(iter(row.values())) if row else None

    def run(self, sql, params=()):
        self.conn.execute(self._q(sql), params)

    def insert(self, sql, params=()):
        """Run an INSERT and return the new row's id."""
        if IS_PG:
            return self.conn.execute(self._q(sql) + " RETURNING id", params).fetchone()["id"]
        return self.conn.execute(sql, params).lastrowid

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.conn.close()


def init_db():
    db = DB()
    try:
        for stmt in SCHEMA:
            db.run(stmt)
        db.commit()
    finally:
        db.close()
