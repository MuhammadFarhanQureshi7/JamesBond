"""James Bond — crypto trading bot. Entry point."""

import logging
import sqlite3
import sys
import time
import traceback
from collections import deque
from datetime import date, datetime
from pathlib import Path

import yaml

import storage.db as db
from decision import rules, supervisor
from decision.strategies import meanrev, trendfollow
from execution import orders
from market.engine import build_exchange, fetch_snapshot
from market.retry import ccxt_call
from report import event_brief
from report.daily import generate as daily_report
from report.discord import (
    COLOR_RED, COLOR_YELLOW, COLOR_GREY,
    send_embed, send_startup, send_trade_alert,
)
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

BRIEFING_HOUR    = 22        # local time hour for daily briefing
HEARTBEAT_EVERY  = 6 * 3600  # seconds between heartbeat embeds
MAX_RESTARTS     = 5          # crash-loop threshold
RESTART_WINDOW_S = 600        # window for counting restarts (10 min)
CRASH_DELAY_S    = 30         # wait before restarting after a crash


def load_config(path: str = "config.yaml") -> dict:
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def get_usdt_balance(exchange) -> float:
    try:
        balance = ccxt_call(exchange.fetch_balance)
        return float(balance["USDT"]["free"])
    except Exception as exc:
        logger.error("James Bond | could not fetch USDT balance: %s", exc)
        return 0.0


def _get_current_prices(exchange, symbols: list[str]) -> dict:
    prices = {}
    for sym in symbols:
        try:
            ticker = ccxt_call(exchange.fetch_ticker, sym)
            prices[sym] = float(ticker["last"])
        except Exception:
            pass
    return prices


def reconcile_state(exchange, pairs: list):
    """
    On startup: compare DB open positions against exchange spot balances.
    Exchange is ground truth.
    - If exchange holds < 10% of the DB qty → stop-loss fired offline → mark stopped.
    - Otherwise → restore the position in the risk guard in-memory state.
    Sends a Discord embed describing every adjustment made.
    """
    open_trades = db.get_open_positions()
    if not open_trades:
        logger.info("James Bond | reconcile | no open positions in DB")
        return

    try:
        balance = ccxt_call(exchange.fetch_balance)
    except Exception as exc:
        logger.warning("James Bond | reconcile | could not fetch balance: %s — skipping", exc)
        return

    adjustments = []
    for trade in open_trades:
        symbol   = trade["symbol"]
        base     = symbol.split("/")[0]          # "BTC" from "BTC/USDT"
        db_qty   = trade["qty"]
        exch_qty = float((balance.get(base) or {}).get("total", 0))

        if exch_qty < db_qty * 0.1:
            # Stop fired or sold while offline — trust exchange
            sl_price = trade.get("stop_loss") or trade.get("entry_price") or 0.0
            entry    = trade.get("entry_price") or sl_price or 1.0
            pnl_usdt = (sl_price - entry) * db_qty
            pnl_pct  = (sl_price - entry) / entry if entry else 0.0
            db.close_trade(trade["id"], sl_price, pnl_usdt, pnl_pct, status="stopped")
            guard.record_pnl(pnl_pct, symbol)
            logger.warning(
                "James Bond | reconcile | %s stop filled offline "
                "(exchange %.6f < db %.6f) — marked stopped at SL %.4f",
                symbol, exch_qty, db_qty, sl_price,
            )
            adjustments.append({
                "symbol": symbol, "db_qty": db_qty,
                "exch_qty": exch_qty, "sl_price": sl_price,
            })
        else:
            # Still open — restore in guard
            guard.register_open_position(symbol, db_qty, trade.get("stop_loss", 0))
            logger.info(
                "James Bond | reconcile | %s restored qty=%.6f sl=%.4f",
                symbol, db_qty, trade.get("stop_loss", 0),
            )

    if adjustments:
        fields = [
            {
                "name": r["symbol"],
                "value": (
                    f"Stop filled offline — marked stopped\n"
                    f"DB qty: {r['db_qty']:.6f} | Exchange: {r['exch_qty']:.6f} | "
                    f"SL est: {r['sl_price']:.4f}"
                ),
                "inline": False,
            }
            for r in adjustments
        ]
        send_embed(
            "James Bond | State Reconciliation",
            fields, COLOR_RED,
            footer="Exchange trusted over DB.",
        )
    else:
        logger.info("James Bond | reconcile | all positions consistent")


