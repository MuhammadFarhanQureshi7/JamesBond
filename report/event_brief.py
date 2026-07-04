"""
Daily market-events brief — fetched via Claude + WebSearch once per day after 08:00.
Cached to events.json. Fail-open: stale cache kept on any error.
"""

import json
import logging
import re
import subprocess
from datetime import date, datetime
from pathlib import Path

from report.discord import send_embed, COLOR_GREY

logger = logging.getLogger(__name__)

CACHE_PATH   = Path("events.json")
TIMEOUT_S    = 90
REFRESH_HOUR = 8   # first cycle at or after this local hour triggers the daily fetch

_PROMPT = """Search for scheduled events in the NEXT 7 DAYS that are likely to cause significant price moves in BTC or ETH. Include:
- Fed/FOMC meetings, minutes releases, or Fed-speaker events
- CPI, PPI, PCE, NFP, or other major US macro data prints
- SEC or regulatory ETF decisions related to crypto
- Confirmed large token unlocks (>$100M notional)
- Major BTC or ETH options expiries (Deribit monthly/quarterly)

Reply with ONLY a JSON array — no prose, no markdown fences:
[{"date": "YYYY-MM-DD", "event": "short name", "expected_impact": "low|med|high", "note": "one sentence"}]

If there are no significant events in the next 7 days, reply with exactly: []"""


def _parse_events(raw: str) -> list:
    text = raw.strip()
    text = re.sub(r"^```[a-zA-Z]*\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"\s*```\s*$", "", text, flags=re.MULTILINE)
    m = re.search(r"\[.*\]", text, re.DOTALL)
    if not m:
        raise ValueError(f"no JSON array in response: {text[:300]!r}")
    events = json.loads(m.group())
    if not isinstance(events, list):
        raise ValueError("parsed value is not a list")
    return events


def load_cache() -> list:
    """Return cached events list, or [] if cache missing/corrupt."""
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        return data.get("events", [])
    except Exception:
        return []


def _save_cache(events: list):
    CACHE_PATH.write_text(
        json.dumps(
            {"fetched_at": date.today().isoformat(), "events": events},
            indent=2, ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _send_discord_brief(events: list):
    if not events:
        send_embed(
            title="James Bond | Event Brief",
            fields=[{"name": "Upcoming", "value": "No significant events in the next 7 days.", "inline": False}],
            color=COLOR_GREY,
            footer="Source: Claude + WebSearch",
        )
        return
    upcoming = sorted(events, key=lambda e: e.get("date", ""))[:3]
    fields = [
        {
            "name": f"{e.get('date','?')}  [{e.get('expected_impact','?').upper()}]",
            "value": f"{e.get('event','?')} — {e.get('note','')}",
            "inline": False,
        }
        for e in upcoming
    ]
    send_embed(
        title="James Bond | Event Brief",
        fields=fields,
        color=COLOR_GREY,
        footer=f"Showing {len(upcoming)} of {len(events)} events  |  Source: Claude + WebSearch",
    )


def fetch_and_cache() -> list:
    """
    Call Claude with WebSearch, parse the event list, write cache, notify Discord.
    On any failure: keep stale cache and log WARNING.
    Returns the event list (from fresh fetch or stale cache).
    """
    try:
        result = subprocess.run(
            ["claude", "-p", _PROMPT, "--allowedTools", "WebSearch"],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
        )
        if result.returncode != 0:
            logger.warning(
                "James Bond | events | claude exited %d: %s",
                result.returncode, result.stderr[:200],
            )
            return load_cache()
        events = _parse_events(result.stdout)
        _save_cache(events)
        logger.info("James Bond | events | fetched %d events, cache updated", len(events))
        _send_discord_brief(events)
        return events
    except subprocess.TimeoutExpired:
        logger.warning("James Bond | events | claude timed out after %ds — keeping stale cache", TIMEOUT_S)
        return load_cache()
    except Exception as exc:
        logger.warning("James Bond | events | error: %s — keeping stale cache", exc)
        return load_cache()


def should_refresh(last_fetch_date: "date | None") -> bool:
    """True if the daily brief hasn't been fetched today and it's past REFRESH_HOUR."""
    return last_fetch_date != date.today() and datetime.now().hour >= REFRESH_HOUR
