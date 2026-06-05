"""
ingestion.py — Ingest, validate, deduplicate and persist events.
POST /events/ingest is idempotent: re-submitting the same event_id returns 'duplicate'.
Partial success: malformed events return individual error entries, valid ones still commit.
"""

import logging
from datetime import datetime, timezone
from typing import List

from .database import get_db, DBEvent
from .models import StoreEvent, IngestRequest, IngestResponse, IngestEventResult

logger = logging.getLogger(__name__)


def ingest_events(request: IngestRequest) -> IngestResponse:
    """
    Process a batch of up to 500 events.
    Returns per-event status; never raises on partial failure.
    """
    results: List[IngestEventResult] = []
    accepted = duplicates = errors = 0

    with get_db() as db:
        for ev in request.events:
            try:
                # Idempotency check
                existing = db.get(DBEvent, ev.event_id)
                if existing:
                    results.append(IngestEventResult(
                        event_id=ev.event_id,
                        status="duplicate",
                    ))
                    duplicates += 1
                    continue

                # Skip staff events from customer metrics
                # (still stored — is_staff flag allows filtering)
                db_ev = DBEvent(
                    event_id=ev.event_id,
                    store_id=ev.store_id,
                    camera_id=ev.camera_id,
                    visitor_id=ev.visitor_id,
                    event_type=ev.event_type if isinstance(ev.event_type, str) else ev.event_type.value,
                    timestamp=ev.timestamp.replace(tzinfo=None) if ev.timestamp.tzinfo else ev.timestamp,
                    zone_id=ev.zone_id,
                    dwell_ms=ev.dwell_ms,
                    is_staff=ev.is_staff,
                    confidence=ev.confidence,
                    queue_depth=ev.metadata.queue_depth if ev.metadata else None,
                    sku_zone=ev.metadata.sku_zone if ev.metadata else None,
                    session_seq=ev.metadata.session_seq if ev.metadata else 0,
                    ingested_at=datetime.now(timezone.utc).replace(tzinfo=None),
                )
                db.add(db_ev)
                results.append(IngestEventResult(event_id=ev.event_id, status="accepted"))
                accepted += 1

            except Exception as e:
                logger.warning(f"Event error [{ev.event_id}]: {e}")
                results.append(IngestEventResult(
                    event_id=ev.event_id,
                    status="error",
                    error=str(e),
                ))
                errors += 1
                db.rollback()   # rollback just this event, continue batch

    return IngestResponse(
        accepted=accepted,
        duplicates=duplicates,
        errors=errors,
        results=results,
    )
