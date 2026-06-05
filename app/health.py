"""
health.py — Service health endpoint: GET /health
Reports DB status, per-store feed freshness, STALE_FEED if > 10 min lag.
"""

import time
import logging
from datetime import datetime, timezone, timedelta
from typing import List

from sqlalchemy import func, text

from .database import get_db, DBEvent
from .models import HealthResponse, StoreFeedStatus

logger = logging.getLogger(__name__)

_START_TIME = time.time()
STALE_THRESHOLD_SECONDS = 600   # 10 minutes


def get_health() -> HealthResponse:
    as_of   = datetime.now(timezone.utc)
    uptime  = time.time() - _START_TIME
    db_ok   = True
    stores: List[StoreFeedStatus] = []

    try:
        with get_db() as db:
            # Simple DB connectivity check
            db.execute(text("SELECT 1"))

            # Per-store last event timestamp
            rows = (
                db.query(
                    DBEvent.store_id,
                    func.max(DBEvent.timestamp).label("last_ts"),
                )
                .group_by(DBEvent.store_id)
                .all()
            )

            now_naive = as_of.replace(tzinfo=None)
            for row in rows:
                last_ts = row.last_ts
                if last_ts is None:
                    stores.append(StoreFeedStatus(
                        store_id=row.store_id,
                        last_event_ts=None,
                        lag_seconds=None,
                        status="NO_DATA",
                    ))
                    continue

                lag = (now_naive - last_ts).total_seconds()
                status = "STALE_FEED" if lag > STALE_THRESHOLD_SECONDS else "OK"
                last_ts_aware = last_ts.replace(tzinfo=timezone.utc)

                stores.append(StoreFeedStatus(
                    store_id=row.store_id,
                    last_event_ts=last_ts_aware,
                    lag_seconds=round(lag, 1),
                    status=status,
                ))

    except Exception as e:
        logger.error(f"Health check DB error: {e}")
        db_ok = False

    overall = "ok" if db_ok and all(s.status in ("OK", "NO_DATA") for s in stores) else "degraded"

    return HealthResponse(
        status=overall,
        uptime_s=round(uptime, 1),
        db_status="ok" if db_ok else "unavailable",
        stores=stores,
        checked_at=as_of,
    )
