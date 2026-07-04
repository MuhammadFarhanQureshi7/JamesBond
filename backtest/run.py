"""
James Bond | Backtester
Imports live strategy modules directly — zero logic drift.
Risk mirrors risk/guard.py (not imported: live module owns global state).

Usage:
  python backtest/run.py           # comparison + base run
  python backtest/run.py --sweep   # also run crossover parameter sweep
"""

import itertools
import math
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import ccxt
import numpy as np
import pandas as pd
import yaml

from decision.rules import evaluate as crossover_evaluate
from decision.rules import SIGNAL_BUY, SIGNAL_SELL, SIGNAL_HOLD
from decision.strategies.meanrev import evaluate as meanrev_evaluate
from decision.strategies.trendfollow import evaluate as trendfollow_evaluate
from market.engine import _ema, _rsi, _atr, _bollinger, _donchian

# ── Constants ─────────────────────────────────────────────────────────────────
INITIAL_BALANCE  = 10_000.0
FEE_PCT          = 0.001
SLIPPAGE_PCT     = 0.0005
TRAIN_FRAC       = 0.75        # 75 % train / 25 % OOS test
DATA_DIR         = Path(__file__).parent / "data"
RESULTS_FILE     = Path(__file__).parent / "results.txt"
COMPARE_TFS      = ["1h", "4h", "1d"]   # 15m excluded from comparison (too heavy at 4y)

LIVE_EMA_FAST    = 9
LIVE_EMA_SLOW    = 21
LIVE_RSI_CAP     = 70
SWEEP_EMA_FAST   = [7, 9, 12]
SWEEP_EMA_SLOW   = [21, 26, 50]
SWEEP_RSI_CAP    = [65, 70, 75]

STRATEGIES = [
    ("crossover",   crossover_evaluate),
    ("meanrev",     meanrev_evaluate),
    ("trendfollow", trendfollow_evaluate),
]


# ── Data ──────────────────────────────────────────────────────────────────────

def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def fetch_and_cache(symbol: str, timeframe: str, years: int) -> pd.DataFrame:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    safe = symbol.replace("/", "_")
    csv_path = DATA_DIR / f"{safe}_{timeframe}_{years}y.csv"

    if csv_path.exists():
        print(f"  [cache] {csv_path.name}")
        return pd.read_csv(csv_path, parse_dates=["timestamp"])

    print(f"  [fetch] {symbol} {timeframe} {years}y ...", flush=True)
    exchange = ccxt.binance()
    since_ms = int((_now_utc() - timedelta(days=int(years * 365.25))).timestamp() * 1000)
    now_ms   = int(_now_utc().timestamp() * 1000)
    rows: list = []

    while since_ms < now_ms:
        try:
            batch = exchange.fetch_ohlcv(symbol, timeframe, since=since_ms, limit=1000)
        except Exception as exc:
            print(f"    error: {exc} — retrying in 5s")
            time.sleep(5)
            continue
        if not batch:
            break
        rows.extend(batch)
        since_ms = batch[-1][0] + 1
        print(f"    ...{len(rows):,}", end="\r", flush=True)
        if len(batch) < 1000:
            break
        time.sleep(0.25)

    print()
    df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
    df.drop_duplicates("timestamp", inplace=True)
    df.sort_values("timestamp", inplace=True, ignore_index=True)
    df.to_csv(csv_path, index=False)
    print(f"  [cache] {len(df):,} candles -> {csv_path.name}")
    return df


def add_indicators(df: pd.DataFrame, ema_fast: int, ema_slow: int) -> pd.DataFrame:
    """All indicators for all strategies. Rolling-only — no lookahead."""
    d = df.copy()
    d["ema_fast"]  = _ema(d["close"], ema_fast)
    d["ema_slow"]  = _ema(d["close"], ema_slow)
    d["ema200"]    = _ema(d["close"], 200)
    d["rsi"]       = _rsi(d["close"], 14)
    d["atr"]       = _atr(d, 14)
    d["bb_mid"], d["bb_upper"], d["bb_lower"] = _bollinger(d["close"], 20, 2.0)
    d["don55_high"], d["don20_low"] = _donchian(d["high"], d["low"], slow=55, fast=20)
    return d


# ── Sweep-parameterised crossover (sweep only) ────────────────────────────────

