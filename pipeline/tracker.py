"""
tracker.py — Multi-object tracker with IoU matching, appearance Re-ID,
zone transition logic, dwell timing, billing queue depth, and staff detection.
"""

import uuid
import logging
import numpy as np
from dataclasses import dataclass, field
from typing import Optional, Callable, List, Dict

logger = logging.getLogger(__name__)

# ── Tuning constants ──────────────────────────────────────────────────────────
IOU_MATCH_THRESHOLD   = 0.25   # min IoU to associate detection→track
MAX_MISSING_FRAMES    = 45     # frames before a lost track is dropped
DWELL_EMIT_INTERVAL_S = 30.0   # re-emit ZONE_DWELL every 30 s of continuous dwell
STAFF_MIN_DURATION_S  = 480.0  # 8 min continuously → classify as staff
REID_SIM_THRESHOLD    = 0.70   # histogram cosine similarity for Re-ID
REID_HISTORY          = 80     # number of completed sessions to keep for Re-ID
ENTRY_BAND_FRAC       = 0.40   # top 40 % of entry-camera frame = entry band
EXIT_BAND_FRAC        = 0.60   # bottom 40 % of frame = exit band


# ── Data classes ──────────────────────────────────────────────────────────────

@dataclass
class Track:
    track_id: str
    visitor_id: str
    bbox: List[int]          # [x1, y1, x2, y2]
    cx: int
    cy: int
    confidence: float
    first_frame: int
    last_frame: int
    first_ts: str
    last_ts: str
    is_staff: bool                    = False
    entry_counted: bool               = False
    exit_counted: bool                = False
    missing_frames: int               = 0
    current_zone: Optional[dict]      = None
    zone_enter_frame: int             = 0
    zone_enter_ts: str                = ""
    last_dwell_frame: int             = 0
    zones_visited: set                = field(default_factory=set)
    session_seq: int                  = 0
    histogram: Optional[np.ndarray]   = None
    # Entry direction detection
    entry_y_samples: List[int]        = field(default_factory=list)


@dataclass
class CompletedSession:
    visitor_id: str
    last_frame: int
    histogram: Optional[np.ndarray]


# ── Helper functions ──────────────────────────────────────────────────────────

def iou(a: List[int], b: List[int]) -> float:
    """Compute IoU of two [x1,y1,x2,y2] boxes."""
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    if inter == 0:
        return 0.0
    area_a = max(1, (a[2]-a[0]) * (a[3]-a[1]))
    area_b = max(1, (b[2]-b[0]) * (b[3]-b[1]))
    return inter / (area_a + area_b - inter)


def colour_histogram(frame: np.ndarray, bbox: List[int], bins: int = 32) -> Optional[np.ndarray]:
    """64-bin BGR histogram of bounding-box crop, L2-normalised."""
    try:
        x1, y1, x2, y2 = [max(0, v) for v in bbox]
        crop = frame[y1:y2, x1:x2]
        if crop.size == 0:
            return None
        hist = np.zeros(bins * 3, dtype=np.float32)
        for c in range(min(3, crop.shape[2] if crop.ndim == 3 else 1)):
            ch = crop[:, :, c].flatten() if crop.ndim == 3 else crop.flatten()
            h, _ = np.histogram(ch, bins=bins, range=(0, 256))
            hist[c*bins:(c+1)*bins] = h.astype(np.float32)
        norm = np.linalg.norm(hist)
        return hist / (norm + 1e-8)
    except Exception:
        return None


def cosine_sim(a: Optional[np.ndarray], b: Optional[np.ndarray]) -> float:
    if a is None or b is None:
        return 0.0
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-8))


def point_in_poly(px: float, py: float, poly: List[List[float]]) -> bool:
    """Ray-casting point-in-polygon."""
    n, inside = len(poly), False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > py) != (yj > py)) and (px < (xj-xi)*(py-yi)/(yj-yi+1e-9)+xi):
            inside = not inside
        j = i
    return inside


# ── Main Tracker class ────────────────────────────────────────────────────────

