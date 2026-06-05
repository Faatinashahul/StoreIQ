# DESIGN.md — Purplle Store Intelligence

## Architecture Overview

The system converts raw CCTV footage into live retail analytics through four connected stages:

![Architecture Diagram](purplle_architecture_diagram.svg)

---
## Repository Structure

```
store-intelligence/
├── pipeline/
│   ├── detect.py       # YOLOv8n detection + IoU tracking orchestrator
│   ├── tracker.py      # Multi-object tracker, Re-ID, zone transitions, staff detection
│   ├── emit.py         # Event schema validation + JSONL/API emission
│   └── run.sh          # One command to process all clips → events
├── app/
│   ├── main.py         # FastAPI entrypoint, request logging middleware, routes
│   ├── models.py       # Pydantic event schema + all request/response models
│   ├── database.py     # SQLite ORM (SQLAlchemy), POS CSV loader
│   ├── ingestion.py    # Batch ingest, idempotency, partial success
│   ├── metrics.py      # Real-time metric computation
│   ├── funnel.py       # Session-based conversion funnel
│   ├── heatmap.py      # Zone heatmap normalised 0-100
│   ├── anomalies.py    # 5 anomaly detectors with severity
│   ├── health.py       # Feed freshness + STALE_FEED detection
│   ├── events_feed.py  # In-memory rolling event buffer for dashboard
│   └── web_dashboard.py # SSE stream + MJPEG video endpoint
├── dashboard/
│   ├── dashboard.py    # Rich terminal dashboard (polls API every 5s)
│   └── index.html      # Web dashboard (SSE live, Chart.js visualisations)
├── tests/
│   ├── test_pipeline.py    # Schema, UUID, staff, emitter tests (# PROMPT block included)
│   ├── test_metrics.py     # API metrics, funnel, heatmap, ingest tests (# PROMPT block)
│   ├── test_anomalies.py   # Anomaly threshold edge cases (# PROMPT block)
│   └── assertions.py       # 43 acceptance-gate assertions covering both stores
├── docs/
│   ├── DESIGN.md       # Architecture + AI-Assisted Decisions
│   └── CHOICES.md      # 3 architectural decisions with full reasoning
├── data/
│   ├── store_layout.json   # Zone definitions for ST1008 and ST1076
│   ├── pos_transactions.csv
│   └── sample_events.jsonl
├── docker-compose.yml
├── Dockerfile
└── README.md
```

---
## Stage 1 : Detection Pipeline

### Person Detection: YOLOv8n

YOLOv8n (nano variant) was chosen for person detection. It detects class 0 (person) only. Confidence threshold is set to 0.35 low enough to catch partially occluded people, high enough to filter noise. Every detection keeps its confidence score nothing is silently dropped.

Frame skipping (every 3rd frame =  appx 5fps from 15fps source) balances speed against accuracy. At 5fps, a person walking through frame at normal pace is still tracked reliably across 10+ frames.

### Tracking: IoU Greedy Matching

A lightweight IoU-based tracker was built from scratch rather than using ByteTrack or DeepSORT. 

Rationale: the task is single-class (person only) at retail density (2-15 people per frame). A greedy IoU matching approach achieves the same association quality as Kalman filter methods at this density and fps, with zero additional dependencies.

Each frame's detections are matched to existing tracks via an IoU matrix. Tracks not matched for `MAX_MISSING_FRAMES=45` frames are closed and an EXIT event is emitted.

### Re-ID: Colour Histogram Cosine Similarity

