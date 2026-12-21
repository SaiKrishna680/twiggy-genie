"""Persistence shared by the local SQLite and hosted PostgreSQL services."""

from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3

import psycopg
from psycopg.rows import dict_row

from .catalogue import ROOT


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY, email TEXT UNIQUE, salt TEXT, password TEXT, profile TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (
    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
    expires DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS browser_sessions (
    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
    expires DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS carts (
    user_id TEXT PRIMARY KEY REFERENCES users(id), version INTEGER NOT NULL DEFAULT 0,
    budget_override INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS items (
    user_id TEXT REFERENCES users(id), dish_id TEXT, quantity INTEGER CHECK(quantity BETWEEN 1 AND 100),
    PRIMARY KEY(user_id, dish_id)
);
CREATE TABLE IF NOT EXISTS cart_constraint_revisions (
    user_id TEXT NOT NULL REFERENCES carts(user_id), version INTEGER NOT NULL,
    constraints TEXT NOT NULL, sources TEXT NOT NULL, source_turn TEXT NOT NULL,
    PRIMARY KEY(user_id, version)
);
CREATE TABLE IF NOT EXISTS genie_sessions (
    user_id TEXT PRIMARY KEY REFERENCES users(id), state TEXT NOT NULL,
    lease_id TEXT, lease_expires DOUBLE PRECISION NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS confirmations (
    id_hash TEXT PRIMARY KEY, user_id TEXT REFERENCES users(id), version INTEGER, snapshot TEXT,
    expires DOUBLE PRECISION, high_value_approved INTEGER, consumed INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS checkout_approvals (
    confirmation_hash TEXT PRIMARY KEY REFERENCES confirmations(id_hash) ON DELETE CASCADE,
    browser_required INTEGER NOT NULL, approved_at DOUBLE PRECISION, extra_approved_at DOUBLE PRECISION
);
CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY, user_id TEXT REFERENCES users(id), snapshot TEXT,
    created DOUBLE PRECISION, cancelled INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS rate_limits (
    scope TEXT NOT NULL, client_key TEXT NOT NULL, expires INTEGER NOT NULL, hits INTEGER NOT NULL,
    PRIMARY KEY(scope, client_key)
);
CREATE INDEX IF NOT EXISTS confirmations_user_expiry ON confirmations(user_id, expires);
CREATE INDEX IF NOT EXISTS rate_limits_expiry ON rate_limits(expires);
"""


class DatabaseConnection:
    def __init__(self, connection, postgres: bool):
        self.connection = connection
        self.postgres = postgres

    def execute(self, statement, params=()):
        if self.postgres:
            # All statements are application-owned SQL and values are bound separately.
            statement = statement.replace("?", "%s")
        return self.connection.execute(statement, params)

    def lock_cart(self, user_id, *, write=True):
        statement = "SELECT version FROM carts WHERE user_id=?"
        if self.postgres:
            statement += " FOR UPDATE" if write else " FOR SHARE"
        return self.execute(statement, (user_id,)).fetchone()["version"]


@contextmanager
def db(write=False):
    url = os.getenv("DATABASE_URL", "").strip()
    if url:
        with psycopg.connect(url, connect_timeout=8, row_factory=dict_row, prepare_threshold=None) as conn:
            yield DatabaseConnection(conn, postgres=True)
        return

    path = Path(os.getenv("TWIGGY_DB") or ROOT / "data/processed/twiggy.db")
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        with conn:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield DatabaseConnection(conn, postgres=False)
    finally:
        conn.close()


def init():
    with db(write=True) as connection:
        if connection.postgres:
            connection.execute("SELECT pg_advisory_xact_lock(20701221)")
        for statement in SCHEMA.split(";"):
            if statement.strip():
                connection.execute(statement)
