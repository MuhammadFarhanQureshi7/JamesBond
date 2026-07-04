"""Daily report — console summary + Discord embed."""

import logging
import sqlite3
from datetime import date
from pathlib import Path

from report.discord import COLOR_GREEN, COLOR_RED, send_embed

logger = logging.getLogger(__name__)
DB_PATH = Path("trades.db")


def _query(target_date: str) -> dict:
    """Pull all day's stats from the DB. Returns empty-safe dict."""
    if not DB_PATH.exists():
        return {}

    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row

    trades  = con.execute("SELECT * FROM trades WHERE DATE(datetime(ts_open, 'localtime'))=?", (target_date,)).fetchall()
    signals = con.execute(
        "SELECT signal, COUNT(*) as cnt FROM signals WHERE DATE(datetime(ts, 'localtime'))=? GROUP BY signal",
        (target_date,),
    ).fetchall()
    vetoes  = con.execute(
        "SELECT COUNT(*) as cnt FROM vetoes WHERE DATE(datetime(ts, 'localtime'))=?", (target_date,)
    ).fetchone()
    con.close()

    closed   = [t for t in trades if t["status"] in ("closed", "stopped")]
    wins     = [t for t in closed if (t["pnl_usdt"] or 0) > 0]
    total_pnl = sum((t["pnl_usdt"] or 0) for t in closed)

    return {
        "total_trades": len(trades),
        "closed": len(closed),
        "wins": len(wins),
        "losses": len(closed) - len(wins),
        "total_pnl": total_pnl,
        "signals": {row["signal"]: row["cnt"] for row in signals},
        "vetoes": vetoes["cnt"] if vetoes else 0,
    }


def generate(
    target_date: date | None = None,
    open_positions: dict | None = None,
    usdt_balance: float | None = None,
    current_prices: dict | None = None,
) -> str:
    """
    Build and return the console report string.
    Also fires the Discord embed as a side-effect.

    open_positions  — guard.open_positions() snapshot, keyed by symbol
    current_prices  — {symbol: float} for unrealized P&L; omitted if unavailable
    """
    target_date = target_date or date.today()
    date_str    = target_date.isoformat()
    stats       = _query(date_str)
    open_positions  = open_positions or {}
    current_prices  = current_prices or {}

    # ── Console report (unchanged format) ────────────────────────────────────
    total_pnl  = stats.get("total_pnl", 0.0)
    closed     = stats.get("closed", 0)
    wins       = stats.get("wins", 0)
    losses     = stats.get("losses", 0)
    sig        = stats.get("signals", {})
    vetoes     = stats.get("vetoes", 0)

    lines = [
        "=" * 56,
        f"  James Bond | Daily Report | {date_str}",
        "=" * 56,
        f"  Trades total : {stats.get('total_trades', 0)}",
        f"  Closed       : {closed}  (wins: {wins}, losses: {losses})",
        f"  Total P&L    : {total_pnl:+.4f} USDT",
        f"  Signals      : BUY={sig.get('BUY',0)}  "
        f"SELL={sig.get('SELL',0)}  HOLD={sig.get('HOLD',0)}",
        f"  Vetoes       : {vetoes}",
        "=" * 56,
    ]
    report = "\n".join(lines)
    logger.info("James Bond | daily report generated for %s", date_str)

    # ── Discord embed ─────────────────────────────────────────────────────────
    _send_discord(date_str, stats, open_positions, usdt_balance, current_prices)

    return report


def _send_discord(
    date_str: str,
    stats: dict,
    open_positions: dict,
    usdt_balance: float | None,
    current_prices: dict,
):
    total_pnl = stats.get("total_pnl", 0.0)
    closed    = stats.get("closed", 0)
    wins      = stats.get("wins", 0)
    losses    = stats.get("losses", 0)
    sig       = stats.get("signals", {})

    win_rate = f"{wins/closed*100:.0f}%" if closed > 0 else "—"

    # Unrealized P&L for open positions
    unreal_lines = []
    for sym, pos in open_positions.items():
        price = current_prices.get(sym)
        if price and pos.get("qty"):
            # We don't have the entry price here; show mark price + qty
            unreal_lines.append(f"{sym}: {pos['qty']:.6f} @ mark {price:.4f}")
        else:
            unreal_lines.append(f"{sym}: {pos.get('qty', '?'):.6f} (price unavailable)")
    open_pos_text = "\n".join(unreal_lines) if unreal_lines else "None"

    balance_text = f"{usdt_balance:.4f} USDT" if usdt_balance is not None else "—"

    fields = [
        {
            "name": "Total P&L",
            "value": f"`{total_pnl:+.4f} USDT`",
            "inline": True,
        },
        {
            "name": "Trades Closed",
            "value": f"{closed} (W {wins} / L {losses} · {win_rate})",
            "inline": True,
        },
        {
            "name": "Signals",
            "value": (
                f"BUY `{sig.get('BUY', 0)}`  "
                f"SELL `{sig.get('SELL', 0)}`  "
                f"HOLD `{sig.get('HOLD', 0)}`"
            ),
            "inline": False,
        },
        {
            "name": "Vetoes",
            "value": str(stats.get("vetoes", 0)),
            "inline": True,
        },
        {
            "name": "USDT Balance",
            "value": balance_text,
            "inline": True,
        },
        {
            "name": "Open Positions",
            "value": open_pos_text,
            "inline": False,
        },
    ]

    color = COLOR_GREEN if total_pnl >= 0 else COLOR_RED
    send_embed(
        title=f"James Bond | Daily Briefing | {date_str}",
        fields=fields,
        color=color,
        footer="Shaken, not stirred.",
    )