def _crossover_params(snapshot: dict, rsi_buy_cap: float) -> str:
    ema9 = snapshot.get("ema9");  ema21 = snapshot.get("ema21")
    ep   = snapshot.get("ema9_prev"); ep21 = snapshot.get("ema21_prev")
    ep2  = snapshot.get("ema9_prev2"); ep221 = snapshot.get("ema21_prev2")
    rsi  = snapshot.get("rsi"); ema200 = snapshot.get("ema200"); close = snapshot.get("close")
    if any(v is None or math.isnan(v) for v in (ema9, ema21, ep, ep21, ep2, ep221, rsi, ema200, close)):
        return SIGNAL_HOLD
    above = (ep2 <= ep221) and (ep > ep21) and (ema9 > ema21)
    below = (ep2 >= ep221) and (ep < ep21) and (ema9 < ema21)
    if above and rsi < rsi_buy_cap:
        return SIGNAL_HOLD if close <= ema200 else SIGNAL_BUY
    if below or rsi > 80:
        return SIGNAL_SELL
    return SIGNAL_HOLD


# ── Profit factor ─────────────────────────────────────────────────────────────

def _pf(trades: list) -> float:
    if not trades:
        return 0.0
    wins   = sum(t["pnl_usdt"] for t in trades if t["pnl_usdt"] > 0)
    losses = sum(abs(t["pnl_usdt"]) for t in trades if t["pnl_usdt"] <= 0)
    return wins / losses if losses > 0 else (float("inf") if wins > 0 else 0.0)


# ── Core simulator ────────────────────────────────────────────────────────────