def _fire_daily_briefing(exchange, cfg: dict, label: str = "scheduled"):
    logger.info("James Bond | daily briefing triggered (%s)", label)
    usdt     = get_usdt_balance(exchange)
    open_pos = guard.open_positions()
    prices   = _get_current_prices(exchange, list(open_pos.keys()))
    report_text = daily_report(open_positions=open_pos, usdt_balance=usdt, current_prices=prices)
    print("\n" + report_text)


def _fire_heartbeat(exchange, uptime_start: datetime, cycle: int, last_event_date):
    uptime = datetime.now() - uptime_start
    h, rem = divmod(int(uptime.total_seconds()), 3600)
    m      = rem // 60
    usdt     = get_usdt_balance(exchange)
    open_pos = guard.open_positions()
    pos_text = (
        "\n".join(f"{s}: {p['qty']:.4f}" for s, p in open_pos.items())
        or "None"
    )
    ev_text = last_event_date.isoformat() if last_event_date else "never"
    fields = [
        {"name": "Uptime",           "value": f"{h}h {m}m", "inline": True},
        {"name": "Cycles",           "value": str(cycle),   "inline": True},
        {"name": "USDT Balance",     "value": f"{usdt:.2f} USDT", "inline": True},
        {"name": "Open Positions",   "value": pos_text,     "inline": False},
        {"name": "Last Event Brief", "value": ev_text,      "inline": True},
    ]
    send_embed("James Bond | Heartbeat", fields, COLOR_GREY, footer="Still in the field.")
    logger.info("James Bond | heartbeat | uptime=%dh%dm cycles=%d", h, m, cycle)


