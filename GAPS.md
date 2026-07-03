# James Bond | Known Gaps & Mitigation Tracker
Rule: no gap gets closed silently, none gets forgotten. Review before every phase gate.

1. IDEALIZED FILLS — backtest assumes fee+0.05% slippage; real books are thinner.
   Mitigation: endurance run measures real fill vs backtest assumption per trade.
   Status: OPEN — closes with endurance-run fill report.

2. RISK-GUARD MIRROR — backtest reimplements risk/guard.py; edits must touch both.
   Mitigation: any change to risk/guard.py requires same-session change to
   backtest/run.py simulate() + a note in the commit message.
   Status: PERMANENT RULE.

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
   Status: OPEN — closes at VPS deployment.

6. UNKNOWN UNKNOWNS — acknowledged.
   Mitigation: 2% (later vol-targeted) sizing, -3% daily halt, withdrawals-disabled
   API key, capital last. Architecture assumes surprises.
   Status: PERMANENT POSTURE.
