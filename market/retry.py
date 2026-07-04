"""Retry wrapper for ccxt calls with exponential backoff and rate-limit handling."""

import logging
import time

import ccxt

logger = logging.getLogger(__name__)

_NET_ERRORS = (ccxt.NetworkError, ccxt.ExchangeNotAvailable, ccxt.RequestTimeout)
_DELAYS     = [2, 4, 8]


def ccxt_call(fn, *args, max_attempts: int = 3, **kwargs):
    """
    Call fn(*args, **kwargs) with up to max_attempts tries.
      RateLimitExceeded        -> 60s flat backoff, then retry.
      Network / Timeout errors -> 2 / 4 / 8s exponential backoff.
      Any other exception      -> propagates immediately (no retry).
    """
    last_exc = None
    for attempt in range(max_attempts):
        try:
            return fn(*args, **kwargs)
        except ccxt.RateLimitExceeded as exc:
            last_exc = exc
            logger.warning(
                "James Bond | retry | rate limit (attempt %d/%d) — waiting 60s: %s",
                attempt + 1, max_attempts, exc,
            )
            time.sleep(60)
        except _NET_ERRORS as exc:
            last_exc = exc
            if attempt == max_attempts - 1:
                break
            delay = _DELAYS[attempt] if attempt < len(_DELAYS) else 8
            logger.warning(
                "James Bond | retry | network error (attempt %d/%d) — retry in %ds: %s",
                attempt + 1, max_attempts, delay, exc,
            )
            time.sleep(delay)
    raise last_exc
