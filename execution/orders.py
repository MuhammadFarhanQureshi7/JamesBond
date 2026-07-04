"""Order execution: market orders with stop-loss, fill confirmation."""

import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ccxt

from market.retry import ccxt_call

logger = logging.getLogger(__name__)


def place_buy(exchange: ccxt.binance, symbol: str, qty: float, stop_loss_price: float) -> dict | None:
    """
    Place a market BUY and attach a stop-loss sell order.
    Returns the fill info dict, or None on failure.
    """
    try:
        order = exchange.create_market_buy_order(symbol, qty)
        fill = _confirm_fill(exchange, symbol, order["id"])
        logger.info(
            "James Bond | %s | BUY filled id=%s qty=%.6f avg=%.4f",
            symbol, order["id"], fill.get("filled", qty), fill.get("average", 0),
        )

        # Attach stop-loss (stop-market sell)
        sl_order = exchange.create_order(
            symbol,
            "STOP_MARKET",
            "sell",
            qty,
            params={"stopPrice": stop_loss_price, "closePosition": False},
        )
        logger.info(
            "James Bond | %s | stop-loss placed id=%s trigger=%.4f",
            symbol, sl_order["id"], stop_loss_price,
        )
        return {
            "entry_order": fill,
            "stop_loss_order": sl_order,
            "qty": fill.get("filled", qty),
            "avg_price": fill.get("average", 0),
            "stop_loss_price": stop_loss_price,
        }

    except Exception as exc:
        logger.error("James Bond | %s | place_buy failed: %s", symbol, exc)
        return None


def place_sell(exchange: ccxt.binance, symbol: str, qty: float) -> dict | None:
    """
    Place a market SELL to close a long position.
    Returns fill info dict, or None on failure.
    """
    try:
        order = exchange.create_market_sell_order(symbol, qty)
        fill = _confirm_fill(exchange, symbol, order["id"])
        logger.info(
            "James Bond | %s | SELL filled id=%s qty=%.6f avg=%.4f",
            symbol, order["id"], fill.get("filled", qty), fill.get("average", 0),
        )
        return {
            "exit_order": fill,
            "qty": fill.get("filled", qty),
            "avg_price": fill.get("average", 0),
        }

    except Exception as exc:
        logger.error("James Bond | %s | place_sell failed: %s", symbol, exc)
        return None


def _confirm_fill(exchange: ccxt.binance, symbol: str, order_id: str) -> dict:
    """Fetch order by id to confirm fill details. Falls back to empty dict on error."""
    try:
        return ccxt_call(exchange.fetch_order, order_id, symbol)
    except Exception as exc:
        logger.warning("James Bond | %s | could not confirm fill for %s: %s", symbol, order_id, exc)
        return {}
