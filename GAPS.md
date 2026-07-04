# James Bond | Known Gaps & Mitigation Tracker
Rule: no gap gets closed silently, none gets forgotten. Review before every phase gate.

## Brain
Frozen at commit e9e75d3: strategy=trendfollow, timeframe=4h, regime_filter=true,
sizing_mode=vol_target (target_risk_pct=0.00025, clamp [0.5%,3%]).
Backtest result: PF_ts 3.30, 96 trades, 4y OOS window (BTC/USDT + ETH/USDT).
Do not change any of these four knobs without a full backtest showing improvement
on the same 4y OOS split.

0. TIMEZONE CONSISTENCY — fixed in hardening session. All timestamps stored in
   UTC (`datetime.utcnow().isoformat()`). All SQL date-range queries use
   `DATE(datetime(ts, 'localtime'))` so the reporting "day" is always the
   user's local date. `tests/test_timezone.py` verifies correct midnight
   attribution. `date.today()` / `datetime.now()` calls in Python code are
   intentionally local — consistent with the SQL modifier.
   Status: CLOSED.

1. IDEALIZED FILLS — backtest assumes fee+0.05% slippage; real books are thinner.
   Mitigation: endurance run measures real fill vs backtest assumption per trade.
   Status: OPEN — closes with endurance-run fill report.

2. RISK-GUARD MIRROR — backtest reimplements risk/guard.py; edits must touch both.
   Mitigation: any change to risk/guard.py requires same-session change to
   backtest/run.py simulate() + a note in the commit message.
   Status: PERMANENT RULE. Last honored: vol_target sizing session (target_risk_pct=0.00025).

3. THIN EDGE / SAMPLE SIZE — ~120 trades, PF_ts ~1.08. Edge is real but small.
   Mitigation: endurance gate + small first capital + monthly live-vs-backtest review.
   Status: OPEN — re-assess after endurance.

4. NARROW EVIDENCE BASE — BTC/ETH, Binance, 4y only.
   Mitigation: no pair/venue expansion without dedicated backtest; forward
   performance is the only widening of trust.
   Status: STANDING CONSTRAINT.

5. LAPTOP FRAGILITY — Windows sleep/reboot/load-shedding kills the bot.
   Mitigation: VPS migration at endurance phase; hardening session adds
   crash/restart recovery before that.
   Status: PARTIALLY CLOSED — hardening session built crash/restart safety
   (crash-loop protection, watchdog run_forever.sh, state reconciliation on
   startup, 6-hour heartbeat, yellow Discord warning after 3 consecutive
   network-skipped cycles). VPS migration remains open; closes fully at
   VPS deployment.
   VPS deployment note: all day-boundary logic (daily report, 22:00 briefing,
   daily-halt reset, event-brief refresh) depends on OS local timezone. VPS
   must run `timedatectl set-timezone Asia/Karachi` before first bot start,
   and verify with `date`. Without this, all boundaries shift to UTC silently.

6. SUPERVISOR FAIL-OPEN — Claude outage silently removes the veto layer.
   Any subprocess timeout, non-zero exit, or parse failure logs a WARNING and
   returns approve. The strategy is validated standalone; supervisor is additive.
   Risk guard remains final authority regardless.
   Status: ACCEPTED by design. Logged per call so outages are visible in bot.log.

7. UNKNOWN UNKNOWNS — acknowledged.
   Mitigation: vol-targeted sizing (compresses in high-vol), -3% daily halt,
   withdrawals-disabled API key, capital last. Architecture assumes surprises.
   Status: PERMANENT POSTURE.

---

## Post-Endurance Experiment Queue
Experiments held here until the frozen brain completes its endurance run.
Each must beat the frozen brain on the identical 4y OOS test (same split, same
pairs, same fees/slippage) before it is eligible to ship.

| # | Experiment | Hypothesis | Gate |
|---|-----------|------------|------|
| 1 | Trailing stop exit variant — replace fixed ATR stop with a trail that locks in profit as price moves in favour (e.g. trail = highest_close - 1.5×ATR since entry). | Fewer premature exits in strong trend years should lift PF_ts above 3.30 without increasing max drawdown. | Must show PF_ts > 3.30 AND max_dd ≤ frozen brain on 4y OOS before merging. |
