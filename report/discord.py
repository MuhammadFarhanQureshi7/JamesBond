"""Discord webhook reporting for James Bond. Failures are logged and swallowed."""

import logging
import os

import requests
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)

COLOR_GREEN  = 0x2ECC71   # positive / zero P&L
COLOR_RED    = 0xE74C3C   # negative P&L
COLOR_GREY   = 0x95A5A6   # neutral / status
COLOR_YELLOW = 0xF39C12   # warnings


def send_embed(title: str, fields: list[dict], color: int, footer: str = "") -> bool:
    """
    POST a Discord embed to the configured webhook.

    fields format: [{"name": str, "value": str, "inline": bool}, ...]
    Returns True if delivered, False on any failure.
    """
    webhook_url = os.getenv("DISCORD_WEBHOOK_URL")
    if not webhook_url:
        logger.warning("James Bond | discord | DISCORD_WEBHOOK_URL not set — skipping send")
        return False

    embed: dict = {"title": title, "color": color, "fields": fields}
    if footer:
        embed["footer"] = {"text": footer}

    payload = {"embeds": [embed]}

    try:
        resp = requests.post(webhook_url, json=payload, timeout=10)
        if resp.status_code in (200, 204):
            logger.debug("James Bond | discord | embed sent: %s", title)
            return True
        logger.warning(
            "James Bond | discord | unexpected status %d for '%s': %s",
            resp.status_code, title, resp.text[:200],
        )
        return False
    except requests.exceptions.Timeout:
        logger.error("James Bond | discord | timeout sending '%s'", title)
        return False
    except Exception as exc:
        logger.error("James Bond | discord | failed sending '%s': %s", title, exc)
        return False


def send_trade_alert(
    symbol: str,
    side: str,
    qty: float,
    price: float,
    stop_loss: float,
    reason: str,
) -> bool:
    """Compact embed sent immediately on every trade execution."""
    color = COLOR_GREEN if side == "BUY" else COLOR_RED
    sl_text = f"{stop_loss:.4f}" if stop_loss else "—"
    fields = [
        {"name": "Pair",      "value": symbol,          "inline": True},
        {"name": "Side",      "value": side,            "inline": True},
        {"name": "Qty",       "value": f"{qty:.6f}",    "inline": True},
        {"name": "Price",     "value": f"{price:.4f}",  "inline": True},
        {"name": "Stop-loss", "value": sl_text,         "inline": True},
        {"name": "Reason",    "value": reason,          "inline": False},
    ]
    return send_embed(f"James Bond | Trade Executed | {side} {symbol}", fields, color)


def send_startup(mode: str, pairs: list, interval_s: int) -> bool:
    fields = [
        {"name": "Mode",     "value": mode,                     "inline": True},
        {"name": "Pairs",    "value": ", ".join(pairs),         "inline": True},
        {"name": "Interval", "value": f"{interval_s}s / cycle", "inline": True},
    ]
    return send_embed("James Bond | Reporting for Duty", fields, COLOR_GREY)
