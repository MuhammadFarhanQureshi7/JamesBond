"""
Mean-reversion strategy — same evaluate() interface as decision/rules.py.

BUY:  RSI(14) < 30  AND  close within 1% of lower Bollinger Band (20, 2.0)
      No EMA200 trend filter — mean reversion trades counter-trend by nature.

SELL: RSI crosses back above 50  OR  close touches/exceeds middle Bollinger Band
      ATR stop-loss is enforced by risk/guard.py, not here.

Required snapshot keys:
    close, rsi, rsi_prev, bb_lower, bb_middle, atr, symbol
"""

import logging
import math

logger = logging.getLogger(__name__)

SIGNAL_BUY  = "BUY"
SIGNAL_SELL = "SELL"
SIGNAL_HOLD = "HOLD"

BB_PROXIMITY_PCT = 0.01   # "within 1% of lower band"
RSI_OVERSOLD     = 30
RSI_EXIT         = 50


def evaluate(snapshot: dict) -> str:
    symbol    = snapshot.get("symbol", "?")
    close     = snapshot.get("close")
    rsi       = snapshot.get("rsi")
    rsi_prev  = snapshot.get("rsi_prev")
    bb_lower  = snapshot.get("bb_lower")
    bb_middle = snapshot.get("bb_middle")

    vals = (close, rsi, rsi_prev, bb_lower, bb_middle)
    if any(v is None or math.isnan(v) for v in vals):
        logger.warning("James Bond | %s | meanrev | NaN indicator — HOLD", symbol)
        return SIGNAL_HOLD

    # ── Entry ──────────────────────────────────────────────────────────────────
    near_lower_band = close <= bb_lower * (1 + BB_PROXIMITY_PCT)
    if rsi < RSI_OVERSOLD and near_lower_band:
        signal = SIGNAL_BUY

    # ── Exit ───────────────────────────────────────────────────────────────────
    elif rsi > RSI_EXIT and rsi_prev <= RSI_EXIT:
        signal = SIGNAL_SELL
        logger.info("James Bond | %s | meanrev | exit: RSI crossed above %d (%.2f)", symbol, RSI_EXIT, rsi)
    elif close >= bb_middle:
        signal = SIGNAL_SELL
        logger.info("James Bond | %s | meanrev | exit: price reached middle BB (%.4f >= %.4f)", symbol, close, bb_middle)
    else:
        signal = SIGNAL_HOLD

    if signal != SIGNAL_HOLD:
        logger.info(
            "James Bond | %s | meanrev signal=%s  rsi=%.2f close=%.4f bb_lower=%.4f bb_mid=%.4f",
            symbol, signal, rsi, close, bb_lower, bb_middle,
        )
    return signal
