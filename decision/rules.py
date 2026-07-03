"""Rule-based signal engine — PRIMARY decision source."""

import logging
import math

logger = logging.getLogger(__name__)

SIGNAL_BUY = "BUY"
SIGNAL_SELL = "SELL"
SIGNAL_HOLD = "HOLD"


def evaluate(snapshot: dict) -> str:
    """
    EMA crossover + RSI filter rules.

    BUY:  EMA9 crosses above EMA21 AND RSI < 70
    SELL: EMA9 crosses below EMA21 OR RSI > 80
    HOLD: everything else
    """
    symbol = snapshot.get("symbol", "?")

    ema9 = snapshot.get("ema9")
    ema21 = snapshot.get("ema21")
    ema9_prev = snapshot.get("ema9_prev")
    ema21_prev = snapshot.get("ema21_prev")
    rsi = snapshot.get("rsi")

    # Guard against NaN indicators (insufficient warmup data)
    if any(math.isnan(v) for v in (ema9, ema21, ema9_prev, ema21_prev, rsi)):
        logger.warning("James Bond | %s | NaN indicator — defaulting to HOLD", symbol)
        return SIGNAL_HOLD

    crossed_above = (ema9_prev <= ema21_prev) and (ema9 > ema21)
    crossed_below = (ema9_prev >= ema21_prev) and (ema9 < ema21)

    if crossed_above and rsi < 70:
        signal = SIGNAL_BUY
    elif crossed_below or rsi > 80:
        signal = SIGNAL_SELL
    else:
        signal = SIGNAL_HOLD

    logger.info(
        "James Bond | %s | rules signal=%s  ema9=%.4f ema21=%.4f rsi=%.2f",
        symbol, signal, ema9, ema21, rsi,
    )
    return signal
