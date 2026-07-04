"""
Trend-following strategy (Donchian breakout) — same evaluate() interface.

BUY:  close breaks above the 55-candle Donchian high (max of prev 55 highs)
      AND close > EMA200 (uptrend confirmation)
EXIT: close breaks below the 20-candle Donchian low (min of prev 20 lows)
      ATR stop-loss is the hard backstop via risk/guard.py.

Trades rarely by design — only fires on genuine breakouts in established trends.

Required snapshot keys:
    close, ema200, donchian55_high, donchian20_low, symbol
"""

import logging
import math

logger = logging.getLogger(__name__)

SIGNAL_BUY  = "BUY"
SIGNAL_SELL = "SELL"
SIGNAL_HOLD = "HOLD"


def evaluate(snapshot: dict) -> str:
    symbol       = snapshot.get("symbol", "?")
    close        = snapshot.get("close")
    ema200       = snapshot.get("ema200")
    don55_high   = snapshot.get("donchian55_high")
    don20_low    = snapshot.get("donchian20_low")

    if any(v is None or math.isnan(v) for v in (close, ema200, don55_high, don20_low)):
        logger.debug("James Bond | %s | trendfollow | NaN indicator — HOLD", symbol)
        snapshot["_hold_reason"] = "indicators not ready"
        return SIGNAL_HOLD

    if close > don55_high and close > ema200:
        daily_ema200 = snapshot.get("daily_ema200")
        if daily_ema200 is not None and not math.isnan(daily_ema200) and close <= daily_ema200:
            logger.info(
                "James Bond | %s | trendfollow BUY suppressed: close=%.4f <= daily_ema200=%.4f",
                symbol, close, daily_ema200,
            )
            snapshot["_hold_reason"] = "suppressed below daily EMA200"
            return SIGNAL_HOLD
        logger.info(
            "James Bond | %s | trendfollow BUY  close=%.4f > don55=%.4f, ema200=%.4f",
            symbol, close, don55_high, ema200,
        )
        return SIGNAL_BUY

    if close < don20_low:
        logger.info(
            "James Bond | %s | trendfollow SELL close=%.4f < don20=%.4f",
            symbol, close, don20_low,
        )
        return SIGNAL_SELL

    snapshot["_hold_reason"] = "no breakout"
    return SIGNAL_HOLD
