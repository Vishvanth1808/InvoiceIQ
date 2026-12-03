"""Tiny SQLite layer. One shared connection guarded by a lock (the pipeline runs in worker threads)."""
import json
import sqlite3
import threading
import time

from . import config

_lock = threading.RLock()
_conn = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS vendors (
    id TEXT PRIMARY KEY, name TEXT, aliases TEXT, tax_id TEXT, status TEXT,
    payment_terms TEXT, expected_tax_rate REAL);
CREATE TABLE IF NOT EXISTS pos (
    po_number TEXT PRIMARY KEY, vendor_id TEXT, po_date TEXT, currency TEXT,
    tax_rate REAL, description TEXT, lines TEXT);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL, finished_at REAL,
    filename TEXT, stored_path TEXT, sha256 TEXT, mime TEXT,
    state TEXT DEFAULT 'queued',            -- queued | running | done | error
    decision TEXT,                          -- APPROVED | REVIEW | HOLD | REJECTED | INFO_NEEDED
    final_status TEXT, resolved_by TEXT, resolution_note TEXT,
    summary TEXT, recommended_action TEXT,
    extraction TEXT, findings TEXT, po_match TEXT, email_draft TEXT, meta TEXT,
    vendor_id TEXT, vendor_name TEXT, invoice_number TEXT, invoice_key TEXT, invoice_date TEXT,
    po_number TEXT, total REAL, net REAL, duration_ms INTEGER, sample_id TEXT);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, seq INTEGER, ts REAL,
    stage TEXT, status TEXT, message TEXT, data TEXT);
CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, seq);
CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, po_number TEXT,
    line_idx INTEGER, qty REAL, amount_net REAL, created_at REAL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""


def get_conn():
    global _conn
    with _lock:
        if _conn is None:
            _conn = sqlite3.connect(config.DB_PATH, check_same_thread=False)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.executescript(SCHEMA)
            _conn.commit()
        return _conn


def execute(sql, params=()):
    with _lock:
        c = get_conn()
        cur = c.execute(sql, params)
        c.commit()
        return cur.lastrowid


def query(sql, params=()):
    with _lock:
        rows = get_conn().execute(sql, params).fetchall()
        return [dict(r) for r in rows]


def one(sql, params=()):
    rows = query(sql, params)
    return rows[0] if rows else None


def dumps(obj):
    return json.dumps(obj, default=str)


def loads(s, default=None):
    if s is None or s == "":
        return default
    try:
        return json.loads(s)
    except Exception:
        return default


# ---- settings / policy -----------------------------------------------------------------
def get_policy():
    row = one("SELECT value FROM settings WHERE key='policy'")
    pol = dict(config.DEFAULT_POLICY)
    if row:
        pol.update(loads(row["value"], {}))
    return pol


def set_policy(values):
    pol = get_policy()
    for k, v in values.items():
        if k in config.DEFAULT_POLICY:
            pol[k] = type(config.DEFAULT_POLICY[k])(v)
    execute("INSERT INTO settings(key,value) VALUES('policy',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (dumps(pol),))
    return pol


def reset_policy():
    execute("DELETE FROM settings WHERE key='policy'")
    return get_policy()


# ---- events (the live run view reads these) -----------------------------------------------
def emit(run_id, stage, status, message, data=None):
    with _lock:
        row = one("SELECT COALESCE(MAX(seq),0)+1 AS n FROM events WHERE run_id=?", (run_id,))
        execute("INSERT INTO events(run_id,seq,ts,stage,status,message,data) VALUES(?,?,?,?,?,?,?)",
                (run_id, row["n"], time.time(), stage, status, message, dumps(data) if data is not None else None))
