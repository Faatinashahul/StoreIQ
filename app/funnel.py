"""
funnel.py — Conversion funnel computation for GET /stores/{id}/funnel

Stages (session is the unit, not raw events):
  1. Entry        — unique visitor sessions (ENTRY events, customer only)
  2. Zone Visit   — sessions with at least one ZONE_ENTER
  3. Billing Zone — sessions that reached billing zone
  4. Purchase     — sessions correlated with a POS transaction

Re-entries do NOT double-count: visitor_id deduplication per funnel stage.
"""

import logging
from datetime import datetime, timezone, timedelta

from sqlalchemy import func

from .database import get_db, DBEvent, DBTransaction
from .models import FunnelResponse, FunnelStage

logger = logging.getLogger(__name__)

BILLING_WINDOW_MINUTES = 5


def get_funnel(store_id: str) -> FunnelResponse:
    as_of = datetime.now(timezone.utc)

    with get_db() as db:
        # Stage 1: Unique visitor sessions (ENTRY, not staff, deduplicated by visitor_id)
        entry_visitors = set(
            r[0] for r in db.query(func.distinct(DBEvent.visitor_id))
            .filter(
                DBEvent.store_id == store_id,
                DBEvent.event_type == "ENTRY",
                DBEvent.is_staff == False,
            )
            .all()
        )
        stage1 = len(entry_visitors)

        # Stage 2: Visitors who entered at least one product zone
        zone_visitors = set(
            r[0] for r in db.query(func.distinct(DBEvent.visitor_id))
            .filter(
                DBEvent.store_id == store_id,
                DBEvent.event_type == "ZONE_ENTER",
                DBEvent.is_staff == False,
                DBEvent.zone_id.isnot(None),
                ~DBEvent.zone_id.ilike("%ENTRY%"),
                ~DBEvent.zone_id.ilike("%BILLING%"),
            )
            .all()
        )
        stage2 = len(zone_visitors & entry_visitors)

        # Stage 3: Visitors who reached billing zone
        billing_events = (
            db.query(DBEvent.visitor_id, DBEvent.timestamp)
            .filter(
                DBEvent.store_id == store_id,
                DBEvent.event_type.in_(["BILLING_QUEUE_JOIN", "ZONE_ENTER"]),
                DBEvent.zone_id.ilike("%BILLING%"),
                DBEvent.is_staff == False,
            )
            .all()
        )
        billing_visitors = set(r[0] for r in billing_events) & entry_visitors
        stage3 = len(billing_visitors)

        # Stage 4: Visitors correlated with POS purchase
        transactions = (
            db.query(DBTransaction)
            .filter(DBTransaction.store_id == store_id)
            .all()
        )
        window = timedelta(minutes=BILLING_WINDOW_MINUTES)
        purchased_visitors = set()
        for txn in transactions:
            for visitor_id, visit_ts in billing_events:
                if visitor_id in entry_visitors:
                    if abs((visit_ts - txn.timestamp).total_seconds()) <= window.total_seconds():
                        purchased_visitors.add(visitor_id)

        stage4 = len(purchased_visitors)

    # ── Build funnel stages with dropoff % ────────────────────────────────────
    def dropoff(current: int, previous: int) -> float:
        if previous == 0:
            return 0.0
        return round((1 - current / previous) * 100, 1)

    stages = [
        FunnelStage(stage="Entry",        count=stage1, dropoff_pct=0.0),
        FunnelStage(stage="Zone Visit",   count=stage2, dropoff_pct=dropoff(stage2, stage1)),
        FunnelStage(stage="Billing Queue",count=stage3, dropoff_pct=dropoff(stage3, stage2)),
        FunnelStage(stage="Purchase",     count=stage4, dropoff_pct=dropoff(stage4, stage3)),
    ]

    return FunnelResponse(store_id=store_id, as_of=as_of, stages=stages)