class PersonTracker:
    """
    Per-camera stateful tracker.

    Responsibilities
    ────────────────
    • Associate frame detections to existing tracks via greedy IoU matching.
    • Maintain track lifecycle: create → update → drop (emit EXIT on drop).
    • Detect entry / exit direction from y-position movement (entry cameras).
    • Classify zones per frame using store_layout polygons.
    • Emit ZONE_ENTER / ZONE_EXIT / ZONE_DWELL events on transitions.
    • Track billing queue depth; emit BILLING_QUEUE_JOIN / ABANDON.
    • Detect staff by session duration heuristic.
    • Re-ID: match a new detection against recently completed sessions via
      colour histogram cosine similarity → emit REENTRY if matched.
    """

    def __init__(
        self,
        store_id: str,
        camera_id: str,
        camera_type: str,   # 'entry' | 'zone' | 'billing'
        fps: float,
        frame_w: int,
        frame_h: int,
    ):
        self.store_id   = store_id
        self.camera_id  = camera_id
        self.camera_type = camera_type
        self.fps        = max(fps, 1.0)
        self.frame_w    = frame_w
        self.frame_h    = frame_h

        self.tracks: Dict[str, Track] = {}
        self.completed: List[CompletedSession] = []
        self._uid = 0

        self.billing_queue_depth = 0

        # Entry / exit bands (y-pixel thresholds)
        self._entry_y_max = int(frame_h * ENTRY_BAND_FRAC)
        self._exit_y_min  = int(frame_h * EXIT_BAND_FRAC)

    # ── internal helpers ──────────────────────────────────────────────────────

    def _new_visitor_id(self) -> str:
        self._uid += 1
        return f"VIS_{uuid.uuid4().hex[:6].upper()}"

    def _new_track_id(self) -> str:
        self._uid += 1
        return f"TRK_{self._uid:05d}"

    def _frames_to_sec(self, frames: int) -> float:
        return frames / self.fps

    def _classify_zone(
        self,
        cx: int, cy: int,
        zones: List[dict],
    ) -> Optional[dict]:
        """Return the first zone whose polygon contains (cx, cy) for this camera."""
        for zone in zones:
            if self.camera_id not in zone.get("camera_ids", []):
                continue
            poly = zone.get("polygon", [])
            if not poly:
                continue
            # Polygon coords are in frame pixels (1920×1080 reference).
            # Scale to actual frame size.
            sw = self.frame_w / 1920.0
            sh = self.frame_h / 1080.0
            scaled = [[p[0]*sw, p[1]*sh] for p in poly]
            if point_in_poly(cx, cy, scaled):
                return zone
        return None

    def _match(self, detections: List[dict]):
        """Greedy IoU matching → (matched pairs, unmatched_det_indices, unmatched_track_ids)."""
        tids = list(self.tracks.keys())
        if not tids or not detections:
            return [], list(range(len(detections))), tids

        matrix = np.zeros((len(detections), len(tids)), dtype=np.float32)
        for di, det in enumerate(detections):
            for ti, tid in enumerate(tids):
                matrix[di, ti] = iou(det["bbox"], self.tracks[tid].bbox)

        matched, used_d, used_t = [], set(), set()
        # Iterate in descending score order
        flat = np.argsort(-matrix.flatten())
        for idx in flat:
            di, ti = divmod(int(idx), len(tids))
            if matrix[di, ti] < IOU_MATCH_THRESHOLD:
                break
            if di in used_d or ti in used_t:
                continue
            matched.append((di, tids[ti]))
            used_d.add(di)
            used_t.add(ti)

        unmatched_dets   = [i for i in range(len(detections)) if i not in used_d]
        unmatched_tracks = [tids[i] for i in range(len(tids)) if i not in used_t]
        return matched, unmatched_dets, unmatched_tracks

    def _reid(self, hist: Optional[np.ndarray]) -> Optional[CompletedSession]:
        """Try to find a matching completed session via histogram similarity."""
        best_score, best = REID_SIM_THRESHOLD, None
        for sess in self.completed[-REID_HISTORY:]:
            s = cosine_sim(hist, sess.histogram)
            if s > best_score:
                best_score, best = s, sess
        return best

    def _make_event(
        self, etype: str, track: Track, ts: str,
        zone: Optional[dict] = None,
        dwell_ms: int = 0,
        queue_depth: Optional[int] = None,
    ) -> dict:
        track.session_seq += 1
        return {
            "event_id":   str(uuid.uuid4()),
            "store_id":   self.store_id,
            "camera_id":  self.camera_id,
            "visitor_id": track.visitor_id,
            "event_type": etype,
            "timestamp":  ts,
            "zone_id":    zone["zone_id"] if zone else None,
            "dwell_ms":   dwell_ms,
            "is_staff":   track.is_staff,
            "confidence": round(track.confidence, 4),
            "metadata": {
                "queue_depth":  queue_depth,
                "sku_zone":     zone.get("sku_zone") if zone else None,
                "session_seq":  track.session_seq,
            },
        }

    def _close_track(self, track: Track, frame_idx: int, ts: str) -> List[dict]:
        """
        Drop a track: emit ZONE_EXIT (+ BILLING_QUEUE_ABANDON if needed), then EXIT.
        Reclassify as staff if duration exceeds threshold.
        """
        events = []
        duration_s = self._frames_to_sec(frame_idx - track.first_frame)

        # Staff reclassification
        if duration_s >= STAFF_MIN_DURATION_S:
            track.is_staff = True

        if not track.is_staff:
            # Close current zone
            if track.current_zone:
                dwell_ms = int(self._frames_to_sec(frame_idx - track.zone_enter_frame) * 1000)
                events.append(self._make_event("ZONE_EXIT", track, ts, track.current_zone, dwell_ms))

                if track.current_zone.get("zone_type") == "BILLING":
                    self.billing_queue_depth = max(0, self.billing_queue_depth - 1)
                    events.append(self._make_event(
                        "BILLING_QUEUE_ABANDON", track, ts,
                        track.current_zone, dwell_ms,
                        queue_depth=self.billing_queue_depth,
                    ))

            if track.entry_counted and not track.exit_counted:
                track.exit_counted = True
                events.append(self._make_event("EXIT", track, ts))

        # Save for Re-ID
        self.completed.append(CompletedSession(
            visitor_id=track.visitor_id,
            last_frame=frame_idx,
            histogram=track.histogram,
        ))
        if len(self.completed) > REID_HISTORY * 2:
            self.completed = self.completed[-REID_HISTORY:]
        return events

    # ── public API ────────────────────────────────────────────────────────────

    def update(
        self,
        detections: List[dict],
        frame_idx: int,
        timestamp: str,
        zones: List[dict],
        frame: Optional[np.ndarray] = None,
    ) -> List[dict]:
        """
        Process one frame. Returns list of event dicts to emit.

        Parameters
        ----------
        detections : list of dicts with keys: bbox [x1,y1,x2,y2], cx, cy, confidence
        frame_idx  : absolute frame number in the clip
        timestamp  : ISO-8601 UTC string for this frame
        zones      : zone list from store_layout.json for this store
        frame      : raw BGR numpy array (for histogram Re-ID); optional
        """
        events = []
        matched, unmatched_dets, unmatched_tracks = self._match(detections)

        # ── Update matched tracks ─────────────────────────────────────────────
        for di, tid in matched:
            det = detections[di]
            t = self.tracks[tid]
            t.bbox, t.cx, t.cy = det["bbox"], det["cx"], det["cy"]
            t.confidence = det["confidence"]
            t.last_frame = frame_idx
            t.last_ts    = timestamp
            t.missing_frames = 0

            if frame is not None:
                h = colour_histogram(frame, det["bbox"])
                if h is not None:
                    t.histogram = h  # keep latest

            zone = self._classify_zone(det["cx"], det["cy"], zones)
            prev_zone_id = (t.current_zone or {}).get("zone_id")
            new_zone_id  = (zone or {}).get("zone_id")

            if new_zone_id != prev_zone_id:
                # ── Zone exit ─────────────────────────────────────────────────
                if t.current_zone and not t.is_staff:
                    dwell_ms = int(self._frames_to_sec(frame_idx - t.zone_enter_frame) * 1000)
                    events.append(self._make_event("ZONE_EXIT", t, timestamp, t.current_zone, dwell_ms))
                    if t.current_zone.get("zone_type") == "BILLING":
                        self.billing_queue_depth = max(0, self.billing_queue_depth - 1)

                # ── Zone enter ────────────────────────────────────────────────
                if zone and not t.is_staff:
                    t.zones_visited.add(new_zone_id)
                    t.zone_enter_frame = frame_idx
                    t.zone_enter_ts    = timestamp
                    t.last_dwell_frame = frame_idx

                    etype = "ZONE_ENTER"
                    q_depth = None
                    if zone.get("zone_type") == "BILLING":
                        self.billing_queue_depth += 1
                        q_depth = self.billing_queue_depth
                        if self.billing_queue_depth > 1:
                            etype = "BILLING_QUEUE_JOIN"

                    events.append(self._make_event(etype, t, timestamp, zone, 0, q_depth))

                t.current_zone = zone

            else:
                # Still in same zone — check periodic ZONE_DWELL
                if zone and not t.is_staff and t.zone_enter_frame > 0:
                    secs_since_dwell = self._frames_to_sec(frame_idx - t.last_dwell_frame)
                    if secs_since_dwell >= DWELL_EMIT_INTERVAL_S:
                        total_dwell = int(self._frames_to_sec(frame_idx - t.zone_enter_frame) * 1000)
                        events.append(self._make_event("ZONE_DWELL", t, timestamp, zone, total_dwell))
                        t.last_dwell_frame = frame_idx

            # ── Entry / Exit direction (entry-camera only) ────────────────────
            if self.camera_type == "entry":
                if det["cy"] <= self._entry_y_max:
                    t.entry_y_samples.append(det["cy"])

                elif len(t.entry_y_samples) >= 2 and not t.entry_counted:
                    # Person moved from top band downward → ENTRY into store
                    t.entry_counted = True
                    events.append(self._make_event("ENTRY", t, timestamp))

                elif det["cy"] >= self._exit_y_min and t.entry_counted and not t.exit_counted:
                    # Person moved toward top of frame (exit direction)
                    t.exit_counted = True
                    events.append(self._make_event("EXIT", t, timestamp))

        # ── Handle tracks not seen this frame ─────────────────────────────────
        for tid in unmatched_tracks:
            t = self.tracks[tid]
            t.missing_frames += 1
            if t.missing_frames > MAX_MISSING_FRAMES:
                evts = self._close_track(t, t.last_frame, t.last_ts)
                events.extend(evts)
                del self.tracks[tid]

        # ── Spawn new tracks for unmatched detections ─────────────────────────
        for di in unmatched_dets:
            det = detections[di]
            hist = colour_histogram(frame, det["bbox"]) if frame is not None else None

            # Try Re-ID against completed sessions
            reid = self._reid(hist)
            if reid:
                visitor_id = reid.visitor_id
                reentry    = True
            else:
                visitor_id = self._new_visitor_id()
                reentry    = False

            tid = self._new_track_id()
            t = Track(
                track_id=tid,
                visitor_id=visitor_id,
                bbox=det["bbox"],
                cx=det["cx"],
                cy=det["cy"],
                confidence=det["confidence"],
                first_frame=frame_idx,
                last_frame=frame_idx,
                first_ts=timestamp,
                last_ts=timestamp,
                histogram=hist,
            )
            self.tracks[tid] = t

            if reentry:
                events.append(self._make_event("REENTRY", t, timestamp))
            elif self.camera_type != "entry":
                # Non-entry cameras: count person immediately as "inside"
                t.entry_counted = True
                events.append(self._make_event("ENTRY", t, timestamp))
            # For entry cameras, wait for directional confirmation (handled above)

        return events

    def flush(self, timestamp: str) -> List[dict]:
        """Close all remaining active tracks (end of clip)."""
        events = []
        for tid, t in list(self.tracks.items()):
            events.extend(self._close_track(t, t.last_frame, timestamp))
        self.tracks.clear()
        return events
