"""James Bond — crypto trading bot. Entry point."""

import logging
import sqlite3
import sys
import time
from datetime import date, datetime
from pathlib import Path

import yaml

import storage.db as db
from decision import rules
from decision import supervisor
from decision.strategies import meanrev, trendfollow
from execution import orders
from market.engine import build_exchange, fetch_snapshot
from report import event_brief
from report.daily import generate as daily_report
from report.discord import send_startup, send_trade_alert
from risk import guard

_STRATEGY_MAP = {
    "crossover":   rules.evaluate,
    "meanrev":     meanrev.evaluate,
    "trendfollow": trendfollow.evaluate,
}

# ── Logging setup ──────────────────────────────────────────────────────────────
Path("logs").mkdir(exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
    handlers=[
        logging.FileHandler("logs/bot.log", encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger(__name__)

BRIEFING_HOUR = 22   # local time hour to send daily Discord briefing


def load_config(path: str = "config.yaml") -> dict:
    with open(path) as fh:
        return yaml.safe_load(fh)


def get_usdt_balance(exchange) -> float:
    try:
        balance = exchange.fetch_balance()
        return float(balance["USDT"]["free"])
    except Exception as exc:
        logger.error("James Bond | could not fetch USDT balance: %s", exc)
        return 0.0


def _get_current_prices(exchange, symbols: list[str]) -> dict:
    prices = {}
    for sym in symbols:
        try:
            ticker = exchange.fetch_ticker(sym)
            prices[sym] = float(ticker["last"])
        except Exception:
            pass
    return prices


def _fire_daily_briefing(exchange, cfg: dict, label: str = "scheduled"):
    """Compile and send the daily briefing to console + Discord."""
    logger.info("James Bond | daily briefing triggered (%s)", label)
    usdt = get_usdt_balance(exchange)
    open_pos = guard.open_positions()
    prices = _get_current_prices(exchange, list(open_pos.keys()))
    report_text = daily_report(
        open_positions=open_pos,
        usdt_balance=usdt,
        current_prices=prices,
    )
    print("\n" + report_text)


def run_cycle(exchange, cfg: dict, cycle: int):
    pairs = cfg.get("pairs", [])
    candle_cfg = cfg.get("candles", {})
    timeframe = candle_cfg.get("timeframe", "4h")
    limit = candle_cfg.get("limit", 250)
    strategy_name = cfg.get("bot", {}).get("strategy", "crossover")
    decision_mode = cfg.get("bot", {}).get("decision_mode", "rules")
    strategy_fn = _STRATEGY_MAP.get(strategy_name, rules.evaluate)
    regime_filter = cfg.get("strategy_options", {}).get("regime_filter", False)

    halted, halt_reason = guard.is_halted()
    if halted:
        logger.warning("James Bond | cycle %d | HALTED — %s", cycle, halt_reason)
        return

    usdt_balance = get_usdt_balance(exchange)
    logger.info("James Bond | cycle %d | USDT balance: %.4f", cycle, usdt_balance)

    for symbol in pairs:
        logger.info("James Bond | cycle %d | processing %s", cycle, symbol)

        # ── 1. Fetch market data ───────────────────────────────────────────────
        snapshot = fetch_snapshot(exchange, symbol, timeframe, limit, regime_filter=regime_filter)
        if snapshot is None:
            logger.warning("James Bond | cycle %d | %s | fetch failed → HOLD", cycle, symbol)
            db.log_signal({"symbol": symbol}, "HOLD")
            continue

        # ── 2. Strategy signal ────────────────────────────────────────────────
        signal = strategy_fn(snapshot)
        hold_reason = snapshot.get("_hold_reason", "") if signal == "HOLD" else ""
        db.log_signal(snapshot, signal, reason=hold_reason)
        reason_tag = f": {hold_reason}" if hold_reason else ""
        logger.info(
            "James Bond | cycle %d | %s | signal: %s [%s%s]",
            cycle, symbol, signal, strategy_name, reason_tag,
        )

        if signal == "HOLD":
            continue

        # ── 3. Supervisor review (hybrid mode only; fail-open) ─────────────────
        if decision_mode == "hybrid":
            events = event_brief.load_cache()
            sv_verdict = supervisor.consult(signal, snapshot, events)
        else:
            sv_verdict = {"action": "approve", "reason": "rules-mode: supervisor bypassed"}

        db.log_supervisor(symbol, signal, sv_verdict["action"], sv_verdict["reason"])
        sv_action = sv_verdict["action"]

        if sv_action == "veto":
            logger.info(
                "James Bond | cycle %d | %s | supervisor VETO: %s",
                cycle, symbol, sv_verdict["reason"],
            )
            db.log_veto(symbol, signal, "supervisor", sv_verdict["reason"])
            continue

        size_mult = 0.5 if sv_action == "reduce" else 1.0
        if sv_action == "reduce":
            logger.info(
                "James Bond | cycle %d | %s | supervisor REDUCE (half size): %s",
                cycle, symbol, sv_verdict["reason"],
            )

        # ── 4. Risk guard ──────────────────────────────────────────────────────
        risk_result = guard.approve_trade(signal, symbol, snapshot, usdt_balance, cfg)
        if not risk_result["approved"]:
            logger.info(
                "James Bond | cycle %d | %s | risk VETO: %s",
                cycle, symbol, risk_result["reason"],
            )
            db.log_veto(symbol, signal, "risk", risk_result["reason"])
            continue

        qty = risk_result["qty"] * size_mult
        stop_loss = risk_result["stop_loss_price"]

        # ── 5. Execute ─────────────────────────────────────────────────────────
        if signal == "BUY":
            fill = orders.place_buy(exchange, symbol, qty, stop_loss)
            if fill is None:
                logger.error("James Bond | cycle %d | %s | BUY order failed → keeping HOLD", cycle, symbol)
                continue
            avg_price = fill.get("avg_price", snapshot["close"])
            trade_id = db.open_trade(symbol, "BUY", fill["qty"], avg_price, stop_loss)
            guard.register_open_position(symbol, fill["qty"], stop_loss)
            logger.info(
                "James Bond | cycle %d | %s | BUY executed trade_id=%d price=%.4f sl=%.4f",
                cycle, symbol, trade_id, avg_price, stop_loss,
            )
            send_trade_alert(
                symbol=symbol,
                side="BUY",
                qty=fill["qty"],
                price=avg_price,
                stop_loss=stop_loss,
                reason=(
                    f"strategy={strategy_name} | cycle {cycle} | "
                    f"supervisor={sv_action}: {sv_verdict['reason']}"
                ),
            )

        elif signal == "SELL":
            pos = guard.open_positions().get(symbol)
            if pos is None:
                logger.info("James Bond | cycle %d | %s | SELL but no tracked position", cycle, symbol)
                continue
            fill = orders.place_sell(exchange, symbol, pos["qty"])
            if fill is None:
                logger.error("James Bond | cycle %d | %s | SELL order failed", cycle, symbol)
                continue
            avg_price = fill.get("avg_price", snapshot["close"])
            trade_id = db.get_open_trade_id(symbol)

            pnl_usdt = 0.0
            if trade_id:
                con = sqlite3.connect("trades.db")
                con.row_factory = sqlite3.Row
                row = con.execute("SELECT entry_price, qty FROM trades WHERE id=?", (trade_id,)).fetchone()
                con.close()
                if row:
                    entry = row["entry_price"] or snapshot["close"]
                    pnl_usdt = (avg_price - entry) * pos["qty"]
                    pnl_pct  = (avg_price - entry) / entry if entry else 0.0
                    db.close_trade(trade_id, avg_price, pnl_usdt, pnl_pct)
                    guard.record_pnl(pnl_pct, symbol)
                    logger.info(
                        "James Bond | cycle %d | %s | SELL closed trade_id=%d pnl=%.4f USDT (%.2f%%)",
                        cycle, symbol, trade_id, pnl_usdt, pnl_pct * 100,
                    )

            guard.close_position(symbol)
            send_trade_alert(
                symbol=symbol,
                side="SELL",
                qty=pos["qty"],
                price=avg_price,
                stop_loss=0.0,
                reason=(
                    f"strategy={strategy_name} exit | pnl {pnl_usdt:+.4f} USDT | cycle {cycle} | "
                    f"supervisor={sv_action}: {sv_verdict['reason']}"
                ),
            )


def main():
    logger.info("James Bond | starting up")
    cfg = load_config()
    bot_cfg        = cfg.get("bot", {})
    cycle_interval = bot_cfg.get("cycle_interval_seconds", 60)
    strategy_name  = bot_cfg.get("strategy", "crossover")
    pairs          = cfg.get("pairs", [])
    timeframe      = cfg.get("candles", {}).get("timeframe", "4h")
    regime_filter  = cfg.get("strategy_options", {}).get("regime_filter", False)
    sizing_mode    = cfg.get("risk", {}).get("sizing_mode", "flat")

    db.init()
    exchange = build_exchange()

    regime_str = "on" if regime_filter else "off"
    logger.info(
        "James Bond | config loaded | pairs=%s interval=%ds "
        "strategy=%s tf=%s regime_filter=%s sizing=%s",
        pairs, cycle_interval, strategy_name, timeframe, regime_str, sizing_mode,
    )

    # Startup Discord embed
    send_startup(
        mode=f"strategy={strategy_name} tf={timeframe} regime={regime_str} sizing={sizing_mode}",
        pairs=pairs,
        interval_s=cycle_interval,
    )

    last_briefing_date: date | None = None
    last_event_fetch_date: date | None = None
    cycle = 0

    try:
        while True:
            cycle += 1
            now = datetime.now()

            # ── Daily event brief (once per day after 08:00) ──────────────────
            if event_brief.should_refresh(last_event_fetch_date):
                last_event_fetch_date = date.today()
                logger.info("James Bond | event brief refresh triggered")
                event_brief.fetch_and_cache()

            # ── Scheduled 22:00 daily briefing (once per day) ─────────────────
            if now.hour == BRIEFING_HOUR and last_briefing_date != now.date():
                last_briefing_date = now.date()
                _fire_daily_briefing(exchange, cfg, label="22:00 scheduled")

            logger.info("James Bond | ── cycle %d start ──────────────────", cycle)
            try:
                run_cycle(exchange, cfg, cycle)
            except Exception as exc:
                logger.exception("James Bond | cycle %d | unhandled error → HOLD: %s", cycle, exc)

            logger.info("James Bond | cycle %d complete | sleeping %ds", cycle, cycle_interval)
            time.sleep(cycle_interval)

    except KeyboardInterrupt:
        logger.info("James Bond | shut down by user")
        _fire_daily_briefing(exchange, cfg, label="shutdown")


if __name__ == "__main__":
    main()
