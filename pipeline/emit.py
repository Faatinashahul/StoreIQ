"""
emit.py — Event schema definition and emission layer.
Validates events against the required schema, writes to JSONL, optionally POSTs to API.
"""

import json
import uuid
import logging
import requests
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

VALID_EVENT_TYPES = {
    "ENTRY", "EXIT", "ZONE_ENTER", "ZONE_EXIT", "ZONE_DWELL",
    "BILLING_QUEUE_JOIN", "BILLING_QUEUE_ABANDON", "REENTRY",
}


def validate_event(event: dict) -> list[str]:
    """Return list of validation errors (empty = valid)."""
    errors = []
    required = ["event_id", "store_id", "camera_id", "visitor_id",
                "event_type", "timestamp", "is_staff", "confidence"]
    for f in required:
        if f not in event:
            errors.append(f"missing field: {f}")
    if event.get("event_type") not in VALID_EVENT_TYPES:
        errors.append(f"invalid event_type: {event.get('event_type')}")
    if not isinstance(event.get("confidence"), (int, float)):
        errors.append("confidence must be numeric")
    if not isinstance(event.get("is_staff"), bool):
        errors.append("is_staff must be boolean")
    try:
        datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00"))
    except Exception:
        errors.append("timestamp not valid ISO-8601")
    return errors


def make_event(
    store_id: str,
    camera_id: str,
    visitor_id: str,
    event_type: str,
    timestamp: str,
    is_staff: bool = False,
    confidence: float = 1.0,
    zone_id: Optional[str] = None,
    dwell_ms: int = 0,
    queue_depth: Optional[int] = None,
    sku_zone: Optional[str] = None,
    session_seq: int = 0,
) -> dict:
    """Construct a schema-compliant event dict."""
    return {
        "event_id": str(uuid.uuid4()),
        "store_id": store_id,
        "camera_id": camera_id,
        "visitor_id": visitor_id,
        "event_type": event_type,
        "timestamp": timestamp,
        "zone_id": zone_id,
        "dwell_ms": dwell_ms,
        "is_staff": is_staff,
        "confidence": round(float(confidence), 4),
        "metadata": {
            "queue_depth": queue_depth,
            "sku_zone": sku_zone,
            "session_seq": session_seq,
        },
    }


class EventEmitter:
    """
    Emits validated events to:
    1. A local JSONL file (always)
    2. The Intelligence API via POST /events/ingest (if api_url given)
    """

    BATCH_SIZE = 100  # flush to API every N events

    def __init__(self, output_path: str, api_url: Optional[str] = None):
        self.output_path = output_path
        self.api_url = api_url.rstrip("/") if api_url else None
        self.event_count = 0
        self.error_count = 0
        self._batch: list[dict] = []
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(output_path, "w")
        logger.info(f"EventEmitter initialised → {output_path}" +
                    (f" + API {self.api_url}" if self.api_url else ""))

    def emit(self, event: dict):
        errors = validate_event(event)
        if errors:
            logger.warning(f"Invalid event skipped ({errors}): {event.get('event_type')}")
            self.error_count += 1
            return
        self._fh.write(json.dumps(event) + "\n")
        self._fh.flush()
        self._batch.append(event)
        self.event_count += 1
        if len(self._batch) >= self.BATCH_SIZE:
            self._flush_to_api()

    def _flush_to_api(self):
        if not self.api_url or not self._batch:
            self._batch.clear()
            return
        try:
            resp = requests.post(
                f"{self.api_url}/events/ingest",
                json={"events": self._batch},
                timeout=10,
            )
            if resp.status_code not in (200, 207):
                logger.warning(f"API ingest returned {resp.status_code}: {resp.text[:200]}")
        except Exception as e:
            logger.warning(f"API ingest failed: {e}")
        finally:
            self._batch.clear()

    def close(self):
        self._flush_to_api()
        self._fh.close()
        logger.info(f"EventEmitter closed. Events: {self.event_count}, Errors: {self.error_count}")
