"""
anomalies.py — Anomaly detection for GET /stores/{id}/anomalies

Detects:
  BILLING_QUEUE_SPIKE   — queue depth > 5 (CRITICAL) or > 3 (WARN)
  CONVERSION_DROP       — conversion rate > 30% below 7-day average (WARN / CRITICAL)
  DEAD_ZONE             — no zone visits in last 30 min (INFO)
  HIGH_ABANDONMENT      — abandonment rate > 40% (WARN)
  LOW_VISITOR_TRAFFIC   — fewer than 2 visitors in last 60 min (INFO)
"""

import logging
from datetime import datetime, timezone, timedelta
from typing import List

from sqlalchemy import func

from .database import get_db, DBEvent, DBTransaction
from .models import Anomaly, AnomalyResponse, AnomalySeverity
from .metrics import get_metrics, BILLING_CORRELATION_WINDOW_MINUTES

logger = logging.getLogger(__name__)

QUEUE_SPIKE_CRITICAL  = 6
QUEUE_SPIKE_WARN      = 4
DEAD_ZONE_MINUTES     = 30
CONVERSION_DROP_PCT   = 0.30    # 30% below 7-day avg = anomaly
HIGH_ABANDON_RATE     = 0.40
LOW_TRAFFIC_THRESHOLD = 2       # visitors in last hour


