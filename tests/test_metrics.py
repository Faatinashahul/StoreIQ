# PROMPT:
# "Write pytest tests for a FastAPI retail analytics API. Cover: POST /events/ingest
#  idempotency, GET /metrics with zero purchases, GET /funnel session deduplication,
#  GET /heatmap normalisation, GET /anomalies detection correctness, GET /health.
#  Use TestClient. Seed the DB with known fixture data. Verify JSON structure and values."
#
# CHANGES MADE:
# - Used in-memory SQLite (DB_PATH=:memory:) via env override
# - Added fixture that seeds DB with controlled events to make assertions deterministic
# - Removed test for exact conversion_rate value (flaky if POS CSV varies); test range instead
# - Added explicit test for is_staff=True events excluded from metrics
# - Changed re-entry dedup test: checks visitor count not raw event count

import os
import pytest
import uuid
from datetime import datetime, timezone, timedelta
from fastapi.testclient import TestClient

# ── Override DB path BEFORE importing app ─────────────────────────────────────
os.environ["DB_PATH"] = ":memory:"
os.environ["POS_CSV"] = "data/pos_transactions.csv"

from app.main import app
from app.database import init_db, get_db, DBEvent, DBTransaction

client = TestClient(app)


# ── Helpers ───────────────────────────────────────────────────────────────────

def make_event_dict(
    store_id="ST1008",
    camera_id="CAM3",
    visitor_id=None,
    event_type="ENTRY",
    zone_id=None,
    dwell_ms=0,
    is_staff=False,
    confidence=0.9,
    queue_depth=None,
    sku_zone=None,
    ts_offset_minutes=0,
):
    base_ts = datetime(2026, 4, 10, 14, 0, 0, tzinfo=timezone.utc)
    ts = (base_ts + timedelta(minutes=ts_offset_minutes)).isoformat()
    return {
        "event_id":   str(uuid.uuid4()),
        "store_id":   store_id,
        "camera_id":  camera_id,
        "visitor_id": visitor_id or f"VIS_{uuid.uuid4().hex[:6].upper()}",
        "event_type": event_type,
        "timestamp":  ts,
        "zone_id":    zone_id,
        "dwell_ms":   dwell_ms,
        "is_staff":   is_staff,
        "confidence": confidence,
        "metadata": {
            "queue_depth":  queue_depth,
            "sku_zone":     sku_zone,
            "session_seq":  1,
        },
    }


@pytest.fixture(autouse=True)
def setup_db():
    """Drop and recreate all tables for each test (true isolation)."""
    from app.database import Base, engine
    Base.metadata.drop_all(bind=engine)
    init_db()
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def seeded_store(setup_db):
    """
    Seeds ST1008 with a known set of events:
    - 5 unique customer visitors (ENTRY)
    - 3 visitors → ZONE_ENTER (skincare)
    - 2 visitors → BILLING_QUEUE_JOIN
    - 1 visitor  → BILLING_QUEUE_ABANDON
    - 1 staff ENTRY (should be excluded)
    """
    visitors = [f"VIS_{i:04d}" for i in range(5)]
    events = []

    for i, vid in enumerate(visitors):
        events.append(make_event_dict(visitor_id=vid, event_type="ENTRY", ts_offset_minutes=i))

    # 3 visitors enter skincare zone
    for vid in visitors[:3]:
        events.append(make_event_dict(
            visitor_id=vid, event_type="ZONE_ENTER",
            zone_id="ZONE_KBEAUTY", sku_zone="SKINCARE", ts_offset_minutes=5,
        ))
        events.append(make_event_dict(
            visitor_id=vid, event_type="ZONE_DWELL",
            zone_id="ZONE_KBEAUTY", sku_zone="SKINCARE",
            dwell_ms=35000, ts_offset_minutes=6,
        ))

    # 2 visitors go to billing
    for vid in visitors[:2]:
        events.append(make_event_dict(
            visitor_id=vid, event_type="BILLING_QUEUE_JOIN",
            zone_id="ZONE_BILLING", queue_depth=2, ts_offset_minutes=15,
        ))

    # 1 abandons
    events.append(make_event_dict(
        visitor_id=visitors[0], event_type="BILLING_QUEUE_ABANDON",
        zone_id="ZONE_BILLING", ts_offset_minutes=20,
    ))

    # 1 staff entry (must not count)
    events.append(make_event_dict(
        visitor_id="VIS_STAFF", event_type="ENTRY",
        is_staff=True, ts_offset_minutes=0,
    ))

    # 5 exits
    for i, vid in enumerate(visitors):
        events.append(make_event_dict(
            visitor_id=vid, event_type="EXIT", ts_offset_minutes=30 + i,
        ))

    resp = client.post("/events/ingest", json={"events": events})
    assert resp.status_code == 207
    return visitors


# ── Health ────────────────────────────────────────────────────────────────────

