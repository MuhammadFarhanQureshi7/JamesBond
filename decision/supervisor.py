"""
Supervisor layer — consults Claude before BUY/SELL signals reach the risk guard.

Architecture rules (immutable):
  - Can APPROVE, VETO, or REDUCE (halve size). Cannot initiate trades or increase size.
  - Risk guard remains final authority after the supervisor.
  - Only consulted on BUY or SELL, never on HOLD.
  - Fail-open: any timeout, parse error, or exception → approve with warning log.
  - Only active in decision_mode: hybrid.
"""

import json
import logging
import re
import subprocess

logger = logging.getLogger(__name__)

TIMEOUT_S     = 60
FAIL_OPEN     = {"action": "approve", "reason": "supervisor unavailable — fail-open"}
VALID_ACTIONS = {"approve", "veto", "reduce"}


def _build_prompt(signal: str, snapshot: dict, events: list) -> str:
    symbol  = snapshot.get("symbol", "?")
    close   = snapshot.get("close", 0.0)
    atr     = snapshot.get("atr", 0.0)
    atr_pct = (atr / close * 100) if close else 0.0
    don55   = snapshot.get("donchian55_high", 0.0)
    don20   = snapshot.get("donchian20_low", 0.0)
    ema200  = snapshot.get("ema200", 0.0)

    d_ema200 = snapshot.get("daily_ema200")
    if d_ema200:
        pct_vs = (close - d_ema200) / d_ema200 * 100
        ema200_line = f"  Daily EMA200:    ${d_ema200:,.2f} (price {pct_vs:+.1f}% vs daily EMA200)"
    else:
        ema200_line = f"  4h EMA200:       ${ema200:,.2f}"

    if events:
        events_block = "\n".join(
            f"  {e.get('date','?')} | {e.get('event','?')} "
            f"| impact: {e.get('expected_impact','?')} | {e.get('note','')}"
            for e in events[:10]
        )
    else:
        events_block = "  no event data available"

    return f"""You are the risk supervisor for "James Bond", an automated crypto trading bot.
A trade signal requires your review. Reply ONLY with a JSON object — no prose, no markdown.

SIGNAL:
  Pair:     {symbol}
  Side:     {signal}
  Strategy: trendfollow (Donchian 55-candle breakout + daily EMA200 regime filter)

MARKET SNAPSHOT (last closed 4h candle):
  Price:           ${close:,.2f}
  ATR14:           ${atr:,.2f} ({atr_pct:.2f}% of price)
{ema200_line}
  Donchian55 high: ${don55:,.2f}
  Donchian20 low:  ${don20:,.2f}

UPCOMING EVENTS (next 7 days):
{events_block}

INSTRUCTIONS:
  Evaluate whether this signal is safe given market context and upcoming events.
  High-impact events within 48 hours are grounds to VETO or REDUCE.
  Otherwise approve unless there is a specific, articulable concern.
  The strategy edge is validated independently; your role is event-risk gating only.
  You cannot increase size — reduce halves it, approve keeps it unchanged.

  Reply with ONLY this JSON (no markdown, no prose, nothing outside the braces):
  {{"action": "approve", "reason": "..."}}

  Valid actions:
    approve — proceed at full size
    veto    — cancel this trade entirely
    reduce  — proceed at half size"""


def _parse_response(raw: str) -> dict:
    text = raw.strip()
    # Strip markdown code fences if present
    text = re.sub(r"^```[a-zA-Z]*\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"\s*```\s*$", "", text, flags=re.MULTILINE)
    # Find the first {...} block
    m = re.search(r"\{[^{}]*\}", text, re.DOTALL)
    if not m:
        raise ValueError(f"no JSON object in response: {text[:300]!r}")
    data = json.loads(m.group())
    action = str(data.get("action", "")).lower().strip()
    if action not in VALID_ACTIONS:
        raise ValueError(f"invalid action {action!r}; expected one of {VALID_ACTIONS}")
    return {"action": action, "reason": str(data.get("reason", ""))}


def consult(signal: str, snapshot: dict, events: list) -> dict:
    """
    Call Claude to review a BUY/SELL signal.
    Returns {"action": "approve|veto|reduce", "reason": str}.
    Always returns approve on any failure (fail-open by design).
    """
    symbol = snapshot.get("symbol", "?")
    prompt = _build_prompt(signal, snapshot, events)
    try:
        result = subprocess.run(
            ["claude", "-p", prompt],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
        )
        if result.returncode != 0:
            logger.warning(
                "James Bond | supervisor | claude exited %d for %s %s: %s",
                result.returncode, symbol, signal, result.stderr[:200],
            )
            return dict(FAIL_OPEN)
        verdict = _parse_response(result.stdout)
        logger.info(
            "James Bond | supervisor | %s %s → %s | %s",
            symbol, signal, verdict["action"], verdict["reason"],
        )
        return verdict
    except subprocess.TimeoutExpired:
        logger.warning(
            "James Bond | supervisor | timed out after %ds for %s %s — fail-open",
            TIMEOUT_S, symbol, signal,
        )
        return dict(FAIL_OPEN)
    except Exception as exc:
        logger.warning(
            "James Bond | supervisor | exception for %s %s: %s — fail-open",
            symbol, signal, exc,
        )
        return dict(FAIL_OPEN)
