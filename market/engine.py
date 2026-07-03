"""Market data engine: Binance testnet, OHLCV fetch, indicator computation."""

import logging
import os

import ccxt
import numpy as np
import pandas as pd
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)


def build_exchange() -> ccxt.binance:
    exchange = ccxt.binance({
        "apiKey": os.getenv("BINANCE_TESTNET_API_KEY"),
        "secret": os.getenv("BINANCE_TESTNET_SECRET"),
        "options": {"adjustForTimeDifference": True},
    })
    exchange.set_sandbox_mode(True)
    return exchange


# ── Indicator helpers (pure pandas/numpy, no external TA lib) ─────────────────

def _ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def _rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(com=period - 1, adjust=False).mean()
    avg_loss = loss.ewm(com=period - 1, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high, low, prev_close = df["high"], df["low"], df["close"].shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)
    return tr.ewm(com=period - 1, adjust=False).mean()


# ── Public API ────────────────────────────────────────────────────────────────

def fetch_snapshot(exchange: ccxt.binance, symbol: str, timeframe: str, limit: int) -> dict | None:
    """
    Fetch OHLCV candles and return a snapshot dict with price + indicator values.
    Returns None on failure so the caller defaults to HOLD.
    """
    try:
        ohlcv = exchange.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)
        if len(ohlcv) < 30:
            logger.warning("James Bond | %s | too few candles (%d), skipping", symbol, len(ohlcv))
            return None

        df = pd.DataFrame(ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")

        df["ema9"] = _ema(df["close"], 9)
        df["ema21"] = _ema(df["close"], 21)
        df["rsi"] = _rsi(df["close"], 14)
        df["atr"] = _atr(df, 14)

        row = df.iloc[-1]
        prev = df.iloc[-2]

        snapshot = {
            "symbol": symbol,
            "timestamp": row["timestamp"],
            "close": float(row["close"]),
            "ema9": float(row["ema9"]),
            "ema21": float(row["ema21"]),
            "ema9_prev": float(prev["ema9"]),
            "ema21_prev": float(prev["ema21"]),
            "rsi": float(row["rsi"]),
            "atr": float(row["atr"]),
        }
        logger.debug(
            "James Bond | %s | close=%.4f ema9=%.4f ema21=%.4f rsi=%.2f atr=%.4f",
            symbol, snapshot["close"], snapshot["ema9"], snapshot["ema21"],
            snapshot["rsi"], snapshot["atr"],
        )
        return snapshot

    except Exception as exc:
        logger.error("James Bond | %s | fetch_snapshot failed: %s", symbol, exc)
        return None