def run_cycle(exchange, cfg: dict, cycle: int) -> bool:
    """
    Runs one full cycle for all pairs.
    Returns True if at least one pair fetch succeeded;
    False if every pair had a data fetch failure (network issue).
    """
    pairs         = cfg.get("pairs", [])
    candle_cfg    = cfg.get("candles", {})
    timeframe     = candle_cfg.get("timeframe", "4h")
    limit         = candle_cfg.get("limit", 250)
    strategy_name = cfg.get("bot", {}).get("strategy", "crossover")
    decision_mode = cfg.get("bot", {}).get("decision_mode", "rules")
    strategy_fn   = _STRATEGY_MAP.get(strategy_name, rules.evaluate)
    regime_filter = cfg.get("strategy_options", {}).get("regime_filter", False)

    halted, halt_reason = guard.is_halted()
    if halted:
        logger.warning("James Bond | cycle %d | HALTED — %s", cycle, halt_reason)
        return True  # not a network failure

    usdt_balance = get_usdt_balance(exchange)
    logger.info("James Bond | cycle %d | USDT balance: %.4f", cycle, usdt_balance)

    any_fetch_ok = False
    for symbol in pairs:
        logger.info("James Bond | cycle %d | processing %s", cycle, symbol)

        # ── 1. Fetch market data ───────────────────────────────────────────────
        snapshot = fetch_snapshot(exchange, symbol, timeframe, limit, regime_filter=regime_filter)
        if snapshot is None:
            logger.warning("James Bond | cycle %d | %s | fetch failed → HOLD", cycle, symbol)
            db.log_signal({"symbol": symbol}, "HOLD")
            continue
        any_fetch_ok = True

        # ── 2. Strategy signal ────────────────────────────────────────────────
        signal      = strategy_fn(snapshot)
        hold_reason = snapshot.get("_hold_reason", "") if signal == "HOLD" else ""
        db.log_signal(snapshot, signal, reason=hold_reason)
        reason_tag  = f": {hold_reason}" if hold_reason else ""
        logger.info(
            "James Bond | cycle %d | %s | signal: %s [%s%s]",
            cycle, symbol, signal, strategy_name, reason_tag,
        )

        if signal == "HOLD":
            continue

        # ── 3. Supervisor review (hybrid mode only; fail-open) ─────────────────
        if decision_mode == "hybrid":
            events     = event_brief.load_cache()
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

        qty       = risk_result["qty"] * size_mult
        stop_loss = risk_result["stop_loss_price"]
        sv_tag    = f"supervisor={sv_action}: {sv_verdict['reason']}"

        # ── 5. Execute ─────────────────────────────────────────────────────────
        if signal == "BUY":
            fill = orders.place_buy(exchange, symbol, qty, stop_loss)
            if fill is None:
                logger.error(
                    "James Bond | cycle %d | %s | BUY order failed → keeping HOLD", cycle, symbol
                )
                continue
            avg_price = fill.get("avg_price", snapshot["close"])
            trade_id  = db.open_trade(symbol, "BUY", fill["qty"], avg_price, stop_loss)
            guard.register_open_position(symbol, fill["qty"], stop_loss)
            logger.info(
                "James Bond | cycle %d | %s | BUY executed trade_id=%d price=%.4f sl=%.4f",
                cycle, symbol, trade_id, avg_price, stop_loss,
            )
            send_trade_alert(
                symbol=symbol, side="BUY", qty=fill["qty"],
                price=avg_price, stop_loss=stop_loss,
                reason=f"strategy={strategy_name} | cycle {cycle} | {sv_tag}",
            )

        elif signal == "SELL":
            pos = guard.open_positions().get(symbol)
            if pos is None:
                logger.info(
                    "James Bond | cycle %d | %s | SELL but no tracked position", cycle, symbol
                )
                continue
            fill = orders.place_sell(exchange, symbol, pos["qty"])
            if fill is None:
                logger.error("James Bond | cycle %d | %s | SELL order failed", cycle, symbol)
                continue
            avg_price = fill.get("avg_price", snapshot["close"])
            trade_id  = db.get_open_trade_id(symbol)
            pnl_usdt  = 0.0
            if trade_id:
                con = sqlite3.connect("trades.db")
                con.row_factory = sqlite3.Row
                row = con.execute(
                    "SELECT entry_price, qty FROM trades WHERE id=?", (trade_id,)
                ).fetchone()
                con.close()
                if row:
                    entry    = row["entry_price"] or snapshot["close"]
                    pnl_usdt = (avg_price - entry) * pos["qty"]
                    pnl_pct  = (avg_price - entry) / entry if entry else 0.0
                    db.close_trade(trade_id, avg_price, pnl_usdt, pnl_pct)
                    guard.record_pnl(pnl_pct, symbol)
                    logger.info(
                        "James Bond | cycle %d | %s | SELL closed trade_id=%d "
                        "pnl=%.4f USDT (%.2f%%)",
                        cycle, symbol, trade_id, pnl_usdt, pnl_pct * 100,
                    )
            guard.close_position(symbol)
            send_trade_alert(
                symbol=symbol, side="SELL", qty=pos["qty"],
                price=avg_price, stop_loss=0.0,
                reason=(
                    f"strategy={strategy_name} exit | pnl {pnl_usdt:+.4f} USDT | "
                    f"cycle {cycle} | {sv_tag}"
                ),
            )

    return any_fetch_ok


