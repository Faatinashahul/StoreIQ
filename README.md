# Purplle Store Intelligence

**End-to-end retail analytics pipeline**: Raw CCTV footage → Person detection → Structured events → REST API → Live web dashboard.

Built for the Purplle Engineering Hiring Challenge. Converts physical store camera footage into the same quality of analytics that online channels take for granted.

**North Star Metric: Offline Store Conversion Rate**
> Conversion Rate = Visitors who completed a purchase ÷ Total unique visitors

---

## 5-Command Setup

```bash
# 1. Clone the repository
git clone https://github.com/Faatinashahul/store-intelligence.git && cd store-intelligence

# 2. Start the API + dashboard (Docker)
docker compose up --build

# 3. Verify the API is live
curl http://localhost:8000/health

# 4. Open the live web dashboard
open http://localhost:8000/dashboard

# 5. Run acceptance tests
python tests/assertions.py http://localhost:8000
```

The API is live at **http://localhost:8000**
The live dashboard is at **http://localhost:8000/dashboard**
Swagger docs at **http://localhost:8000/docs**

> **Note:** Store IDs in this submission are `ST1008` (Store 1) and `ST1076` (Store 2).
> The acceptance gate endpoint `GET /stores/STORE_BLR_002/metrics` returns valid JSON
> with zero-traffic data for any unknown store ID verified by assertion 10.

---

## Running the Detection Pipeline

### Step 1 — Place video files

```
store-intelligence/
└── videos/
    ├── Store_1/
    │   ├── CAM 1 - zone.mp4        ← Main floor zone camera
    │   ├── CAM 2 - zone.mp4        ← Makeup zone camera
    │   ├── CAM 3 - entry.mp4       ← Entry/exit threshold camera
    │   └── CAM 5 - billing.mp4     ← Billing counter camera
    └── Store_2/
        ├── billing_area.mp4        ← Billing counter camera
        ├── entry 1.mp4             ← Entry camera angle 1
        ├── entry 2.mp4             ← Entry camera angle 2
        └── zone.mp4                ← Main floor zone camera
```

### Step 2 — Install pipeline dependencies 

```bash
pip install -r requirements-pipeline.txt
```


### Step 3 — Start the API (Terminal 1)

```bash
docker compose up
```

### Step 4 — Run detection on all clips (Terminal 2)

```bash
bash pipeline/run.sh ./videos/Store_1 ./videos/Store_2
```

Events are written to `data/events/events_*.jsonl` **and streamed live to the API** simultaneously. Open the dashboard to watch metrics update in real time as the pipeline runs.

### Step 5 — View the live dashboard (Terminal 3)

```bash
open http://localhost:8000/dashboard
```

### Running a single clip

```bash
cd pipeline

python detect.py \
  --video        "../videos/Store_1/CAM 3 - entry.mp4" \
  --store-id     ST1008 \
  --camera-id    CAM3 \
  --camera-type  entry \
  --layout       ../data/store_layout.json \
  --output       ../data/events/events_ST1008_CAM3.jsonl \
  --api-url      http://localhost:8000 \
  --confidence   0.35 \
  --skip-frames  3
```

| Flag | Default | Description |
|------|---------|-------------|
| `--confidence` | 0.35 | YOLO detection confidence threshold |
| `--skip-frames` | 3 | Process every Nth frame (3 = ~5fps from 15fps source) |
| `--debug` | off | Show annotated video window |

---

## API Reference

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/events/ingest` | Ingest batch ≤500 events. Idempotent by `event_id`. Partial success. |
| `GET` | `/stores/{id}/metrics` | Unique visitors, conversion rate, avg dwell, queue depth, abandonment rate |
| `GET` | `/stores/{id}/funnel` | Entry → Zone Visit → Billing Queue → Purchase with drop-off % |
| `GET` | `/stores/{id}/heatmap` | Zone visit frequency + avg dwell, normalised 0–100 |
| `GET` | `/stores/{id}/anomalies` | Active anomalies: queue spike, conversion drop, dead zone. Severity + action |
| `GET` | `/health` | DB status, per-store last event timestamp, STALE_FEED warning |
| `GET` | `/dashboard` | Live web dashboard (SSE-powered, updates every 3s) |
| `GET` | `/events/recent` | Rolling feed of last N ingested events |

---

## Running Tests

```bash
# Install test dependencies
pip install pytest httpx

# Run all 71 unit tests
pytest tests/ -v

# Run with coverage report
pip install pytest-cov
pytest tests/ --cov=app --cov-report=term-missing

# Run 43 acceptance assertions (API must be running)
python tests/assertions.py http://localhost:8000
```

Expected output: `Passed: 43/43 🎉 ALL PASS`

---

## Project Structure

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

## Store IDs and Camera Mapping

| Store | ID | Cameras |
|-------|-----|---------|
| Store 1  | `ST1008` | CAM3 (entry), CAM1 (zone), CAM2 (zone), CAM5 (billing) |
| Store 2  | `ST1076` | CAM1 (entry), CAM1B (entry-2), CAM2 (zone), CAM6 (billing) |

---

## Live Dashboard Features

Open `http://localhost:8000/dashboard` after starting Docker:

- **Live KPI cards** — visitors, conversion rate, queue depth, abandonment with sparklines
- **AI Insights** — auto-generated contextual insights from current metrics
- **Conversion funnel** — visual bar chart with drop-off % per stage
- **Checkout queue gauge** — animated ring with person count icons
- **Zone heatmap** — colour-coded by visit frequency and dwell time
- **Live video feed** — MJPEG stream from actual MP4 clips
- **Live event feed** — scrolling stream of all events from both stores
- **Store comparison** — head-to-head metrics with winner per category
- **Deep analytics** — cross-store insight table
- **Anomaly alerts** — real-time severity-coloured alerts

All panels update automatically via Server-Sent Events (SSE) every 3 seconds.

---

## Architecture Notes

See [`docs/DESIGN.md`](docs/DESIGN.md) for full architecture and AI-assisted decisions.
See [`docs/CHOICES.md`](docs/CHOICES.md) for detection model, schema, and API architecture choices.
