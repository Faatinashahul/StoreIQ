"""
models.py — Pydantic schemas for events, API requests and API responses.
"""

from __future__ import annotations
from datetime import datetime
from typing import Optional, List, Any
from enum import Enum
from pydantic import BaseModel, Field, field_validator
import uuid


# ── Event types ───────────────────────────────────────────────────────────────

class EventType(str, Enum):
    ENTRY                  = "ENTRY"
    EXIT                   = "EXIT"
    ZONE_ENTER             = "ZONE_ENTER"
    ZONE_EXIT              = "ZONE_EXIT"
    ZONE_DWELL             = "ZONE_DWELL"
    BILLING_QUEUE_JOIN     = "BILLING_QUEUE_JOIN"
    BILLING_QUEUE_ABANDON  = "BILLING_QUEUE_ABANDON"
    REENTRY                = "REENTRY"


class EventMetadata(BaseModel):
    queue_depth:  Optional[int]   = None
    sku_zone:     Optional[str]   = None
    session_seq:  Optional[int]   = None

    model_config = {"extra": "allow"}   # forward-compatible


class StoreEvent(BaseModel):
    """
    Canonical event schema emitted by the detection pipeline.
    All fields are required; metadata sub-fields are nullable.
    """
    event_id:   str         = Field(default_factory=lambda: str(uuid.uuid4()))
    store_id:   str
    camera_id:  str
    visitor_id: str
    event_type: EventType
    timestamp:  datetime
    zone_id:    Optional[str]   = None
    dwell_ms:   int             = 0
    is_staff:   bool            = False
    confidence: float           = Field(ge=0.0, le=1.0)
    metadata:   EventMetadata   = Field(default_factory=EventMetadata)

    @field_validator("event_id")
    @classmethod
    def validate_uuid(cls, v: str) -> str:
        try:
            uuid.UUID(v)
        except ValueError:
            raise ValueError("event_id must be a valid UUID")
        return v

    @field_validator("confidence")
    @classmethod
    def round_conf(cls, v: float) -> float:
        return round(v, 4)

    model_config = {"use_enum_values": True}


# ── Ingest ────────────────────────────────────────────────────────────────────

class IngestRequest(BaseModel):
    events: List[StoreEvent] = Field(..., max_length=500)


class IngestEventResult(BaseModel):
    event_id: str
    status:   str               # "accepted" | "duplicate" | "error"
    error:    Optional[str] = None


class IngestResponse(BaseModel):
    accepted:   int
    duplicates: int
    errors:     int
    results:    List[IngestEventResult]


# ── Metrics ───────────────────────────────────────────────────────────────────

class ZoneDwellStat(BaseModel):
    zone_id:       str
    zone_name:     str
    visit_count:   int
    avg_dwell_ms:  float


class StoreMetricsResponse(BaseModel):
    store_id:          str
    as_of:             datetime
    unique_visitors:   int
    conversion_rate:   float          # 0.0 – 1.0
    avg_dwell_ms:      float          # across all zones
    zone_dwell:        List[ZoneDwellStat]
    queue_depth:       int            # current live queue depth
    abandonment_rate:  float          # 0.0 – 1.0
    data_confidence:   str            # "high" | "low" (< 20 sessions)


# ── Funnel ────────────────────────────────────────────────────────────────────

class FunnelStage(BaseModel):
    stage:      str
    count:      int
    dropoff_pct: float   # % lost from previous stage


class FunnelResponse(BaseModel):
    store_id: str
    as_of:    datetime
    stages:   List[FunnelStage]


# ── Heatmap ───────────────────────────────────────────────────────────────────

class HeatmapCell(BaseModel):
    zone_id:        str
    zone_name:      str
    visit_count:    int
    avg_dwell_ms:   float
    normalised:     float   # 0–100
    data_confidence: str


class HeatmapResponse(BaseModel):
    store_id: str
    as_of:    datetime
    cells:    List[HeatmapCell]


# ── Anomalies ─────────────────────────────────────────────────────────────────

class AnomalySeverity(str, Enum):
    INFO     = "INFO"
    WARN     = "WARN"
    CRITICAL = "CRITICAL"


class Anomaly(BaseModel):
    anomaly_id:        str = Field(default_factory=lambda: str(uuid.uuid4()))
    anomaly_type:      str
    severity:          AnomalySeverity
    store_id:          str
    description:       str
    suggested_action:  str
    detected_at:       datetime
    value:             Optional[Any] = None
    threshold:         Optional[Any] = None


class AnomalyResponse(BaseModel):
    store_id: str
    as_of:    datetime
    anomalies: List[Anomaly]


# ── Health ────────────────────────────────────────────────────────────────────

class StoreFeedStatus(BaseModel):
    store_id:          str
    last_event_ts:     Optional[datetime]
    lag_seconds:       Optional[float]
    status:            str   # "OK" | "STALE_FEED" | "NO_DATA"


class HealthResponse(BaseModel):
    status:      str   # "ok" | "degraded"
    uptime_s:    float
    db_status:   str   # "ok" | "unavailable"
    stores:      List[StoreFeedStatus]
    checked_at:  datetime