def simulate(
    raw_data: dict,
    cfg: dict,
    evaluator_fn,
    ema_fast: int = LIVE_EMA_FAST,
    ema_slow: int = LIVE_EMA_SLOW,
    regime_index: "dict | None" = None,
    sizing_mode: str = "flat",
) -> dict:
    """
    No-lookahead candle walk.  Decision on closed candle i, fill at i+1 open.
    Stop-loss checked against candle i low.
    """
    risk_cfg        = cfg["risk"]
    max_size_pct    = risk_cfg["max_position_size_pct"]
    target_risk_pct = risk_cfg.get("target_risk_pct", 0.00025)
    sl_atr_mult     = risk_cfg["stop_loss_atr_multiplier"]
    daily_halt_pct  = risk_cfg["daily_loss_halt_pct"]
    max_pos         = risk_cfg["max_open_positions"]
    whitelist       = set(risk_cfg["whitelist"])

    data = {
        sym: add_indicators(df, ema_fast, ema_slow).set_index("timestamp")
        for sym, df in raw_data.items()
    }
    common = sorted(set.intersection(*[set(d.index) for d in data.values()]))
    if len(common) < 300:
        return {}
    indexed = {sym: data[sym].reindex(common) for sym in data}
    n       = len(common)
    # Need warmup for EMA200 (200), Donchian-55 (55+1 shift), BB-20, crossover prev2
    warmup  = max(ema_slow, 200, 57) + 5

    balance: float       = INITIAL_BALANCE
    open_pos: dict       = {}
    trades: list         = []
    equity_curve: list   = []
    daily_pnl_pct: float = 0.0
    daily_date           = None
    halted: bool         = False

    for i in range(warmup, n - 1):
        ts       = common[i]
        next_ts  = common[i + 1]
        prev_ts  = common[i - 1]
        prev2_ts = common[i - 2]
        cur_date = ts.date()

        if daily_date != cur_date:
            daily_pnl_pct = 0.0
            daily_date    = cur_date
            if halted:
                halted = False

        mark = balance + sum(
            pos["qty"] * v
            for sym, pos in open_pos.items()
            if not math.isnan(v := indexed[sym].at[ts, "close"])
        )
        equity_curve.append((ts, mark))

        for sym in data:
            if sym not in whitelist:
                continue

            row       = indexed[sym].loc[ts]
            next_row  = indexed[sym].loc[next_ts]
            prev_row  = indexed[sym].loc[prev_ts]
            prev2_row = indexed[sym].loc[prev2_ts]

            # ── ATR stop-loss ──────────────────────────────────────────────
            if sym in open_pos:
                pos = open_pos[sym]
                low = row["low"]
                if not math.isnan(low) and low <= pos["stop_loss"]:
                    sl_fill  = pos["stop_loss"] * (1 - SLIPPAGE_PCT)
                    fee      = sl_fill * pos["qty"] * FEE_PCT
                    proceeds = sl_fill * pos["qty"] - fee
                    pnl_usdt = proceeds - pos["entry_cost"]
                    pnl_pct  = pnl_usdt / pos["entry_cost"]
                    balance += proceeds
                    daily_pnl_pct += pnl_pct
                    trades.append({
                        "symbol": sym, "entry_ts": pos["entry_ts"], "exit_ts": ts,
                        "entry_price": pos["entry_price"], "exit_price": sl_fill,
                        "qty": pos["qty"], "pnl_usdt": pnl_usdt, "pnl_pct": pnl_pct,
                        "exit_reason": "stop_loss",
                    })
                    del open_pos[sym]
                    if daily_pnl_pct <= daily_halt_pct:
                        halted = True
                    continue

            if halted:
                continue

            # ── Shared indicator guard (all strategies need these) ─────────
            chk = [row["ema200"], row["atr"], row["close"],
                   row["ema_fast"], row["ema_slow"],
                   prev_row["ema_fast"], prev_row["ema_slow"],
                   prev2_row["ema_fast"], prev2_row["ema_slow"],
                   row["rsi"], prev_row["rsi"]]
            if any(math.isnan(v) for v in chk) or row["atr"] <= 0 or row["close"] <= 0:
                continue

            def _f(col, src=row):
                v = src[col]
                return float(v) if not math.isnan(v) else float("nan")

            snapshot = {
                "symbol":          sym,
                "close":           float(row["close"]),
                "atr":             float(row["atr"]),
                # crossover
                "ema9":            float(row["ema_fast"]),
                "ema21":           float(row["ema_slow"]),
                "ema200":          float(row["ema200"]),
                "ema9_prev":       float(prev_row["ema_fast"]),
                "ema21_prev":      float(prev_row["ema_slow"]),
                "ema9_prev2":      float(prev2_row["ema_fast"]),
                "ema21_prev2":     float(prev2_row["ema_slow"]),
                "rsi":             float(row["rsi"]),
                # meanrev
                "rsi_prev":        float(prev_row["rsi"]),
                "bb_lower":        _f("bb_lower"),
                "bb_middle":       _f("bb_mid"),
                "bb_upper":        _f("bb_upper"),
                # trendfollow
                "donchian55_high": _f("don55_high"),
                "donchian20_low":  _f("don20_low"),
            }

            # Inject daily EMA200 for regime filter (no-lookahead: last closed daily candle)
            if regime_index is not None and sym in regime_index:
                daily_df = regime_index[sym]
                pos = daily_df.index.searchsorted(ts, side="left") - 1
                if pos >= 0:
                    de200 = float(daily_df.iloc[pos]["ema200"])
                    if not math.isnan(de200):
                        snapshot["daily_ema200"] = de200

            signal = evaluator_fn(snapshot)

            if signal == SIGNAL_BUY and sym not in open_pos and len(open_pos) < max_pos and balance > 0:
                fill_price = float(next_row["open"]) * (1 + SLIPPAGE_PCT)
                if math.isnan(fill_price) or fill_price <= 0:
                    continue
                if sizing_mode == "vol_target":
                    _atr_pct = float(row["atr"]) / float(row["close"])
                    _sp = target_risk_pct / _atr_pct if _atr_pct > 0 else max_size_pct
                    _sp = max(0.005, min(0.03, _sp))
                else:
                    _sp = max_size_pct
                trade_value = balance * _sp
                fee         = trade_value * FEE_PCT
                cost        = trade_value + fee
                qty         = (trade_value - fee) / fill_price
                sl_price    = fill_price - sl_atr_mult * float(row["atr"])
                balance    -= cost
                open_pos[sym] = {
                    "qty": qty, "stop_loss": sl_price,
                    "entry_price": fill_price, "entry_cost": cost,
                    "entry_ts": next_ts,
                }

            elif signal == SIGNAL_SELL and sym in open_pos:
                pos        = open_pos[sym]
                fill_price = float(next_row["open"]) * (1 - SLIPPAGE_PCT)
                if math.isnan(fill_price) or fill_price <= 0:
                    continue
                fee        = fill_price * pos["qty"] * FEE_PCT
                proceeds   = fill_price * pos["qty"] - fee
                pnl_usdt   = proceeds - pos["entry_cost"]
                pnl_pct    = pnl_usdt / pos["entry_cost"]
                balance   += proceeds
                daily_pnl_pct += pnl_pct
                trades.append({
                    "symbol": sym, "entry_ts": pos["entry_ts"], "exit_ts": next_ts,
                    "entry_price": pos["entry_price"], "exit_price": fill_price,
                    "qty": pos["qty"], "pnl_usdt": pnl_usdt, "pnl_pct": pnl_pct,
                    "exit_reason": "signal",
                })
                del open_pos[sym]
                if daily_pnl_pct <= daily_halt_pct:
                    halted = True

    last_ts = common[-2]
    for sym, pos in list(open_pos.items()):
        lc = indexed[sym].at[last_ts, "close"]
        if math.isnan(lc):
            continue
        fp  = lc * (1 - SLIPPAGE_PCT)
        fee = fp * pos["qty"] * FEE_PCT
        proceeds = fp * pos["qty"] - fee
        pnl_usdt = proceeds - pos["entry_cost"]
        pnl_pct  = pnl_usdt / pos["entry_cost"]
        balance += proceeds
        trades.append({
            "symbol": sym, "entry_ts": pos["entry_ts"], "exit_ts": last_ts,
            "entry_price": pos["entry_price"], "exit_price": fp,
            "qty": pos["qty"], "pnl_usdt": pnl_usdt, "pnl_pct": pnl_pct,
            "exit_reason": "end_of_data",
        })

    return _metrics(balance, trades, equity_curve, common, indexed)


