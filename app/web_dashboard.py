"""
web_dashboard.py — Serves the live web dashboard at GET /dashboard
Uses Server-Sent Events (SSE) for real-time push to browser.
"""
import json
import asyncio
from datetime import datetime, timezone
from fastapi import APIRouter
from fastapi.responses import HTMLResponse, StreamingResponse
from .events_feed import get_recent

router = APIRouter()

@router.get("/dashboard", response_class=HTMLResponse, include_in_schema=False)
async def dashboard():
    with open("/app/dashboard/index.html") as f:
        return HTMLResponse(f.read())

@router.get("/dashboard/stream")
async def dashboard_stream():
    """SSE endpoint — pushes live data to dashboard every 3 seconds."""
    async def event_generator():
        while True:
            from . import metrics as M, funnel as F, heatmap as H, anomalies as AN, health as HE
            data = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "stores": {}
            }
            for sid in ["ST1008", "ST1076"]:
                try:
                    m  = M.get_metrics(sid)
                    fn = F.get_funnel(sid)
                    hm = H.get_heatmap(sid)
                    an = AN.get_anomalies(sid)
                    data["stores"][sid] = {
                        "metrics":   m.model_dump(mode="json"),
                        "funnel":    fn.model_dump(mode="json"),
                        "heatmap":   hm.model_dump(mode="json"),
                        "anomalies": an.model_dump(mode="json"),
                    }
                except Exception:
                    data["stores"][sid] = {}
            try:
                h = HE.get_health()
                data["health"] = h.model_dump(mode="json")
            except Exception:
                data["health"] = {}
            data["events"] = get_recent(limit=20)
            yield f"data: {json.dumps(data)}\n\n"
            await asyncio.sleep(3)
    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


import os
import subprocess
from fastapi import Response
from fastapi.responses import StreamingResponse as SR

VIDEO_BASE = os.getenv("VIDEO_BASE", "/app/videos")

CAMERA_MAP = {
    "ST1008_CAM3": ("Store_1", "CAM 3 - entry.mp4"),
    "ST1008_CAM1": ("Store_1", "CAM 1 - zone.mp4"),
    "ST1008_CAM2": ("Store_1", "CAM 2 - zone.mp4"),
    "ST1008_CAM5": ("Store_1", "CAM 5 - billing.mp4"),
    "ST1076_CAM1": ("Store_2", "entry 1.mp4"),
    "ST1076_CAM2": ("Store_2", "zone.mp4"),
    "ST1076_CAM6": ("Store_2", "billing_area.mp4"),
}


def _gen_frames(video_path: str):
    """Yield MJPEG frames from a video file using ffmpeg."""
    cmd = [
        "ffmpeg", "-re", "-i", video_path,
        "-vf", "scale=854:480,fps=8",
        "-f", "image2pipe", "-vcodec", "mjpeg",
        "-q:v", "5", "-"
    ]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        boundary = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
        buf = b""
        while True:
            chunk = proc.stdout.read(4096)
            if not chunk:
                break
            buf += chunk
            # Find JPEG boundaries
            while True:
                start = buf.find(b"\xff\xd8")
                end   = buf.find(b"\xff\xd9", start + 2)
                if start == -1 or end == -1:
                    break
                frame = buf[start:end + 2]
                buf = buf[end + 2:]
                yield boundary + frame + b"\r\n"
        proc.wait()
    except Exception:
        return


@router.get("/dashboard/video/{cam_key}")
async def video_feed(cam_key: str):
    """MJPEG stream for a camera. cam_key = e.g. ST1008_CAM3"""
    if cam_key not in CAMERA_MAP:
        return Response("Camera not found", status_code=404)
    folder, filename = CAMERA_MAP[cam_key]
    path = os.path.join(VIDEO_BASE, folder, filename)
    if not os.path.exists(path):
        return Response(f"Video file not found: {path}", status_code=404)
    return SR(
        _gen_frames(path),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )
