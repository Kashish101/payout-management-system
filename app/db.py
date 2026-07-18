import sqlite3
import os
import threading

DB_PATH = os.path.join(os.path.dirname(__file__), "..", "payout_system.db")

# One lock per process guarding writes. SQLite handles concurrent reads
# fine, but our business logic does read-then-write sequences (e.g.
# "check advance_status, then set it") that must be atomic across
# concurrent requests for the SAME user. A single global lock is the
# simplest correct thing for an assignment; in production this would be
# replaced by row-level locking (`SELECT ... FOR UPDATE`) in Postgres/
# MySQL, or per-user striped locks / a distributed lock (Redis) if the
# app is horizontally scaled.
WRITE_LOCK = threading.Lock()


def get_connection():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(reset: bool = False):
    if reset and os.path.exists(DB_PATH):
        os.remove(DB_PATH)
    schema_path = os.path.join(os.path.dirname(__file__), "schema.sql")
    with open(schema_path) as f:
        schema = f.read()
    conn = get_connection()
    try:
        conn.executescript(schema)
        conn.commit()
    finally:
        conn.close()
