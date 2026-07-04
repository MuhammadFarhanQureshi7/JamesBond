"""SQLite persistence: signals, vetoes, trades, P&L."""

import logging
import sqlite3
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)
DB_PATH = Path("trades.db")


def _conn() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init():
    """Create tables if they don't exist."""
    with _conn() as con:
        con.executescript("""
            CREATE TABLE IF NOT EXISTS signals (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                bot         TEXT    NOT NULL DEFAULT 'James Bond',
                ts          TEXT    NOT NULL,
                symbol      TEXT    NOT NULL,
                signal      TEXT    NOT NULL,
                reason      TEXT,
                ema9        REAL,
                ema21       REAL,
                rsi         REAL,
                atr         REAL,
                close       REAL
            );

            CREATE TABLE IF NOT EXISTS vetoes (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                bot         TEXT    NOT NULL DEFAULT 'James Bond',
                ts          TEXT    NOT NULL,
                symbol      TEXT    NOT NULL,
                signal      TEXT    NOT NULL,
                layer       TEXT    NOT NULL,   -- 'supervisor' or 'risk'
                reason      TEXT    NOT NULL
            );

            CREATE TABLE IF NOT EXISTS trades (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                bot             TEXT    NOT NULL DEFAULT 'James Bond',
                ts_open         TEXT    NOT NULL,
                ts_close        TEXT,
                symbol          TEXT    NOT NULL,
                side            TEXT    NOT NULL,
                qty             REAL    NOT NULL,
                entry_price     REAL,
                exit_price      REAL,
                stop_loss       REAL,
                pnl_usdt        REAL,
                pnl_pct         REAL,
                status          TEXT    NOT NULL DEFAULT 'open'  -- open | closed | stopped
            );

            CREATE TABLE IF NOT EXISTS supervisor_log (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                bot         TEXT    NOT NULL DEFAULT 'James Bond',
                ts          TEXT    NOT NULL,
                symbol      TEXT    NOT NULL,
                signal      TEXT    NOT NULL,
                action      TEXT    NOT NULL,   -- approve | veto | reduce
                reason      TEXT
            );
        """)
    # Migrate: add reason column to existing databases that pre-date this field.
    with _conn() as con:
        try:
            con.execute("ALTER TABLE signals ADD COLUMN reason TEXT")
        except Exception:
            pass  # column already exists
    logger.info("James Bond | db | initialised at %s", DB_PATH.resolve())


def get_open_positions() -> list:
    """Return all trades currently marked open, with their details."""
    with _conn() as con:
        rows = con.execute(
            "SELECT id, symbol, qty, entry_price, stop_loss FROM trades WHERE status='open'",
        ).fetchall()
        return [dict(r) for r in rows]


def log_signal(snapshot: dict, signal: str, reason: str = ""):
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        con.execute(
            "INSERT INTO signals (ts, symbol, signal, reason, ema9, ema21, rsi, atr, close) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (ts, snapshot["symbol"], signal, reason or None,
             snapshot.get("ema9"), snapshot.get("ema21"),
             snapshot.get("rsi"), snapshot.get("atr"), snapshot.get("close")),
        )


def log_supervisor(symbol: str, signal: str, action: str, reason: str):
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        con.execute(
            "INSERT INTO supervisor_log (ts, symbol, signal, action, reason) VALUES (?,?,?,?,?)",
            (ts, symbol, signal, action, reason),
        )


def log_veto(symbol: str, signal: str, layer: str, reason: str):
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        con.execute(
            "INSERT INTO vetoes (ts, symbol, signal, layer, reason) VALUES (?,?,?,?,?)",
            (ts, symbol, signal, layer, reason),
        )


def open_trade(symbol: str, side: str, qty: float, entry_price: float, stop_loss: float) -> int:
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        cur = con.execute(
            "INSERT INTO trades (ts_open, symbol, side, qty, entry_price, stop_loss) "
            "VALUES (?,?,?,?,?,?)",
            (ts, symbol, side, qty, entry_price, stop_loss),
        )
        return cur.lastrowid


def close_trade(trade_id: int, exit_price: float, pnl_usdt: float, pnl_pct: float, status: str = "closed"):
    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        con.execute(
            "UPDATE trades SET ts_close=?, exit_price=?, pnl_usdt=?, pnl_pct=?, status=? "
            "WHERE id=?",
            (ts, exit_price, pnl_usdt, pnl_pct, status, trade_id),
        )


def get_open_trade_id(symbol: str) -> int | None:
    with _conn() as con:
        row = con.execute(
            "SELECT id FROM trades WHERE symbol=? AND status='open' ORDER BY ts_open DESC LIMIT 1",
            (symbol,),
        ).fetchone()
        return row["id"] if row else None
