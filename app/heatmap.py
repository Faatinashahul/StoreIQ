"""
heatmap.py — Zone visit frequency + avg dwell, normalised 0–100.
GET /stores/{id}/heatmap
"""

import logging
from datetime import datetime, timezone

from sqlalchemy import func

from .database import get_db, DBEvent
from .models import HeatmapResponse, HeatmapCell

logger = logging.getLogger(__name__)

MIN_SESSIONS_FOR_HIGH_CONFIDENCE = 20


def get_heatmap(store_id: str) -> HeatmapResponse:
    as_of = datetime.now(timezone.utc)

    with get_db() as db:
        rows = (
            db.query(
                DBEvent.zone_id,
                DBEvent.sku_zone,
                func.count(func.distinct(DBEvent.visitor_id)).label("visit_count"),
                func.avg(DBEvent.dwell_ms).label("avg_dwell"),
            )
            .filter(
                DBEvent.store_id == store_id,
                DBEvent.event_type.in_(["ZONE_ENTER", "ZONE_DWELL"]),
                DBEvent.is_staff == False,
                DBEvent.zone_id.isnot(None),
            )
            .group_by(DBEvent.zone_id, DBEvent.sku_zone)
            .all()
        )

        # Total unique visitors for confidence check
        total_sessions = (
            db.query(func.count(func.distinct(DBEvent.visitor_id)))
            .filter(
                DBEvent.store_id == store_id,
                DBEvent.event_type == "ENTRY",
                DBEvent.is_staff == False,
            )
            .scalar() or 0
        )

    if not rows:
        return HeatmapResponse(store_id=store_id, as_of=as_of, cells=[])

    max_visits = max((r.visit_count or 1) for r in rows)
    data_confidence = "high" if total_sessions >= MIN_SESSIONS_FOR_HIGH_CONFIDENCE else "low"

    cells = []
    for row in rows:
        visit_count = row.visit_count or 0
        avg_dwell   = float(row.avg_dwell or 0.0)
        normalised  = round((visit_count / max_visits) * 100, 1) if max_visits > 0 else 0.0

        cells.append(HeatmapCell(
            zone_id=row.zone_id,
            zone_name=row.sku_zone or row.zone_id,
            visit_count=visit_count,
            avg_dwell_ms=round(avg_dwell, 1),
            normalised=normalised,
            data_confidence=data_confidence,
        ))

    # Sort by visit frequency descending
    cells.sort(key=lambda c: c.visit_count, reverse=True)

    return HeatmapResponse(store_id=store_id, as_of=as_of, cells=cells)