# ── Metrics ───────────────────────────────────────────────────────────────────

def _metrics(final_balance, trades, equity_curve, common, indexed) -> dict:
    base = {
        "net_pnl": final_balance - INITIAL_BALANCE,
        "return_pct": (final_balance - INITIAL_BALANCE) / INITIAL_BALANCE * 100,
        "n_trades": 0, "win_rate": 0, "avg_win": 0, "avg_loss": 0,
        "profit_factor": 0, "pf_train": 0, "pf_test": 0, "pf_by_year": {},
        "max_drawdown_pct": 0, "bnh_return_pct": 0,
        "trades": [], "equity_curve": equity_curve, "monthly": {}, "per_pair": {},
    }
    if not trades:
        return base

    df_t   = pd.DataFrame(trades)
    wins   = df_t[df_t["pnl_usdt"] > 0]["pnl_usdt"]
    losses = df_t[df_t["pnl_usdt"] <= 0]["pnl_usdt"]
    pf     = wins.sum() / abs(losses.sum()) if losses.sum() != 0 else float("inf")

    # 75 / 25 OOS split by candle index
    split_ts = common[int(len(common) * TRAIN_FRAC)]
    pf_train = _pf([t for t in trades if t["entry_ts"] <  split_ts])
    pf_test  = _pf([t for t in trades if t["entry_ts"] >= split_ts])

    # Per-year PF
    df_t["year"] = pd.to_datetime(df_t["entry_ts"]).dt.year
    pf_by_year   = {
        int(yr): _pf(df_t[df_t["year"] == yr].to_dict("records"))
        for yr in sorted(df_t["year"].unique())
    }

    # Max drawdown
    eq_vals = [v for _, v in equity_curve]
    max_dd  = 0.0
    if eq_vals:
        peak = eq_vals[0]
        for v in eq_vals:
            peak   = max(peak, v)
            max_dd = max(max_dd, (peak - v) / peak if peak > 0 else 0)

    symbols = list(indexed.keys())
    bnh_pct = 0.0
    for sym in symbols:
        p0 = indexed[sym].at[common[0],  "close"]
        p1 = indexed[sym].at[common[-1], "close"]
        if not (math.isnan(p0) or math.isnan(p1) or p0 == 0):
            bnh_pct += (p1 - p0) / p0 * 100
    bnh_pct /= max(len(symbols), 1)

    df_t["month"] = pd.to_datetime(df_t["entry_ts"]).dt.to_period("M").astype(str)
    monthly  = df_t.groupby("month")["pnl_usdt"].sum().to_dict()
    per_pair = {
        sym: {
            "n_trades": len(sub := df_t[df_t["symbol"] == sym]),
            "net_pnl":  sub["pnl_usdt"].sum(),
            "win_rate": (sub["pnl_usdt"] > 0).mean() * 100 if len(sub) else 0,
        }
        for sym in symbols
    }

    return {
        "net_pnl":          final_balance - INITIAL_BALANCE,
        "return_pct":       (final_balance - INITIAL_BALANCE) / INITIAL_BALANCE * 100,
        "n_trades":         len(df_t),
        "win_rate":         (df_t["pnl_usdt"] > 0).mean() * 100,
        "avg_win":          wins.mean()   if len(wins)   else 0,
        "avg_loss":         losses.mean() if len(losses) else 0,
        "profit_factor":    pf,
        "pf_train":         pf_train,
        "pf_test":          pf_test,
        "pf_by_year":       pf_by_year,
        "max_drawdown_pct": max_dd * 100,
        "bnh_return_pct":   bnh_pct,
        "trades":           trades,
        "equity_curve":     equity_curve,
        "monthly":          monthly,
        "per_pair":         per_pair,
    }


