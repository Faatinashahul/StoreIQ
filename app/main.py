"""
main.py — FastAPI application for Purplle Store Intelligence API.

Endpoints:
  POST /events/ingest
  GET  /stores/{store_id}/metrics
  GET  /stores/{store_id}/funnel
  GET  /stores/{store_id}/heatmap
  GET  /stores/{store_id}/anomalies
  GET  /health
"""

import time
import uuid
import logging
import traceback
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, Request, HTTPException, status
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from .database import init_db
from .models import IngestRequest, IngestResponse
from .ingestion import ingest_events
from .events_feed import get_recent
from .web_dashboard import router as dashboard_router
from .metrics import get_metrics
from .funnel import get_funnel
from .heatmap import get_heatmap
from .anomalies import get_anomalies
from .health import get_health

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
logger = logging.getLogger("api")


# ── App lifespan ──────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Initialising database …")
    init_db()
    logger.info("API ready.")
    yield
    logger.info("Shutting down.")


app = FastAPI(
    title="Purplle Store Intelligence API",
    description="Real-time retail analytics from CCTV → events → insights",
    version="1.0.0",
    lifespan=lifespan,
)

app.include_router(dashboard_router)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Request logging middleware ─────────────────────────────────────────────────
@app.middleware("http")
async def request_logger(request: Request, call_next):
    trace_id  = str(uuid.uuid4())[:8]
    store_id  = request.path_params.get("store_id", "-")
    start     = time.perf_counter()

    request.state.trace_id = trace_id
    response = await call_next(request)

    latency_ms = round((time.perf_counter() - start) * 1000, 1)
    logger.info(
        f"trace_id={trace_id} store_id={store_id} "
        f"method={request.method} path={request.url.path} "
        f"status={response.status_code} latency_ms={latency_ms}"
    )
    response.headers["X-Trace-Id"] = trace_id
    return response


# ── Exception handlers ─────────────────────────────────────────────────────────
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error(f"Unhandled exception: {exc}\n{traceback.format_exc()}")
    return JSONResponse(
        status_code=500,
        content={
            "error": "internal_server_error",
            "message": "An unexpected error occurred.",
            "trace_id": getattr(request.state, "trace_id", "unknown"),
        },
    )


# ── Routes ─────────────────────────────────────────────────────────────────────

@app.post(
    "/events/ingest",
    response_model=IngestResponse,
    status_code=status.HTTP_207_MULTI_STATUS,
    summary="Ingest a batch of store events (idempotent by event_id)",
)
async def ingest(request: Request, payload: IngestRequest):
    """
    Accept up to 500 events per call.
    Returns per-event status: accepted | duplicate | error.
    Idempotent: re-submitting the same event_id returns duplicate, not an error.
    """
    result = ingest_events(payload)

    # Push accepted events into rolling live feed for dashboard
    from .events_feed import push_events
    accepted_ids = {r.event_id for r in result.results if r.status == "accepted"}
    push_events([e.model_dump(mode="json") for e in payload.events
                 if e.event_id in accepted_ids])

    logger.info(
        f"trace_id={getattr(request.state,'trace_id','-')} "
        f"ingest accepted={result.accepted} dup={result.duplicates} err={result.errors} "
        f"event_count={len(payload.events)}"
    )
    return result


@app.get(
    "/stores/{store_id}/metrics",
    summary="Real-time store metrics: visitors, conversion, dwell, queue",
)
async def metrics(store_id: str):
    try:
        return get_metrics(store_id)
    except Exception as e:
        logger.error(f"metrics error store={store_id}: {e}")
        raise HTTPException(503, detail={"error": "metrics_unavailable", "message": str(e)})


@app.get(
    "/stores/{store_id}/funnel",
    summary="Conversion funnel: Entry → Zone → Billing → Purchase",
)
async def funnel(store_id: str):
    try:
        return get_funnel(store_id)
    except Exception as e:
        logger.error(f"funnel error store={store_id}: {e}")
        raise HTTPException(503, detail={"error": "funnel_unavailable", "message": str(e)})


@app.get(
    "/stores/{store_id}/heatmap",
    summary="Zone visit frequency + dwell heatmap, normalised 0–100",
)
async def heatmap(store_id: str):
    try:
        return get_heatmap(store_id)
    except Exception as e:
        logger.error(f"heatmap error store={store_id}: {e}")
        raise HTTPException(503, detail={"error": "heatmap_unavailable", "message": str(e)})


@app.get(
    "/stores/{store_id}/anomalies",
    summary="Active anomalies: queue spike, conversion drop, dead zone",
)
async def anomalies(store_id: str):
    try:
        return get_anomalies(store_id)
    except Exception as e:
        logger.error(f"anomalies error store={store_id}: {e}")
        raise HTTPException(503, detail={"error": "anomalies_unavailable", "message": str(e)})


@app.get(
    "/events/recent",
    summary="Rolling feed of last N ingested events (for live dashboard)",
)
async def events_recent(store_id: str = None, limit: int = 25):
    return {"events": get_recent(store_id=store_id, limit=min(limit, 100))}


@app.get(
    "/health",
    summary="Service health, DB status, per-store feed freshness",
)
async def health():
    return get_health()


@app.get("/", include_in_schema=False)
async def root():
    return {
        "service": "Purplle Store Intelligence API",
        "version": "1.0.0",
        "docs": "/docs",
        "health": "/health",
    }
