"""
detect.py — Main detection + tracking script.
Uses YOLOv8n (person class) + IoU tracker + Re-ID from tracker.py.
Emits structured events via emit.py.

Usage:
    python detect.py --video /path/to/clip.mp4 \
                     --store-id ST1008 \
                     --camera-id CAM3 \
                     --camera-type entry \
                     --output data/events_ST1008.jsonl \
                     [--api-url http://localhost:8000]
"""

import cv2
import json
import argparse
import logging
from pathlib import Path
from datetime import datetime, timezone, timedelta
from typing import Optional

import numpy as np

from tracker import PersonTracker
from emit import EventEmitter

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
logger = logging.getLogger("detect")


# ── Helpers ───────────────────────────────────────────────────────────────────

def load_layout(path: str) -> dict:
    with open(path) as f:
        return json.load(f)


def get_store(layout: dict, store_id: str) -> Optional[dict]:
    for s in layout["stores"]:
        if s["store_id"] == store_id:
            return s
    return None


def frame_timestamp(base_dt: datetime, frame_idx: int, fps: float) -> str:
    """Derive ISO-8601 UTC timestamp from clip base time + frame offset."""
    offset = timedelta(seconds=frame_idx / max(fps, 1.0))
    return (base_dt + offset).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def extract_clip_datetime(video_path: str) -> datetime:
    """
    Try to extract recording start time from CCTV overlay text via first frame.
    Falls back to file mtime, then 'now'.
    CCTV overlays typically have format DD/MM/YYYY HH:MM:SS (top-right corner).
    """
    # Attempt OCR of timestamp overlay (requires pytesseract; optional)
    try:
        import pytesseract
        cap = cv2.VideoCapture(video_path)
        ret, frame = cap.read()
        cap.release()
        if ret:
            h, w = frame.shape[:2]
            # Crop top-right region where timestamp overlay usually lives
            roi = frame[0:60, w//2:w]
            gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
            text = pytesseract.image_to_string(gray, config="--psm 7")
            # Try to parse DD/MM/YYYY HH:MM:SS
            import re
            m = re.search(r"(\d{2})[/.-](\d{2})[/.-](\d{4})\s+(\d{2}):(\d{2}):(\d{2})", text)
            if m:
                d, mo, yr, hh, mm, ss = m.groups()
                return datetime(int(yr), int(mo), int(d), int(hh), int(mm), int(ss),
                                tzinfo=timezone.utc)
    except Exception:
        pass  # pytesseract not available or parse failed

    # Fall back to file mtime
    try:
        mtime = Path(video_path).stat().st_mtime
        return datetime.fromtimestamp(mtime, tz=timezone.utc)
    except Exception:
        return datetime.now(tz=timezone.utc)


# ── Core detection loop ───────────────────────────────────────────────────────

def process_clip(
    video_path: str,
    store_id: str,
    camera_id: str,
    camera_type: str,
    zones: list,
    emitter: EventEmitter,
    conf_threshold: float = 0.35,
    skip_frames: int = 3,
    debug: bool = False,
):
    """
    Run YOLOv8 person detection + IoU tracking on one video clip.
    Emits structured events for every tracked person.
    """
    # ── Model load ────────────────────────────────────────────────────────────
    try:
        from ultralytics import YOLO
        model = YOLO("yolov8n.pt")   # downloads automatically on first run
    except ImportError:
        raise RuntimeError("pip install ultralytics   (required for detection)")

    # ── Open video ────────────────────────────────────────────────────────────
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise IOError(f"Cannot open video: {video_path}")

    fps        = cap.get(cv2.CAP_PROP_FPS) or 15.0
    total_f    = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    frame_w    = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    frame_h    = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    base_dt    = extract_clip_datetime(video_path)

    logger.info(
        f"[{store_id}/{camera_id}] {Path(video_path).name} "
        f"{total_f} frames @ {fps:.1f}fps  {frame_w}×{frame_h}  "
        f"base_ts={base_dt.isoformat()}"
    )

    tracker = PersonTracker(
        store_id=store_id,
        camera_id=camera_id,
        camera_type=camera_type,
        fps=fps,
        frame_w=frame_w,
        frame_h=frame_h,
    )

    frame_idx = 0
    processed = 0

    while True:
        ret, frame = cap.read()
        if not ret:
            break

        frame_idx += 1

        # ── Frame skip for speed (every Nth frame) ────────────────────────────
        if (frame_idx % skip_frames) != 0:
            continue
        processed += 1

        ts = frame_timestamp(base_dt, frame_idx, fps)

        # ── YOLOv8 inference (class 0 = person) ──────────────────────────────
        results = model(frame, classes=[0], conf=conf_threshold, verbose=False)

        detections = []
        for result in results:
            for box in result.boxes:
                x1, y1, x2, y2 = map(int, box.xyxy[0].cpu().numpy())
                conf = float(box.conf[0].cpu().numpy())
                cx   = (x1 + x2) // 2
                cy   = (y1 + y2) // 2
                # Filter out very small boxes (noise / reflections)
                if (x2 - x1) < 20 or (y2 - y1) < 40:
                    continue
                detections.append({
                    "bbox": [x1, y1, x2, y2],
                    "cx": cx, "cy": cy,
                    "confidence": conf,
                })

        # ── Tracker update ────────────────────────────────────────────────────
        events = tracker.update(
            detections=detections,
            frame_idx=frame_idx,
            timestamp=ts,
            zones=zones,
            frame=frame,
        )
        for ev in events:
            emitter.emit(ev)

        # ── Debug visualisation ───────────────────────────────────────────────
        if debug:
            vis = frame.copy()
            for d in detections:
                x1, y1, x2, y2 = d["bbox"]
                cv2.rectangle(vis, (x1, y1), (x2, y2), (0, 255, 0), 2)
                cv2.putText(vis, f"{d['confidence']:.2f}",
                            (x1, y1-5), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0,255,0), 1)
            # Draw active track IDs
            for t in tracker.tracks.values():
                cv2.putText(vis, t.visitor_id[:8],
                            (t.cx, t.cy), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255,200,0), 1)
            cv2.imshow(f"{store_id} | {camera_id}", vis)
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break

        if processed % 100 == 0:
            logger.info(f"  frame {frame_idx}/{total_f}  detections={len(detections)}  "
                        f"tracks={len(tracker.tracks)}  events_so_far={emitter.event_count}")

    # ── Flush remaining tracks at clip end ────────────────────────────────────
    final_ts = frame_timestamp(base_dt, frame_idx, fps)
    close_events = tracker.flush(timestamp=final_ts)
    for ev in close_events:
        emitter.emit(ev)

    cap.release()
    if debug:
        cv2.destroyAllWindows()

    logger.info(
        f"[{store_id}/{camera_id}] Done. "
        f"Processed {processed}/{total_f} frames. "
        f"Total events: {emitter.event_count}"
    )


