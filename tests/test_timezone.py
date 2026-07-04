"""Test that signals straddling local midnight are attributed to the correct local date."""

import sqlite3
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import storage.db as db


@pytest.fixture(autouse=True)
def tmp_db(tmp_path, monkeypatch):
    """Point db module at a fresh temp database for each test."""
    db_file = tmp_path / "test_trades.db"
    monkeypatch.setattr(db, "DB_PATH", db_file)
    db.init()
    yield db_file


def _insert_signal(ts_utc: datetime, signal: str = "HOLD"):
    """Insert a signal row with an explicit UTC timestamp string."""
    con = sqlite3.connect(db.DB_PATH)
    con.execute(
        "INSERT INTO signals (ts, symbol, signal) VALUES (?, ?, ?)",
        (ts_utc.strftime("%Y-%m-%dT%H:%M:%S"), "BTC/USDT", signal),
    )
    con.commit()
    con.close()


def _count_for_local_date(local_date_str: str) -> int:
    con = sqlite3.connect(db.DB_PATH)
    con.row_factory = sqlite3.Row
    row = con.execute(
        "SELECT COUNT(*) as cnt FROM signals "
        "WHERE DATE(datetime(ts, 'localtime'))=?",
        (local_date_str,),
    ).fetchone()
    con.close()
    return row["cnt"]


def test_signal_before_local_midnight_attributed_to_correct_day():
    """
    A signal recorded at 23:59:59 UTC belongs to whatever local date that instant is in.
    The query must use DATE(datetime(ts, 'localtime')), not DATE(ts) which is the UTC date.
    """
    # Build a UTC moment that is 23:59:59 on 2025-01-14 UTC.
    # In any timezone west of UTC (e.g. UTC-5), the local date is still 2025-01-14.
    # In any timezone east of UTC (e.g. UTC+5), the local date would be 2025-01-15.
    # We verify that the query with 'localtime' modifier agrees with Python's local date.
    utc_ts = datetime(2025, 1, 14, 23, 59, 59, tzinfo=timezone.utc)
    _insert_signal(utc_ts)

    # Compute what Python considers the local date for the same moment.
    local_dt = utc_ts.astimezone()           # convert to local timezone
    local_date_str = local_dt.strftime("%Y-%m-%d")

    count = _count_for_local_date(local_date_str)
    assert count == 1, (
        f"Signal at {utc_ts.isoformat()} UTC should appear on local date {local_date_str}, "
        f"but query returned {count} row(s)"
    )


def test_signal_after_local_midnight_attributed_to_next_day():
    """
    A signal at 00:00:01 UTC on day D+1 is on the local date of that moment.
    Using DATE(ts) (UTC-date) would put it on D+1 regardless of timezone;
    using DATE(datetime(ts,'localtime')) gives the correct local date.
    """
    utc_ts = datetime(2025, 1, 15, 0, 0, 1, tzinfo=timezone.utc)
    _insert_signal(utc_ts)

    local_dt = utc_ts.astimezone()
    local_date_str = local_dt.strftime("%Y-%m-%d")

    count = _count_for_local_date(local_date_str)
    assert count == 1, (
        f"Signal at {utc_ts.isoformat()} UTC should appear on local date {local_date_str}, "
        f"but query returned {count} row(s)"
    )


def test_two_signals_straddling_midnight_split_correctly():
    """
    Two signals placed 2 seconds apart straddling local midnight must land on different dates.
    We compute the next local midnight and place one signal 1 second before and after.
    """
    # Find the next local midnight from an arbitrary reference.
    ref_local = datetime(2025, 3, 10, 0, 0, 0)   # local midnight
    before_local = ref_local - timedelta(seconds=1)   # 23:59:59 day-1
    after_local  = ref_local + timedelta(seconds=1)   # 00:00:01 day

    # Convert to UTC for storage (naive local → aware UTC).
    local_tz    = datetime.now().astimezone().tzinfo
    before_utc  = before_local.replace(tzinfo=local_tz).astimezone(timezone.utc)
    after_utc   = after_local.replace(tzinfo=local_tz).astimezone(timezone.utc)

    _insert_signal(before_utc, signal="HOLD")
    _insert_signal(after_utc,  signal="BUY")

    date_before = before_local.strftime("%Y-%m-%d")   # "2025-03-09"
    date_after  = after_local.strftime("%Y-%m-%d")    # "2025-03-10"

    count_before = _count_for_local_date(date_before)
    count_after  = _count_for_local_date(date_after)

    assert count_before == 1, f"Expected 1 signal on {date_before}, got {count_before}"
    assert count_after  == 1, f"Expected 1 signal on {date_after}, got {count_after}"