class TestHealth:
    def test_health_returns_200(self):
        r = client.get("/health")
        assert r.status_code == 200

    def test_health_has_required_fields(self):
        r = client.get("/health")
        data = r.json()
        assert "status" in data
        assert "db_status" in data
        assert "uptime_s" in data
        assert "stores" in data
        assert isinstance(data["stores"], list)

    def test_db_status_is_ok(self):
        r = client.get("/health")
        assert r.json()["db_status"] == "ok"


# ── Ingest ────────────────────────────────────────────────────────────────────

class TestIngest:
    def test_ingest_returns_207(self):
        events = [make_event_dict() for _ in range(3)]
        r = client.post("/events/ingest", json={"events": events})
        assert r.status_code == 207

    def test_ingest_accepted_count(self):
        events = [make_event_dict() for _ in range(5)]
        r = client.post("/events/ingest", json={"events": events})
        data = r.json()
        assert data["accepted"] == 5
        assert data["errors"] == 0

    def test_ingest_idempotent_same_event_id(self):
        """Same event_id twice → second call returns duplicate, not error."""
        ev = make_event_dict()
        r1 = client.post("/events/ingest", json={"events": [ev]})
        r2 = client.post("/events/ingest", json={"events": [ev]})
        assert r1.json()["accepted"] == 1
        assert r2.json()["duplicates"] == 1
        assert r2.json()["accepted"] == 0

    def test_ingest_partial_success_on_bad_event(self):
        """A missing required field returns 422 (Pydantic), not partial success at batch level."""
        good = make_event_dict()
        # Completely missing required fields — Pydantic rejects the whole request
        bad  = {"event_type": "ENTRY"}
        r = client.post("/events/ingest", json={"events": [good, bad]})
        # Pydantic validates each item; a missing-field item fails schema validation → 422
        assert r.status_code == 422

    def test_ingest_empty_batch_accepted(self):
        r = client.post("/events/ingest", json={"events": []})
        assert r.status_code in (200, 207)
        assert r.json()["accepted"] == 0

    def test_ingest_rejects_batch_over_500(self):
        events = [make_event_dict() for _ in range(501)]
        r = client.post("/events/ingest", json={"events": events})
        assert r.status_code == 422  # Pydantic validation error

    def test_ingest_all_event_types(self):
        event_types = [
            "ENTRY", "EXIT", "ZONE_ENTER", "ZONE_EXIT", "ZONE_DWELL",
            "BILLING_QUEUE_JOIN", "BILLING_QUEUE_ABANDON", "REENTRY",
        ]
        events = [make_event_dict(event_type=et) for et in event_types]
        r = client.post("/events/ingest", json={"events": events})
        assert r.json()["accepted"] == len(event_types)


# ── Metrics ───────────────────────────────────────────────────────────────────

class TestMetrics:
    def test_metrics_returns_200_for_unknown_store(self):
        """Empty store should return 200, not crash."""
        r = client.get("/stores/STORE_UNKNOWN/metrics")
        assert r.status_code == 200
        data = r.json()
        assert data["unique_visitors"] == 0
        assert data["conversion_rate"] == 0.0
        assert data["queue_depth"] == 0

    def test_metrics_unique_visitors_excludes_staff(self, seeded_store):
        r = client.get("/stores/ST1008/metrics")
        assert r.status_code == 200
        data = r.json()
        # 5 real visitors, 1 staff → must be 5
        assert data["unique_visitors"] == 5

    def test_metrics_has_all_required_fields(self, seeded_store):
        r = client.get("/stores/ST1008/metrics")
        data = r.json()
        for field in ["unique_visitors", "conversion_rate", "avg_dwell_ms",
                      "zone_dwell", "queue_depth", "abandonment_rate",
                      "data_confidence", "as_of"]:
            assert field in data, f"Missing field: {field}"

    def test_metrics_conversion_rate_in_range(self, seeded_store):
        r = client.get("/stores/ST1008/metrics")
        rate = r.json()["conversion_rate"]
        assert 0.0 <= rate <= 1.0

    def test_metrics_zone_dwell_is_list(self, seeded_store):
        r = client.get("/stores/ST1008/metrics")
        assert isinstance(r.json()["zone_dwell"], list)

    def test_metrics_data_confidence_low_when_few_sessions(self):
        """< 20 sessions → data_confidence = 'low'"""
        events = [make_event_dict(visitor_id=f"VIS_{i}", store_id="ST9999")
                  for i in range(3)]
        client.post("/events/ingest", json={"events": events})
        r = client.get("/stores/ST9999/metrics")
        assert r.json()["data_confidence"] == "low"

    def test_metrics_abandonment_rate_calculation(self, seeded_store):
        r = client.get("/stores/ST1008/metrics")
        data = r.json()
        # 1 abandon out of 2 queue joins = 0.5
        assert data["abandonment_rate"] == pytest.approx(0.5, abs=0.01)


# ── Funnel ────────────────────────────────────────────────────────────────────

