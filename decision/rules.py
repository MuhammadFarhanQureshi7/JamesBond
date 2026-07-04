"""Rule-based signal engine — PRIMARY decision source."""

import logging
import math

logger = logging.getLogger(__name__)

SIGNAL_BUY  = "BUY"
SIGNAL_SELL = "SELL"
SIGNAL_HOLD = "HOLD"


def evaluate(snapshot: dict) -> str:
    """
    EMA crossover + RSI filter + EMA200 trend filter + 2-candle confirmation.

    BUY:  EMA_fast crossed above EMA_slow 1 candle ago AND still above now
          AND RSI < 70  AND close > EMA200 (uptrend filter)
    SELL: EMA_fast crossed below EMA_slow 1 candle ago AND still below now
          OR RSI > 80
    HOLD: everything else (including suppressed BUYs below EMA200)

    Required snapshot keys:
        ema9, ema21, ema9_prev, ema21_prev, ema9_prev2, ema21_prev2
        rsi, ema200, close, symbol
    """
    symbol     = snapshot.get("symbol", "?")
    ema9       = snapshot.get("ema9")
    ema21      = snapshot.get("ema21")
    ema9_prev  = snapshot.get("ema9_prev")
    ema21_prev = snapshot.get("ema21_prev")
    ema9_prev2 = snapshot.get("ema9_prev2")
    ema21_prev2= snapshot.get("ema21_prev2")
    rsi        = snapshot.get("rsi")
    ema200     = snapshot.get("ema200")
    close      = snapshot.get("close")

    check_vals = (ema9, ema21, ema9_prev, ema21_prev, ema9_prev2, ema21_prev2, rsi, ema200, close)
    if any(v is None or math.isnan(v) for v in check_vals):
        logger.warning("James Bond | %s | NaN indicator — defaulting to HOLD", symbol)
        return SIGNAL_HOLD

    # 2-candle confirmation: crossover must have occurred at prev candle AND still hold now
    crossed_above = (ema9_prev2 <= ema21_prev2) and (ema9_prev > ema21_prev) and (ema9 > ema21)
    crossed_below = (ema9_prev2 >= ema21_prev2) and (ema9_prev < ema21_prev) and (ema9 < ema21)

    if crossed_above and rsi < 70:
        if close <= ema200:
            logger.info(
                "James Bond | %s | BUY suppressed: below EMA200 (close=%.4f ema200=%.4f)",
                symbol, close, ema200,
            )
            return SIGNAL_HOLD
        signal = SIGNAL_BUY
    elif crossed_below or rsi > 80:
        signal = SIGNAL_SELL
    else:
        signal = SIGNAL_HOLD

    logger.info(
        "James Bond | %s | rules signal=%s  ema9=%.4f ema21=%.4f rsi=%.2f ema200=%.4f",
        symbol, signal, ema9, ema21, rsi, ema200,
    )
    return signal