# ── Formatters ────────────────────────────────────────────────────────────────

def format_report(m: dict, pairs: list, timeframe: str, strategy: str, years: int) -> str:
    sep  = "-" * 62
    sep2 = "=" * 62
    pct  = int(TRAIN_FRAC * 100)
    lines = [
        sep2,
        f"  James Bond | Backtest | {strategy} | {timeframe} | {years}y",
        sep2,
        f"  Net P&L          : {m['net_pnl']:+.2f} USDT",
        f"  Return           : {m['return_pct']:+.2f}%",
        f"  Buy-and-Hold     : {m['bnh_return_pct']:+.2f}%  (equal-weight avg)",
        f"  Alpha            : {m['return_pct'] - m['bnh_return_pct']:+.2f}pp",
        sep,
        f"  Total trades     : {m['n_trades']}",
        f"  Win rate         : {m['win_rate']:.1f}%",
        f"  Avg win          : {m['avg_win']:+.2f} USDT",
        f"  Avg loss         : {m['avg_loss']:+.2f} USDT",
        f"  Profit factor    : {m['profit_factor']:.3f}",
        f"  PF train ({pct}%)  : {m['pf_train']:.3f}",
        f"  PF test  ({100-pct}%)  : {m['pf_test']:.3f}",
        f"  Max drawdown     : {m['max_drawdown_pct']:.2f}%",
    ]
    if m["pf_by_year"]:
        lines.append(sep)
        lines.append("  Per-year PF:")
        for yr, pfy in sorted(m["pf_by_year"].items()):
            lines.append(f"    {yr}   {pfy:.3f}")
    lines.append(sep)
    lines.append("  Monthly P&L (USDT):")
    for mo, pnl in sorted(m["monthly"].items()):
        lines.append(f"    {mo}  {'+'if pnl>=0 else '-'}  {pnl:+.2f}")
    lines.append(sep)
    lines.append("  Per-pair breakdown:")
    for sym in pairs:
        pp = m["per_pair"].get(sym, {})
        lines.append(
            f"    {sym:<12}  trades={pp.get('n_trades',0):>3}  "
            f"net={pp.get('net_pnl',0):+8.2f} USDT  "
            f"win%={pp.get('win_rate',0):.1f}%"
        )
    lines.append(sep2)
    return "\n".join(lines)


def format_sweep_table(rows: list, years: int) -> str:
    w   = 90
    hdr = (
        f"  {'EMA_F':>5}  {'EMA_S':>5}  {'RSI':>5}  "
        f"{'N':>5}  {'Win%':>5}  {'PF':>6}  {'PF_tr':>6}  {'PF_ts':>6}  "
        f"{'Ret%':>7}  {'DD%':>6}  Note"
    )
    lines = [
        "=" * w,
        f"  James Bond | Crossover Parameter Sweep | Ranked by PF | {years}y",
        "=" * w, hdr, "-" * w,
    ]
    for r in rows:
        tag = "  << LIVE" if r["is_live"] else ""
        lines.append(
            f"  {r['ema_fast']:>5}  {r['ema_slow']:>5}  {r['rsi_cap']:>5}  "
            f"{r['n_trades']:>5}  {r['win_rate']:>4.1f}%  {r['pf']:>6.3f}  "
            f"{r['pf_train']:>6.3f}  {r['pf_test']:>6.3f}  "
            f"{r['ret_pct']:>+6.2f}%  {r['max_dd']:>5.2f}%{tag}"
        )
    lines.append("=" * w)
    return "\n".join(lines)