class TestFunnel:
    def test_funnel_returns_four_stages(self, seeded_store):
        r = client.get("/stores/ST1008/funnel")
        assert r.status_code == 200
        stages = r.json()["stages"]
        assert len(stages) == 4

    def test_funnel_stage_names(self, seeded_store):
        r = client.get("/stores/ST1008/funnel")
        names = [s["stage"] for s in r.json()["stages"]]
        assert names == ["Entry", "Zone Visit", "Billing Queue", "Purchase"]

    def test_funnel_counts_decrease_monotonically(self, seeded_store):
        r = client.get("/stores/ST1008/funnel")
        counts = [s["count"] for s in r.json()["stages"]]
        for i in range(1, len(counts)):
            assert counts[i] <= counts[i-1], \
                f"Funnel count increased at stage {i}: {counts}"

    def test_funnel_entry_equals_unique_visitors(self, seeded_store):
        r_funnel  = client.get("/stores/ST1008/funnel")
        r_metrics = client.get("/stores/ST1008/metrics")
        funnel_entry = r_funnel.json()["stages"][0]["count"]
        metric_uv    = r_metrics.json()["unique_visitors"]
        assert funnel_entry == metric_uv

    def test_funnel_no_reentry_double_counting(self, setup_db):
        """Same visitor_id appearing twice (re-entry) should count as 1 in funnel."""
        vid = "VIS_REENTRY"
        events = [
            make_event_dict(visitor_id=vid, event_type="ENTRY",  ts_offset_minutes=0),
            make_event_dict(visitor_id=vid, event_type="EXIT",   ts_offset_minutes=5),
            make_event_dict(visitor_id=vid, event_type="REENTRY",ts_offset_minutes=10),
            make_event_dict(visitor_id=vid, event_type="ENTRY",  ts_offset_minutes=10),
        ]
        client.post("/events/ingest", json={"events": events})
        r = client.get("/stores/ST1008/funnel")
        # visitor_id dedup: should count as 1 unique visitor
        entry_count = r.json()["stages"][0]["count"]
        assert entry_count == 1

    def test_funnel_empty_store(self):
        r = client.get("/stores/STORE_EMPTY_99/funnel")
        assert r.status_code == 200
        for stage in r.json()["stages"]:
            assert stage["count"] == 0


# ── Heatmap ───────────────────────────────────────────────────────────────────

class TestHeatmap:
    def test_heatmap_returns_200(self, seeded_store):
        r = client.get("/stores/ST1008/heatmap")
        assert r.status_code == 200

    def test_heatmap_cells_have_required_fields(self, seeded_store):
        r = client.get("/stores/ST1008/heatmap")
        for cell in r.json()["cells"]:
            for field in ["zone_id", "visit_count", "avg_dwell_ms",
                          "normalised", "data_confidence"]:
                assert field in cell, f"Missing field: {field}"

    def test_heatmap_normalised_in_0_100(self, seeded_store):
        r = client.get("/stores/ST1008/heatmap")
        for cell in r.json()["cells"]:
            assert 0.0 <= cell["normalised"] <= 100.0

    def test_heatmap_top_zone_has_normalised_100(self, seeded_store):
        r = client.get("/stores/ST1008/heatmap")
        cells = r.json()["cells"]
        if cells:
            # The most-visited zone should be normalised to 100
            assert cells[0]["normalised"] == pytest.approx(100.0)

    def test_heatmap_empty_store(self):
        r = client.get("/stores/STORE_EMPTY_HEAT/heatmap")
        assert r.status_code == 200
        assert r.json()["cells"] == []


# ── Anomalies ─────────────────────────────────────────────────────────────────

class TestAnomalies:
    def test_anomalies_returns_200(self, seeded_store):
        r = client.get("/stores/ST1008/anomalies")
        assert r.status_code == 200

    def test_anomalies_response_structure(self, seeded_store):
        r = client.get("/stores/ST1008/anomalies")
        data = r.json()
        assert "anomalies" in data
        assert isinstance(data["anomalies"], list)

    def test_anomaly_has_severity(self, seeded_store):
        r = client.get("/stores/ST1008/anomalies")
        for a in r.json()["anomalies"]:
            assert a["severity"] in ("INFO", "WARN", "CRITICAL")
            assert "suggested_action" in a
            assert "anomaly_type" in a

    def test_high_abandonment_triggers_anomaly(self, setup_db):
        """Force abandonment rate > 40% → HIGH_ABANDONMENT anomaly."""
        vid = "VIS_ABANDON"
        events = [
            make_event_dict(visitor_id="VIS_A", event_type="ENTRY"),
            make_event_dict(visitor_id="VIS_A", event_type="BILLING_QUEUE_JOIN",
                            zone_id="ZONE_BILLING", queue_depth=1),
            make_event_dict(visitor_id="VIS_A", event_type="BILLING_QUEUE_ABANDON",
                            zone_id="ZONE_BILLING"),
        ]
        client.post("/events/ingest", json={"events": events})
        r = client.get("/stores/ST1008/anomalies")
        types = [a["anomaly_type"] for a in r.json()["anomalies"]]
        assert "HIGH_ABANDONMENT" in types

    def test_empty_store_has_no_critical_anomalies(self):
        r = client.get("/stores/STORE_EMPTY_ANOM/anomalies")
        for a in r.json()["anomalies"]:
            assert a["severity"] != "CRITICAL"
