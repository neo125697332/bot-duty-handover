"""Secretary health: an empty inbox is not health.

The secretary archives every group message before any filtering
(archive-first), then a registration pass numbers instructions/receipts into
the ledger. The failure mode that bit us in production was silent: the
archive hook died, the registration pass kept reporting "0 new" for days, and
"0 new" was read as healthy. So health is judged by the archive watermark,
never by process liveness or an empty queue:

- archive stale > 6h *while the ledger is still moving* -> alarm
  (the world is active, the archive is not keeping up);
- archive stale > 24h unconditionally -> alarm (beyond this, the messaging
  platform's redelivery window is typically gone and messages are lost);
- same-cause alarms are throttled to one per 6h.

Recovery is also an event: the duty officer receipts the outage duration and
how many entries were backfilled. Backfill rows are marked as such with the
original time and source; the old ledger is never edited.
"""

from __future__ import annotations

import datetime
from typing import Optional

STALE_WHILE_MOVING_H = 6.0
STALE_UNCONDITIONAL_H = 24.0
ALERT_THROTTLE_H = 6.0


def _age_h(then: Optional[datetime.datetime], now: datetime.datetime) -> float:
    if then is None:
        return float("inf")
    return (now - then).total_seconds() / 3600.0


def stale_status(
    last_archive_at: Optional[datetime.datetime],
    last_ledger_at: Optional[datetime.datetime],
    now: datetime.datetime,
) -> dict:
    """Judge archive staleness from watermarks.

    Returns {"stale": bool, "age_h": float, "reason": str}.
    """
    age_h = _age_h(last_archive_at, now)
    if age_h > STALE_UNCONDITIONAL_H:
        return {"stale": True, "age_h": age_h,
                "reason": f"archive stale {age_h:.1f}h > {STALE_UNCONDITIONAL_H:.0f}h unconditional"}
    ledger_moving = (
        last_ledger_at is not None
        and last_archive_at is not None
        and last_ledger_at > last_archive_at
    )
    if age_h > STALE_WHILE_MOVING_H and ledger_moving:
        return {"stale": True, "age_h": age_h,
                "reason": f"archive stale {age_h:.1f}h while ledger still moving"}
    return {"stale": False, "age_h": age_h, "reason": "archive watermark fresh enough"}


class AlertThrottle:
    """One alarm per cause per throttle window; silence is not health, but
    alarm spam is not signal either."""

    def __init__(self, throttle_h: float = ALERT_THROTTLE_H) -> None:
        self.throttle_h = throttle_h
        self._last_alert_at: Optional[datetime.datetime] = None

    def should_alert(self, now: datetime.datetime) -> bool:
        if self._last_alert_at is None:
            return True
        return _age_h(self._last_alert_at, now) >= self.throttle_h

    def record_alert(self, now: datetime.datetime) -> None:
        self._last_alert_at = now