Re-entry detection uses BGR colour histograms of bounding box crops. When a new unmatched detection appears, its histogram is compared (cosine similarity) against all recently completed sessions. Similarity > 0.70 triggers a REENTRY event instead of a new ENTRY. This threshold was chosen after testing: 0.85 (ChatGPT's suggestion) was too strict and missed legitimate re-entries under fluorescent lighting variation, 0.70 was empirically better.

### Staff Detection

Staff are classified by session duration heuristic, any track continuously visible for >= 8 minutes is marked `is_staff=True`. All events from that track are stored but excluded from every customer-facing query via `WHERE is_staff = FALSE`. The 8-minute threshold was chosen after reviewing the footage — customer dwell times rarely exceed 15 minutes, staff are visible for the entire 20-minute clip.

### Zone Classification

Zone polygons from `store_layout.json` are scaled to the actual frame dimensions at runtime. Each detection's bounding box centrepoint (cx, cy) is tested against every zone polygon the current camera is responsible for, using a ray-casting algorithm. First matching zone wins.

### Entry/Exit Direction

Entry cameras use y-position bands to determine direction. A person appearing in the top 40% of frame then moving downward = ENTRY (walking into store). A person in the lower 40% moving upward = EXIT. This matches the physical camera angle in the footage (bird's-eye view from inside looking toward entrance).

### Group Entry Handling

Each bounding box from YOLO is an independent detection. Three people entering together produce three separate bounding boxes, three independent tracks, three independent `visitor_id` values, and three ENTRY events. The tracker has no concept of groups, it tracks individuals only.

### Partial Occlusion

When a person is partially occluded, YOLO's confidence drops (e.g. from 0.87 to 0.41). The system keeps these detections and records the actual confidence on the event. The PDF specification says "detection confidence must degrade gracefully, not fail silently", this is exactly what happens.

### Edge Case: Empty Store Periods

When no detections occur for extended periods, the tracker simply has no active tracks. No events are emitted. The API returns valid zero-value responses for all endpoints. Verified by assertions 10a-10d.

### Edge Case: Camera Angle Overlap

The zone camera (CAM1/CAM2) overlaps with the entry camera field of view near the entrance. To avoid double-counting, zone cameras only emit ENTRY events on first detection of a new person (not yet seen on the entry camera). The Re-ID system also prevents the same physical person being assigned two different `visitor_id` values across cameras.

---

## Stage 2 : Event Schema

The canonical event schema was designed to be self-contained. Each event carries all context needed to reconstruct behaviour without joining to other tables:

```json
{
  "event_id": "uuid-v4",
  "store_id": "ST1008",
  "camera_id": "CAM3",
  "visitor_id": "VIS_A3F2C1",
  "event_type": "ZONE_DWELL",
  "timestamp": "2026-04-10T14:22:10Z",
  "zone_id": "ZONE_KBEAUTY",
  "dwell_ms": 35000,
  "is_staff": false,
  "confidence": 0.87,
  "metadata": {
    "queue_depth": null,
    "sku_zone": "SKINCARE",
    "session_seq": 4
  }
}
```

Key design decisions:
- `is_staff` always present (not absent for staff) — allows filtering without null checks
- `zone_id` nullable (null for ENTRY/EXIT events) — consistent shape across all event types
- `metadata` uses `extra="allow"` in Pydantic — forward-compatible with new fields
- `confidence` always 0.0–1.0 — never suppressed even for low-confidence detections

---

## Stage 3 : Intelligence API

### Storage: SQLite with SQLAlchemy

SQLite was chosen for zero-config operation. `docker compose up` starts everything with no separate database daemon. WAL (Write-Ahead Logging) mode is enabled for concurrent read performance. Indexed on `(store_id, timestamp)`, `(store_id, visitor_id)`, and `event_type` for fast aggregation queries.

The ORM uses SQLAlchemy swapping to PostgreSQL requires only changing the connection string in `database.py`.

### Conversion Rate Correlation

POS data contains no `customer_id`. Correlation is time-window based: a visitor who was in the billing zone within ±5 minutes of a POS transaction timestamp is counted as converted. This matches the specification and is the standard approach used by commercial footfall analytics vendors.

### Idempotency

`POST /events/ingest` checks for each `event_id` in the database before inserting. Duplicate submissions return `status: "duplicate"` without error. The entire batch never fails wholesale each event is processed independently with partial-success semantics (accepted / duplicate / error per event).

### Anomaly Detection

Five anomaly types are computed on-demand (not pre-computed or cached):
- `BILLING_QUEUE_SPIKE` — queue depth ≥ 4 (WARN) or ≥ 6 (CRITICAL)
- `CONVERSION_DROP` — current rate > 30% below 7-day rolling average
- `DEAD_ZONE` — no zone visits in last 30 minutes
- `HIGH_ABANDONMENT` — abandonment rate ≥ 40%
- `LOW_VISITOR_TRAFFIC` — fewer than 2 visitors in last 60 minutes

Each anomaly has `severity` (INFO/WARN/CRITICAL) and `suggested_action` actionable text telling store staff what to do.

### Graceful Degradation

All API endpoints catch exceptions and return HTTP 503 with a structured JSON body (not a raw stack trace). The health endpoint explicitly tests database connectivity on every call.

---

## Stage 4 — Live Dashboard

The web dashboard at `localhost:8000/dashboard` uses Server-Sent Events (SSE) for real-time push. The server computes all metrics, funnel, heatmap, anomalies, and health every 3 seconds and pushes them as a single JSON payload. The browser renders without polling.

Video streaming uses MJPEG: the server runs `ffmpeg` to decode MP4 frames and streams them as `multipart/x-mixed-replace`. The browser `<img>` tag natively handles MJPEG streams.

---

## AI-Assisted Decisions

### 1. Re-ID Similarity Threshold : AI suggested 0.85, I lowered to 0.70

Initially, I used the AI-suggested(ChatGpt) threshold of 0.85 for Re-ID matching. While testing on the store footage, I noticed that some genuine re-entries were not being detected. For example, a customer who returned after a couple of minutes under slightly different lighting conditions only achieved a similarity score of around 0.78.

Since the main objective of the system is to avoid counting the same customer multiple times, missing a re-entry is a bigger issue than occasionally matching two similar-looking customers. Based on these observations, I reduced the threshold to 0.70, which gave more reliable re-entry detection on the provided videos.

### 2. Storage: AI suggested PostgreSQL + Redis, I chose SQLite

Gemini recommended using PostgreSQL along with Redis because they are commonly used in large-scale production systems. However, for this challenge, I felt that introducing additional services would make the setup more complicated than necessary.

The evaluation process requires the project to run smoothly using a simple Docker Compose setup. SQLite was sufficient for the amount of data being processed and removed the need to manage separate database and cache containers. To improve performance, I enabled WAL mode and added the required indexes. If the system needs to scale in the future, the database layer can be migrated to PostgreSQL with minimal changes.

### 3. Schema: AI suggested adding gender/age fields from sample_events.jsonl

While reviewing the sample events file, Claude suggested adding extra fields such as gender and age predictions. I decided not to include them because these fields are not part of the required output schema mentioned in the problem statement.

In addition, the provided footage contains blurred faces, making reliable age or gender estimation impractical. Including fields that the system cannot accurately generate would be misleading. For this reason, I kept the event schema limited to the fields required by the challenge specification.
