"""Market data engine: Binance testnet, OHLCV fetch, indicator computation."""

import logging
import os

import ccxt
import numpy as np
import pandas as pd
from dotenv import load_dotenv

from market.retry import ccxt_call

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


# ── Indicator helpers (pure pandas/numpy — imported by backtester too) ────────

def _ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def _rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta    = series.diff()
    gain     = delta.clip(lower=0)
    loss     = -delta.clip(upper=0)
    avg_gain = gain.ewm(com=period - 1, adjust=False).mean()
    avg_loss = loss.ewm(com=period - 1, adjust=False).mean()
    rs       = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high, low, prev_close = df["high"], df["low"], df["close"].shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low  - prev_close).abs(),
    ], axis=1).max(axis=1)
    return tr.ewm(com=period - 1, adjust=False).mean()


def _bollinger(series: pd.Series, period: int = 20, std_dev: float = 2.0
               ) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Returns (middle, upper, lower) Bollinger Bands."""
    mid   = series.rolling(period).mean()
    sigma = series.rolling(period).std(ddof=1)
    return mid, mid + std_dev * sigma, mid - std_dev * sigma


def _donchian(high: pd.Series, low: pd.Series,
              slow: int = 55, fast: int = 20
              ) -> tuple[pd.Series, pd.Series]:
    """
    Returns (chan_high, chan_low) — no-lookahead Donchian channel.
    chan_high = max of previous `slow` candle highs  (shift(1) applied)
    chan_low  = min of previous `fast` candle lows   (shift(1) applied)
    """
    chan_high = high.shift(1).rolling(slow).max()
    chan_low  = low.shift(1).rolling(fast).min()
    return chan_high, chan_low


# ── Public API ────────────────────────────────────────────────────────────────

def fetch_snapshot(exchange: ccxt.binance, symbol: str, timeframe: str, limit: int,
                   regime_filter: bool = False) -> dict | None:
    """
    Fetch OHLCV and return a snapshot with all indicators for every strategy.
    limit must be >= 250 so EMA200 and BB20 have adequate warmup.
    Returns None on failure so the caller defaults to HOLD.
    """
    try:
        ohlcv = ccxt_call(exchange.fetch_ohlcv, symbol, timeframe=timeframe, limit=limit)
        if len(ohlcv) < 50:
            logger.warning("James Bond | %s | too few candles (%d), skipping", symbol, len(ohlcv))
            return None

        df = pd.DataFrame(ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")

        # Crossover indicators
        df["ema9"]   = _ema(df["close"], 9)
        df["ema21"]  = _ema(df["close"], 21)
        df["ema200"] = _ema(df["close"], 200)
        # Shared
        df["rsi"]    = _rsi(df["close"], 14)
        df["atr"]    = _atr(df, 14)
        # Mean-reversion indicators
        df["bb_mid"], df["bb_upper"], df["bb_lower"] = _bollinger(df["close"], 20, 2.0)
        # Trend-following indicators (no-lookahead Donchian)
        df["don55_high"], df["don20_low"] = _donchian(df["high"], df["low"], slow=55, fast=20)

        row   = df.iloc[-1]
        prev  = df.iloc[-2]
        prev2 = df.iloc[-3]

        snapshot = {
            # Identity
            "symbol":          symbol,
            "timestamp":       row["timestamp"],
            "close":           float(row["close"]),
            "atr":             float(row["atr"]),
            # Crossover strategy
            "ema9":            float(row["ema9"]),
            "ema21":           float(row["ema21"]),
            "ema200":          float(row["ema200"]),
            "ema9_prev":       float(prev["ema9"]),
            "ema21_prev":      float(prev["ema21"]),
            "ema9_prev2":      float(prev2["ema9"]),
            "ema21_prev2":     float(prev2["ema21"]),
            "rsi":             float(row["rsi"]),
            # Mean-reversion strategy
            "rsi_prev":        float(prev["rsi"]),
            "bb_middle":       float(row["bb_mid"]),
            "bb_upper":        float(row["bb_upper"]),
            "bb_lower":        float(row["bb_lower"]),
            # Trend-following strategy
            "donchian55_high": float(row["don55_high"]),
            "donchian20_low":  float(row["don20_low"]),
        }

        # Higher-timeframe regime filter: last CLOSED daily candle's EMA200
        if regime_filter:
            try:
                daily_ohlcv = ccxt_call(exchange.fetch_ohlcv, symbol, "1d", limit=250)
                if len(daily_ohlcv) >= 2:
                    ddf = pd.DataFrame(
                        daily_ohlcv,
                        columns=["timestamp", "open", "high", "low", "close", "volume"],
                    )
                    # iloc[-2] = last CLOSED daily candle (iloc[-1] is today's in-progress)
                    ddf["ema200_daily"] = _ema(ddf["close"], 200)
                    snapshot["daily_ema200"] = float(ddf.iloc[-2]["ema200_daily"])
                    logger.debug(
                        "James Bond | %s | daily_ema200=%.4f", symbol, snapshot["daily_ema200"]
                    )
            except Exception as exc:
                logger.warning("James Bond | %s | regime filter daily fetch failed: %s", symbol, exc)
        logger.debug(
            "James Bond | %s | close=%.4f ema200=%.4f rsi=%.2f "
            "bb_lower=%.4f don55=%.4f don20=%.4f",
            symbol, snapshot["close"], snapshot["ema200"], snapshot["rsi"],
            snapshot["bb_lower"], snapshot["donchian55_high"], snapshot["donchian20_low"],
        )
        return snapshot

    except Exception as exc:
        logger.error("James Bond | %s | fetch_snapshot failed: %s", symbol, exc)
        return None