def _run_loop(exchange, cfg: dict, state: dict):
    """
    Inner cycle loop. Extracted so crash restarts can resume with preserved state.
    Exits only via KeyboardInterrupt (clean shutdown) or unhandled exception (crash restart).
    """
    cycle_interval = cfg.get("bot", {}).get("cycle_interval_seconds", 60)

    while True:
        state["cycle"] += 1
        cycle = state["cycle"]
        now   = datetime.now()

        # ── Daily event brief (first cycle at or after 08:00 local) ──────────
        if event_brief.should_refresh(state["last_event_fetch_date"]):
            state["last_event_fetch_date"] = date.today()
            logger.info("James Bond | event brief refresh triggered")
            try:
                event_brief.fetch_and_cache()
            except Exception as exc:
                logger.warning("James Bond | event brief error: %s", exc)

        # ── 22:00 daily briefing (local time) ─────────────────────────────────
        if now.hour == BRIEFING_HOUR and state["last_briefing_date"] != now.date():
            state["last_briefing_date"] = now.date()
            try:
                _fire_daily_briefing(exchange, cfg, "22:00 scheduled")
            except Exception as exc:
                logger.warning("James Bond | daily briefing error: %s", exc)

        # ── 6-hour heartbeat ──────────────────────────────────────────────────
        if (now - state["last_heartbeat_dt"]).total_seconds() >= HEARTBEAT_EVERY:
            state["last_heartbeat_dt"] = now
            try:
                _fire_heartbeat(
                    exchange, state["uptime_start"], cycle, state["last_event_fetch_date"]
                )
            except Exception as exc:
                logger.warning("James Bond | heartbeat error: %s", exc)

        # ── Cycle ─────────────────────────────────────────────────────────────
        logger.info("James Bond | ── cycle %d start ──────────────────", cycle)
        try:
            fetch_ok = run_cycle(exchange, cfg, cycle)
            if fetch_ok:
                state["consecutive_skips"] = 0
            else:
                state["consecutive_skips"] += 1
                logger.warning(
                    "James Bond | cycle %d | all fetches failed (consecutive skips: %d)",
                    cycle, state["consecutive_skips"],
                )
                if state["consecutive_skips"] >= 3:
                    send_embed(
                        "James Bond | Network Warning",
                        [{"name": "Consecutive skipped cycles",
                          "value": str(state["consecutive_skips"]), "inline": True},
                         {"name": "Status", "value": "No market data received — check connectivity.",
                          "inline": False}],
                        COLOR_YELLOW,
                        footer=f"Bot is still running but blind. Last data was {state['consecutive_skips']} cycles ago.",
                    )
        except Exception as exc:
            logger.exception("James Bond | cycle %d | unhandled error: %s", cycle, exc)

        logger.info("James Bond | cycle %d complete | sleeping %ds", cycle, cycle_interval)
        time.sleep(cycle_interval)


def main():
    logger.info("James Bond | starting up")
    cfg           = load_config()
    bot_cfg       = cfg.get("bot", {})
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

    # State reconciliation (must run before send_startup so Discord shows correct state)
    reconcile_state(exchange, pairs)

    send_startup(
        mode=f"strategy={strategy_name} tf={timeframe} regime={regime_str} sizing={sizing_mode}",
        pairs=pairs,
        interval_s=cycle_interval,
    )

    state = {
        "cycle":                 0,
        "last_briefing_date":    None,
        "last_event_fetch_date": None,
        "last_heartbeat_dt":     datetime.now(),
        "uptime_start":          datetime.now(),
        "consecutive_skips":     0,
    }

    # ── Crash-loop protection ──────────────────────────────────────────────────
    restart_times: deque = deque()

    while True:
        try:
            _run_loop(exchange, cfg, state)

        except KeyboardInterrupt:
            logger.info("James Bond | shut down by user (Ctrl+C)")
            _fire_daily_briefing(exchange, cfg, "shutdown")
            break

        except Exception as exc:
            tb = traceback.format_exc()
            logger.critical("James Bond | loop crashed:\n%s", tb)
            send_embed(
                "James Bond | DOWN",
                [{"name": "Error", "value": str(exc)[:500], "inline": False},
                 {"name": "Traceback (tail)", "value": f"```\n{tb[-600:]}\n```", "inline": False}],
                COLOR_RED,
            )

            now_t = time.monotonic()
            while restart_times and now_t - restart_times[0] > RESTART_WINDOW_S:
                restart_times.popleft()
            restart_times.append(now_t)

            if len(restart_times) >= MAX_RESTARTS:
                logger.critical(
                    "James Bond | crash-loop: %d restarts in %ds — halting permanently",
                    MAX_RESTARTS, RESTART_WINDOW_S,
                )
                send_embed(
                    "James Bond | CRASH LOOP — HALTED",
                    [{"name": "Restarts", "value": f"{MAX_RESTARTS} in {RESTART_WINDOW_S}s", "inline": True},
                     {"name": "Action", "value": "Manual restart required.", "inline": False}],
                    COLOR_RED,
                )
                sys.exit(1)

            logger.info(
                "James Bond | restarting in %ds (restart %d/%d within window)",
                CRASH_DELAY_S, len(restart_times), MAX_RESTARTS,
            )
            time.sleep(CRASH_DELAY_S)


if __name__ == "__main__":
    main()