# ── CLI entrypoint ────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Purplle Store Intelligence — Detection Pipeline"
    )
    parser.add_argument("--video",        required=True,  help="Path to video clip")
    parser.add_argument("--store-id",     required=True,  help="e.g. ST1008")
    parser.add_argument("--camera-id",    required=True,  help="e.g. CAM3")
    parser.add_argument("--camera-type",  required=True,
                        choices=["entry", "zone", "billing"])
    parser.add_argument("--layout",       default="data/store_layout.json")
    parser.add_argument("--output",       default="data/events_output.jsonl")
    parser.add_argument("--api-url",      default=None,
                        help="API base URL to stream events (e.g. http://localhost:8000)")
    parser.add_argument("--confidence",   type=float, default=0.35)
    parser.add_argument("--skip-frames",  type=int,   default=3,
                        help="Process every Nth frame (3 = 5fps from 15fps source)")
    parser.add_argument("--debug",        action="store_true",
                        help="Show annotated video window")
    args = parser.parse_args()

    layout = load_layout(args.layout)
    store  = get_store(layout, args.store_id)
    if not store:
        parser.error(f"Store {args.store_id} not found in {args.layout}")

    emitter = EventEmitter(output_path=args.output, api_url=args.api_url)

    process_clip(
        video_path=args.video,
        store_id=args.store_id,
        camera_id=args.camera_id,
        camera_type=args.camera_type,
        zones=store["zones"],
        emitter=emitter,
        conf_threshold=args.confidence,
        skip_frames=args.skip_frames,
        debug=args.debug,
    )

    emitter.close()


if __name__ == "__main__":
    main()
