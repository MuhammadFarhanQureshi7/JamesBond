"""Risk guard — final authority before any order is placed."""

import logging
from datetime import date

logger = logging.getLogger(__name__)

# Tracks daily P&L and open positions across cycles (in-process state).
_state = {
    "daily_pnl_pct": 0.0,
    "daily_date": None,
    "open_positions": {},   # symbol -> {"qty": float, "stop_loss": float}
    "halted": False,
    "halt_reason": "",
}


def _reset_daily_if_needed():
    today = date.today()
    if _state["daily_date"] != today:
        _state["daily_pnl_pct"] = 0.0
        _state["daily_date"] = today
        if _state["halted"]:
            # A new day clears the halt so the bot can resume.
            logger.info("James Bond | risk | new day (%s) — clearing daily halt", today)
            _state["halted"] = False
            _state["halt_reason"] = ""


def record_pnl(pnl_pct: float, symbol: str):
    """Call after a closed trade to update the daily P&L tracker."""
    _reset_daily_if_needed()
    _state["daily_pnl_pct"] += pnl_pct
    logger.info(
        "James Bond | %s | pnl recorded %.4f%%  daily_total=%.4f%%",
        symbol, pnl_pct * 100, _state["daily_pnl_pct"] * 100,
    )


def is_halted() -> tuple[bool, str]:
    return _state["halted"], _state["halt_reason"]


def approve_trade(
    signal: str,
    symbol: str,
    snapshot: dict,
    usdt_balance: float,
    cfg: dict,
) -> dict:
    """
    Evaluate a proposed trade against all risk rules.

    Returns:
        {
          "approved": bool,
          "reason": str,
          "qty": float,          # units to buy/sell (0 if not approved)
          "stop_loss_price": float,
        }
    """
    _reset_daily_if_needed()
    risk_cfg = cfg.get("risk", {})
    whitelist = risk_cfg.get("whitelist", [])
    max_pos = risk_cfg.get("max_open_positions", 2)
    max_size_pct = risk_cfg.get("max_position_size_pct", 0.02)
    sl_atr_mult = risk_cfg.get("stop_loss_atr_multiplier", 1.5)
    daily_halt_pct = risk_cfg.get("daily_loss_halt_pct", -0.03)

    reject = lambda reason: {  # noqa: E731
        "approved": False, "reason": reason, "qty": 0.0, "stop_loss_price": 0.0
    }

    # 1. Daily halt check
    if _state["halted"]:
        return reject(f"daily-halt: {_state['halt_reason']}")

    # 2. Check if daily loss threshold crossed
    if _state["daily_pnl_pct"] <= daily_halt_pct:
        _state["halted"] = True
        _state["halt_reason"] = (
            f"daily loss {_state['daily_pnl_pct']*100:.2f}% crossed "
            f"threshold {daily_halt_pct*100:.2f}%"
        )
        logger.critical(
            "James Bond | DAILY HALT — %s. Bot stopped for today.", _state["halt_reason"]
        )
        return reject(f"daily-halt: {_state['halt_reason']}")

    # 3. Whitelist
    if symbol not in whitelist:
        return reject(f"{symbol} not in whitelist")

    if signal == "HOLD":
        return reject("signal is HOLD — nothing to trade")

    # 4. Max open positions (only matters for BUY)
    if signal == "BUY":
        already_long = symbol in _state["open_positions"]
        if already_long:
            return reject(f"already have open position for {symbol}")
        if len(_state["open_positions"]) >= max_pos:
            return reject(f"max open positions ({max_pos}) reached")

    # 5. SELL without an open position is ignored
    if signal == "SELL" and symbol not in _state["open_positions"]:
        return reject(f"SELL signal but no open position for {symbol}")

    close = snapshot.get("close", 0.0)
    atr = snapshot.get("atr", 0.0)

    if close <= 0:
        return reject("invalid close price")
    if atr != atr or atr <= 0:   # NaN or zero
        return reject("invalid ATR — cannot set stop-loss")

    stop_loss_price = close - sl_atr_mult * atr if signal == "BUY" else 0.0

    # 6. Position size
    sizing_mode = risk_cfg.get("sizing_mode", "flat")
    if sizing_mode == "vol_target":
        target_risk_pct = risk_cfg.get("target_risk_pct", 0.00025)
        atr_pct = atr / close
        raw_pct = target_risk_pct / atr_pct if atr_pct > 0 else max_size_pct
        size_pct = max(0.005, min(0.03, raw_pct))
    else:
        size_pct = max_size_pct
    trade_value = usdt_balance * size_pct
    qty = trade_value / close

    logger.info(
        "James Bond | %s | risk guard APPROVED signal=%s qty=%.6f "
        "stop_loss=%.4f sizing=%s size_pct=%.2f%%",
        symbol, signal, qty, stop_loss_price, sizing_mode, size_pct * 100,
    )
    return {
        "approved": True,
        "reason": "ok",
        "qty": qty,
        "stop_loss_price": stop_loss_price,
    }


def register_open_position(symbol: str, qty: float, stop_loss: float):
    _state["open_positions"][symbol] = {"qty": qty, "stop_loss": stop_loss}
    logger.info("James Bond | %s | open position registered qty=%.6f sl=%.4f", symbol, qty, stop_loss)


def close_position(symbol: str):
    pos = _state["open_positions"].pop(symbol, None)
    if pos:
        logger.info("James Bond | %s | position closed", symbol)
    return pos


def open_positions() -> dict:
    return dict(_state["open_positions"])
