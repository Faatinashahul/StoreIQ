"""
metrics.py — Real-time metric computation for GET /stores/{id}/metrics
"""

import logging
from datetime import datetime, timezone, timedelta
from typing import List

from sqlalchemy import func

from .database import get_db, DBEvent, DBTransaction
from .models import StoreMetricsResponse, ZoneDwellStat

logger = logging.getLogger(__name__)

BILLING_CORRELATION_WINDOW_MINUTES = 5


def get_metrics(store_id: str) -> StoreMetricsResponse:
    as_of = datetime.now(timezone.utc)

    with get_db() as db:
        # ── Unique customer visitors ──────────────────────────────────────────
        unique_visitors = (
            db.query(func.count(func.distinct(DBEvent.visitor_id)))
            .filter(
                DBEvent.store_id == store_id,
                DBEvent.event_type == "ENTRY",
                DBEvent.is_staff == False,
            )
            .scalar() or 0
        )

        # ── Conversion rate via POS correlation ──────────────────────────────
        transactions = (
            db.query(DBTransaction)
            .filter(DBTransaction.store_id == store_id)
            .all()
        )
        billing_visits = (
            db.query(DBEvent.visitor_id, DBEvent.timestamp)
            .filter(
                DBEvent.store_id == store_id,
                DBEvent.event_type.in_(["BILLING_QUEUE_JOIN", "ZONE_ENTER"]),
                DBEvent.zone_id.ilike("%BILLING%"),
                DBEvent.is_staff == False,
            )
            .all()
        )
        converted_visitors = set()
        window = timedelta(minutes=BILLING_CORRELATION_WINDOW_MINUTES)
        for txn in transactions:
            for visitor_id, visit_ts in billing_visits:
                if abs((visit_ts - txn.timestamp).total_seconds()) <= window.total_seconds():
                    converted_visitors.add(visitor_id)
        conversion_rate = (
            len(converted_visitors) / unique_visitors
            if unique_visitors > 0 else 0.0
        )

        # ── Avg dwell ─────────────────────────────────────────────────────────
        avg_dwell_row = (
            db.query(func.avg(DBEvent.dwell_ms))
            .filter(
                DBEvent.store_id == store_id,
                DBEvent.event_type == "ZONE_DWELL",
                DBEvent.is_staff == False,
                DBEvent.dwell_ms > 0,
            )
            .scalar()
        )
        avg_dwell_ms = float(avg_dwell_row or 0.0)

        # ── Per-zone dwell stats ──────────────────────────────────────────────
        zone_rows = (
            db.query(
                DBEvent.zone_id,
                DBEvent.sku_zone,
                func.count(func.distinct(DBEvent.visitor_id)).label("visits"),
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
        zone_dwell_stats = [
            ZoneDwellStat(
                zone_id=row.zone_id,
                zone_name=row.sku_zone or row.zone_id,
                visit_count=row.visits,
                avg_dwell_ms=round(float(row.avg_dwell or 0.0), 1),
            )
            for row in zone_rows
        ]

        # ── Live queue depth ──────────────────────────────────────────────────
        # Count unique visitors currently in billing zone:
        # joined but not yet abandoned or exited
        queue_joins = (
            db.query(func.count(func.distinct(DBEvent.visitor_id)))
            .filter(
                DBEvent.store_id == store_id,
                DBEvent.event_type.in_(["BILLING_QUEUE_JOIN", "ZONE_ENTER"]),
                DBEvent.zone_id.ilike("%BILLING%"),
                DBEvent.is_staff == False,
            )
            .scalar() or 0
        )
        queue_left = (
            db.query(func.count(func.distinct(DBEvent.visitor_id)))
            .filter(
                DBEvent.store_id == store_id,
                DBEvent.event_type.in_(["BILLING_QUEUE_ABANDON", "EXIT"]),
                DBEvent.is_staff == False,
            )
            .scalar() or 0
        )
        queue_depth = max(0, queue_joins - queue_left)

        # ── Abandonment rate ──────────────────────────────────────────────────
        # abandons / (abandons + completed purchases)
        # Use: people who entered billing zone as denominator
        billing_entrants = (
            db.query(func.count(func.distinct(DBEvent.visitor_id)))
            .filter(
                DBEvent.store_id == store_id,
                DBEvent.event_type.in_(["BILLING_QUEUE_JOIN", "ZONE_ENTER"]),
                DBEvent.zone_id.ilike("%BILLING%"),
                DBEvent.is_staff == False,
            )
            .scalar() or 0
        )
        abandons = (
            db.query(func.count(func.distinct(DBEvent.visitor_id)))
            .filter(
                DBEvent.store_id == store_id,
                DBEvent.event_type == "BILLING_QUEUE_ABANDON",
                DBEvent.is_staff == False,
            )
            .scalar() or 0
        )
        # Cap at 1.0 — abandons can never exceed billing entrants logically
        if billing_entrants > 0:
            abandonment_rate = min(1.0, abandons / billing_entrants)
        else:
            abandonment_rate = 0.0

        # ── Data confidence ───────────────────────────────────────────────────
        data_confidence = "high" if unique_visitors >= 20 else "low"

    return StoreMetricsResponse(
        store_id=store_id,
        as_of=as_of,
        unique_visitors=unique_visitors,
        conversion_rate=round(conversion_rate, 4),
        avg_dwell_ms=round(avg_dwell_ms, 1),
        zone_dwell=zone_dwell_stats,
        queue_depth=queue_depth,
        abandonment_rate=round(abandonment_rate, 4),
        data_confidence=data_confidence,
    )
