# CHOICES.md — Three Key Architectural Decisions

## Decision 1: Detection Model — YOLOv8n

### Options Considered

| Model | Pros | Cons |
|-------|------|------|
| YOLOv8n | Fast (50fps CPU), 1-class detection, auto-downloads 6MB weights | Less accurate on heavy occlusion |
| YOLOv8m | Better accuracy on crowded scenes | 3× slower, marginal on CPU |
| RT-DETR | Transformer attention — strong on crowds and occlusion | Requires GPU for real-time; overkill for single-class |
| MediaPipe | Very fast, no heavy deps | Pose-only, no bounding boxes, harder to track |
| YOLOv9 | Improved architecture over v8 | Larger weights, slower inference, less ecosystem support |

### What AI Suggested

ChatGpt suggested RT-DETR, arguing that its attention mechanism handles partial occlusion better than YOLOv8's anchor-based approach. It also suggested using GPT-4V or Claude Vision for zone classification one frame per 30 seconds, sent to a VLM to classify which product zone a customer is standing in.

### What I Chose and Why

**YOLOv8n** for three concrete reasons:

1. **The task is single-class at retail density.** We detect only person (class 0). YOLOv8n achieves >85% person AP on COCO at retail crowd density. RT-DETR's advantage is on multi-class detection and extreme crowd scenes neither applies here.

2. **The acceptance gate requires CPU-only Docker.** YOLOv8n runs at ~50fps on CPU. RT-DETR is 8-12fps on CPU too slow to process 20-minute clips in reasonable time. The submission must run via `docker compose up` on any evaluator's machine without GPU.

3. **Auto-downloads.** YOLOv8n weights (6MB) download on first run via `ultralytics`. Zero manual setup.

**Why not a VLM for zone classification?**

ChatGpt's suggestion was interesting but infeasible at inference scale. GPT-4V / Claude Vision latency is 2-5 seconds per API call. At 15fps (even with frame skipping at 5fps), sending frames to a VLM would create a 10-second lag per frame and cost hundreds of dollars per 20-minute clip. Rule-based polygon classification (ray-casting from `store_layout.json`) achieves equivalent accuracy at 0.001ms per frame. I would revisit VLM zone classification for a per-session summary image (one call per visitor session) rather than per-frame.

**On partial occlusion (billing clip):** When YOLO confidence drops below 0.35 for a partially occluded person, the detection is dropped for that frame but the track persists for `MAX_MISSING_FRAMES=45` frames before being closed. This means a person obscured for 3 seconds (45 frames at 15fps) stays tracked. Longer occlusions close the track, but the Re-ID system can re-associate them if they reappear with similar appearance.

---

## Decision 2: Event Schema Design

### Options Considered

1. **Minimal schema** — only `store_id`, `visitor_id`, `event_type`, `timestamp`. Simple but loses zone, queue, and session context that the API queries need.

2. **PDF specification schema** — exact fields from the problem statement: `event_id`, `store_id`, `camera_id`, `visitor_id`, `event_type`, `timestamp`, `zone_id`, `dwell_ms`, `is_staff`, `confidence`, `metadata{queue_depth, sku_zone, session_seq}`.

3. **Extended schema** — add `gender_pred`, `age_bucket`, `group_id`, `group_size` (matching the `sample_events.jsonl` format).

### What AI Suggested

Claude suggested option 3, noting that the sample events file included gender, age, and group fields. It argued that these would enable richer analytics (demographic segmentation, group conversion analysis).

### What I Chose and Why

**Option 2 — PDF specification exactly.**

Three reasons I disagreed with Claude:

1. **Faces are blurred.** All footage has full-face blur applied. Gender and age prediction from blurred faces is not feasible with any current model. Adding fields that the detection layer cannot populate would be dishonest.

2. **The scoring harness tests against the PDF schema.** Adding undocumented fields risks schema mismatches with the automated correctness tests.

3. **The sample_events.jsonl is from a different internal system**, one with face recognition enabled. It is explicitly provided to "help validate your detection layer", not as a schema source of truth.

**Design principles I applied:**
- `is_staff` always present as boolean (not absent for staff events) — consistent shape
- `zone_id` nullable for ENTRY/EXIT — avoids special-casing in consumers
- `metadata` uses Pydantic `extra="allow"` — forward-compatible without breaking changes
- `confidence` on every event, never suppressed — required by the PDF scoring criteria

---

## Decision 3: API Architecture — SQLite + FastAPI (no Redis, no Kafka)

### Options Considered

| Architecture | Pros | Cons |
|---|---|---|
| SQLite + FastAPI | Zero config, single-file DB, `docker compose up` just works | Not horizontally scalable |
| PostgreSQL + FastAPI | Production-grade, full ACID, connection pooling | Requires separate container + daemon |
| PostgreSQL + Redis cache | Fast metric reads, cache invalidation | Two extra containers, operational complexity |
| Kafka + consumer | True real-time streaming | Major operational overhead, needs Zookeeper |

### What AI Suggested

Gemini suggested PostgreSQL as primary storage with Redis caching for metric endpoints (30-second TTL), reasoning that at 40 stores sending events in real time, SQLite would become a bottleneck. It also suggested Kafka for the event stream between the detection pipeline and API.

### What I Chose and Why

**SQLite with WAL mode + FastAPI, no cache, no Kafka.**

**I partially agreed with Gemini on the production concern**, at 40 live stores, SQLite would eventually bottleneck. But I disagreed that this was the right trade-off for this submission:

1. **The acceptance gate is `docker compose up` with no manual steps.** PostgreSQL requires a separate container. Redis requires another. Kafka requires Zookeeper. Each additional service adds a surface area for evaluation failures. The problem statement explicitly says "SQLite is fine."

2. **Volume doesn't justify it.** The test set is 2 stores × 3 cameras × 20-minute clips = appx 36,000 events. SQLite with proper indexing handles millions of rows at sub-100ms query time for this dataset.

3. **On-demand vs cached metrics.** The PDF says metrics must be "real-time not cached from yesterday." A 30-second Redis TTL is technically cached. Direct SQL aggregation on indexed columns is genuinely real-time.

**What would make me change this decision:**

If the test set included 40 stores simultaneously with continuous event streams (~8M events/day), I would migrate to:
- PostgreSQL with connection pooling (pgbouncer)
- Materialized views refreshed every 60 seconds for metrics
- Redis read-through cache with 30-second TTL for dashboard endpoints
- This migration requires changing one `DATABASE_URL` environment variable, the ORM code is identical

**On the "what breaks first at 40 stores" question** (the follow-up question from the PDF):

The first thing that breaks is the `GET /stores/{id}/metrics` endpoint. It runs 5 separate SQL aggregation queries per request. At 40 stores × 5 queries × 2 workers = 400 concurrent queries during a dashboard refresh cycle. SQLite's WAL mode handles concurrent reads but the aggregation cost (full-table scans on the events table) would cause latency spikes above 500ms. The fix is PostgreSQL + an async ORM (asyncpg) + materialized views pre-computing the metrics on a 60-second schedule.