def get_anomalies(store_id: str) -> AnomalyResponse:
    as_of  = datetime.now(timezone.utc)
    anomalies: List[Anomaly] = []

    try:
        metrics = get_metrics(store_id)
    except Exception as e:
        logger.error(f"Cannot compute metrics for anomalies: {e}")
        return AnomalyResponse(store_id=store_id, as_of=as_of, anomalies=[])

    with get_db() as db:
        now_naive = as_of.replace(tzinfo=None)

        # ── 1. Billing queue spike ────────────────────────────────────────────
        q = metrics.queue_depth
        if q >= QUEUE_SPIKE_CRITICAL:
            anomalies.append(Anomaly(
                anomaly_type="BILLING_QUEUE_SPIKE",
                severity=AnomalySeverity.CRITICAL,
                store_id=store_id,
                description=f"Billing queue depth is {q} — critically high",
                suggested_action="Deploy additional staff to billing counter immediately.",
                detected_at=as_of,
                value=q,
                threshold=QUEUE_SPIKE_CRITICAL,
            ))
        elif q >= QUEUE_SPIKE_WARN:
            anomalies.append(Anomaly(
                anomaly_type="BILLING_QUEUE_SPIKE",
                severity=AnomalySeverity.WARN,
                store_id=store_id,
                description=f"Billing queue depth is {q} — above threshold",
                suggested_action="Monitor billing area; consider opening second billing lane.",
                detected_at=as_of,
                value=q,
                threshold=QUEUE_SPIKE_WARN,
            ))

        # ── 2. Conversion drop vs 7-day average ──────────────────────────────
        seven_days_ago = now_naive - timedelta(days=7)
        txn_7d = (
            db.query(func.count(func.distinct(DBTransaction.order_id)))
            .filter(
                DBTransaction.store_id == store_id,
                DBTransaction.timestamp >= seven_days_ago,
            )
            .scalar() or 0
        )
        entry_7d = (
            db.query(func.count(func.distinct(DBEvent.visitor_id)))
            .filter(
                DBEvent.store_id == store_id,
                DBEvent.event_type == "ENTRY",
                DBEvent.is_staff == False,
                DBEvent.timestamp >= seven_days_ago,
            )
            .scalar() or 0
        )
        if entry_7d > 20:   # need enough data for baseline
            baseline_rate = txn_7d / entry_7d
            current_rate  = metrics.conversion_rate
            if baseline_rate > 0 and current_rate < baseline_rate * (1 - CONVERSION_DROP_PCT):
                drop_pct = round((1 - current_rate / baseline_rate) * 100, 1)
                severity = (
                    AnomalySeverity.CRITICAL if drop_pct > 50
                    else AnomalySeverity.WARN
                )
                anomalies.append(Anomaly(
                    anomaly_type="CONVERSION_DROP",
                    severity=severity,
                    store_id=store_id,
                    description=(
                        f"Conversion rate {current_rate:.1%} is {drop_pct}% below "
                        f"7-day average ({baseline_rate:.1%})"
                    ),
                    suggested_action=(
                        "Review pricing, promotions, and staff engagement. "
                        "Check if popular products are out of stock."
                    ),
                    detected_at=as_of,
                    value=round(current_rate, 4),
                    threshold=round(baseline_rate, 4),
                ))

        # ── 3. Dead zone — no visits in last 30 min ───────────────────────────
        thirty_min_ago = now_naive - timedelta(minutes=DEAD_ZONE_MINUTES)
        active_zones = set(
            r[0] for r in db.query(func.distinct(DBEvent.zone_id))
            .filter(
                DBEvent.store_id == store_id,
                DBEvent.event_type == "ZONE_ENTER",
                DBEvent.is_staff == False,
                DBEvent.timestamp >= thirty_min_ago,
                DBEvent.zone_id.isnot(None),
            )
            .all()
        )
        all_zones = set(
            r[0] for r in db.query(func.distinct(DBEvent.zone_id))
            .filter(
                DBEvent.store_id == store_id,
                DBEvent.zone_id.isnot(None),
            )
            .all()
        )
        dead_zones = all_zones - active_zones - {"ZONE_ENTRY", "ZONE_BILLING"}
        for zone_id in dead_zones:
            anomalies.append(Anomaly(
                anomaly_type="DEAD_ZONE",
                severity=AnomalySeverity.INFO,
                store_id=store_id,
                description=f"Zone '{zone_id}' had no visits in the last {DEAD_ZONE_MINUTES} min",
                suggested_action=(
                    f"Check display health and stock visibility in {zone_id}. "
                    "Consider relocating high-demand SKUs nearby."
                ),
                detected_at=as_of,
                value=zone_id,
                threshold=DEAD_ZONE_MINUTES,
            ))

        # ── 4. High abandonment rate ──────────────────────────────────────────
        if metrics.abandonment_rate >= HIGH_ABANDON_RATE:
            anomalies.append(Anomaly(
                anomaly_type="HIGH_ABANDONMENT",
                severity=AnomalySeverity.WARN,
                store_id=store_id,
                description=(
                    f"Billing queue abandonment rate is {metrics.abandonment_rate:.1%} "
                    f"(threshold {HIGH_ABANDON_RATE:.0%})"
                ),
                suggested_action="Reduce queue wait time; add self-checkout or QR payment.",
                detected_at=as_of,
                value=round(metrics.abandonment_rate, 4),
                threshold=HIGH_ABANDON_RATE,
            ))

        # ── 5. Low visitor traffic in last hour ───────────────────────────────
        one_hour_ago = now_naive - timedelta(hours=1)
        recent_visitors = (
            db.query(func.count(func.distinct(DBEvent.visitor_id)))
            .filter(
                DBEvent.store_id == store_id,
                DBEvent.event_type == "ENTRY",
                DBEvent.is_staff == False,
                DBEvent.timestamp >= one_hour_ago,
            )
            .scalar() or 0
        )
        if recent_visitors < LOW_TRAFFIC_THRESHOLD:
            anomalies.append(Anomaly(
                anomaly_type="LOW_VISITOR_TRAFFIC",
                severity=AnomalySeverity.INFO,
                store_id=store_id,
                description=(
                    f"Only {recent_visitors} visitor(s) in the last hour. "
                    "Traffic may be abnormally low."
                ),
                suggested_action=(
                    "Verify camera feeds are live (check /health). "
                    "Consider running a footfall promotion."
                ),
                detected_at=as_of,
                value=recent_visitors,
                threshold=LOW_TRAFFIC_THRESHOLD,
            ))

    return AnomalyResponse(store_id=store_id, as_of=as_of, anomalies=anomalies)