def format_strategy_comparison(rows: list, years: int) -> str:
    """
    One row per (strategy, timeframe). Columns: N, Win%, PF_train, PF_test,
    Ret%, DD%, then one PF_YYYY column per calendar year in the data.
    """
    all_years = sorted({yr for r in rows for yr in r.get("pf_by_year", {})})
    yr_w      = 7                            # width per year column
    base_w    = 90
    w         = base_w + len(all_years) * yr_w

    yr_hdr = "".join(f"  {yr}" .rjust(yr_w) for yr in all_years)
    hdr = (
        f"  {'Strategy':<12}  {'TF':<5}  {'N':>5}  {'Win%':>5}  "
        f"{'PF_tr':>6}  {'PF_ts':>6}  {'Ret%':>7}  {'DD%':>6}  {'BnH%':>6}"
        + yr_hdr
    )
    pct = int(TRAIN_FRAC * 100)
    lines = [
        "=" * w,
        f"  James Bond | Strategy Comparison | {years}y  "
        f"(train={pct}% / test={100-pct}% OOS)  |  per-year PF ->",
        "=" * w,
        hdr,
        "-" * w,
    ]

    last_strat = None
    for r in rows:
        if last_strat and r["strategy"] != last_strat:
            lines.append("-" * w)
        last_strat = r["strategy"]

        yr_vals = ""
        for yr in all_years:
            pfy = r.get("pf_by_year", {}).get(yr, None)
            if pfy is None:
                yr_vals += f"{'—':>{yr_w}}"
            elif pfy == float("inf"):
                yr_vals += f"{'inf':>{yr_w}}"
            else:
                yr_vals += f"  {pfy:.3f}".rjust(yr_w)

        lines.append(
            f"  {r['strategy']:<12}  {r['tf']:<5}  {r['n_trades']:>5}  "
            f"{r['win_rate']:>4.1f}%  "
            f"{r['pf_train']:>6.3f}  {r['pf_test']:>6.3f}  "
            f"{r['ret_pct']:>+6.2f}%  {r['max_dd']:>5.2f}%  {r['bnh']:>+5.2f}%"
            + yr_vals
        )
    lines.append("=" * w)
    return "\n".join(lines)


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    import logging
    for mod in ("decision.rules", "decision.strategies.meanrev",
                "decision.strategies.trendfollow", "market.engine"):
        logging.getLogger(mod).setLevel(logging.CRITICAL)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s",
                        stream=sys.stdout)

    run_sweep = "--sweep" in sys.argv

    cfg_path = _ROOT / "config.yaml"
    if not cfg_path.exists():
        sys.exit(f"config.yaml not found at {cfg_path}")
    cfg   = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    pairs = cfg.get("pairs", ["BTC/USDT", "ETH/USDT"])
    years = cfg.get("backtest", {}).get("years", 4)
    live_tf = cfg.get("candles", {}).get("timeframe", "15m")

    print(f"\nJames Bond | Backtester")
    print(f"Pairs: {pairs}  |  Window: {years}y  |  OOS: {int(TRAIN_FRAC*100)}/{int((1-TRAIN_FRAC)*100)}")
    print(f"Live TF: {live_tf}  |  Comparison TFs: {COMPARE_TFS}")
    if run_sweep:
        print("Sweep: ENABLED (--sweep)")
    print()

    # ── 1. Fetch / load all data ──────────────────────────────────────────────
    print("── Data ──────────────────────────────────────────────────────")
    all_tfs = sorted(set(COMPARE_TFS + ([live_tf] if live_tf not in COMPARE_TFS else [])))
    all_data: dict[str, dict] = {}
    for tf in all_tfs:
        all_data[tf] = {sym: fetch_and_cache(sym, tf, years) for sym in pairs}

    # ── 2. Base run — live TF, crossover ─────────────────────────────────────
    live_data = all_data.get(live_tf, all_data[COMPARE_TFS[0]])
    print(f"\n── Base run ({live_tf}, crossover, EMA {LIVE_EMA_FAST}/{LIVE_EMA_SLOW}) ──")
    m_base      = simulate(live_data, cfg, crossover_evaluate)
    report_text = format_report(m_base, pairs, live_tf, "crossover", years)
    print(report_text)

    # ── 3. Optional crossover parameter sweep ────────────────────────────────
    sweep_text = ""
    if run_sweep:
        print(f"\n── Crossover parameter sweep ({live_tf}) ...")
        sweep_rows = []
        combos = list(itertools.product(SWEEP_EMA_FAST, SWEEP_EMA_SLOW, SWEEP_RSI_CAP))
        for idx, (ef, es, rc) in enumerate(combos, 1):
            if es <= ef:
                continue
            print(f"  [{idx:02d}/{len(combos)}] EMA {ef}/{es}  RSI {rc}", end="\r", flush=True)
            fn = lambda snap, _rc=rc: _crossover_params(snap, _rc)
            m  = simulate(live_data, cfg, fn, ema_fast=ef, ema_slow=es)
            if not m:
                continue
            sweep_rows.append({
                "ema_fast": ef, "ema_slow": es, "rsi_cap": rc,
                "n_trades": m["n_trades"], "win_rate": m["win_rate"],
                "pf": m["profit_factor"], "pf_train": m["pf_train"], "pf_test": m["pf_test"],
                "ret_pct": m["return_pct"], "max_dd": m["max_drawdown_pct"],
                "is_live": (ef == LIVE_EMA_FAST and es == LIVE_EMA_SLOW and rc == LIVE_RSI_CAP),
            })
        print()
        sweep_rows.sort(key=lambda r: r["pf"], reverse=True)
        sweep_text = format_sweep_table(sweep_rows, years)
        print(sweep_text)

    # ── 4. Strategy comparison ────────────────────────────────────────────────
    # Build daily regime index for trendfollow+regime variant
    daily_regime: dict = {}
    for sym in pairs:
        d_ind = add_indicators(all_data["1d"][sym], LIVE_EMA_FAST, LIVE_EMA_SLOW).set_index("timestamp")
        daily_regime[sym] = d_ind[["close", "ema200"]]

    compare_runs = (
        [(s, fn, tf, False, "flat") for s, fn in STRATEGIES for tf in COMPARE_TFS]
        + [("tf+regime/flat", trendfollow_evaluate, "4h", True,  "flat")]
        + [("tf+regime/vol",  trendfollow_evaluate, "4h", True,  "vol_target")]
    )

    print(f"\n── Strategy comparison ({', '.join(COMPARE_TFS)} + tf+regime sizing variants) ...")
    total = len(compare_runs)
    done  = 0
    strat_rows = []
    for strat_name, eval_fn, tf, use_regime, sm in compare_runs:
        done += 1
        print(f"  [{done:02d}/{total}] {strat_name} / {tf}  ", end="\r", flush=True)
        ri = daily_regime if use_regime else None
        m  = simulate(all_data[tf], cfg, eval_fn, regime_index=ri, sizing_mode=sm)
        strat_rows.append({
            "strategy":   strat_name,
            "tf":         tf,
            "n_trades":   m.get("n_trades", 0),
            "win_rate":   m.get("win_rate", 0),
            "pf_train":   m.get("pf_train", 0),
            "pf_test":    m.get("pf_test", 0),
            "ret_pct":    m.get("return_pct", 0),
            "max_dd":     m.get("max_drawdown_pct", 0),
            "bnh":        m.get("bnh_return_pct", 0),
            "pf_by_year": m.get("pf_by_year", {}),
        })
    print()
    strat_text = format_strategy_comparison(strat_rows, years)
    print(strat_text)

    # ── 5. Save ───────────────────────────────────────────────────────────────
    ts_str    = _now_utc().isoformat(timespec="seconds")
    sections  = [f"Generated: {ts_str} UTC\n", report_text]
    if sweep_text:
        sections.append(sweep_text)
    sections.append(strat_text)
    full_text = "\n\n".join(sections) + "\n"
    RESULTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_FILE.write_text(full_text, encoding="utf-8")
    print(f"\nResults saved -> {RESULTS_FILE}")


if __name__ == "__main__":
    main()
