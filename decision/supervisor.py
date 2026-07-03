"""
Supervisor layer — optional Claude-powered veto/size-reduction.

Contract:
  - MAY veto a trade (return approved=False)
  - MAY reduce size_multiplier (0.0 – 1.0; 1.0 = full size)
  - MUST NOT initiate trades or increase risk
  - Currently a stub that always approves at full size.
"""

import logging

logger = logging.getLogger(__name__)


def review(signal: str, snapshot: dict) -> dict:
    """
    Returns:
        {
          "approved": bool,
          "size_multiplier": float,   # 0.0–1.0
          "reason": str,
        }
    """
    # Stub: always approve. Claude integration comes in a later session.
    result = {"approved": True, "size_multiplier": 1.0, "reason": "stub-approve"}
    logger.debug(
        "James Bond | %s | supervisor: signal=%s approved=%s size_mult=%.2f",
        snapshot.get("symbol", "?"), signal, result["approved"], result["size_multiplier"],
    )
    return result
