#!/usr/bin/env bash
# run.sh — Process all clips for both stores and ingest into the API
#
# Run from ANYWHERE — paths are resolved to absolute before cd-ing:
#   bash pipeline/run.sh ./videos/Store_1 ./videos/Store_2
#   bash run.sh /absolute/path/Store_1 /absolute/path/Store_2
#
# Env overrides:
#   API_URL=http://localhost:8000  CONF=0.35  SKIP=3

set -euo pipefail

# ── Resolve script location so we can find detect.py and data/ regardless of cwd
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

# ── Resolve video dirs to absolute paths BEFORE any cd
STORE1_RAW="${1:-$PROJECT_DIR/videos/Store_1}"
STORE2_RAW="${2:-$PROJECT_DIR/videos/Store_2}"
STORE1_DIR="$(cd "$STORE1_RAW" 2>/dev/null && pwd || echo "$STORE1_RAW")"
STORE2_DIR="$(cd "$STORE2_RAW" 2>/dev/null && pwd || echo "$STORE2_RAW")"

LAYOUT="$PROJECT_DIR/data/store_layout.json"
OUTPUT_DIR="$PROJECT_DIR/data/events"
API_URL="${API_URL:-http://localhost:8000}"
CONF="${CONF:-0.35}"
SKIP="${SKIP:-3}"

mkdir -p "$OUTPUT_DIR"

echo "============================================================"
echo "  Purplle Store Intelligence — Detection Pipeline"
echo "  API:     $API_URL"
echo "  Store 1: $STORE1_DIR"
echo "  Store 2: $STORE2_DIR"
echo "  Output:  $OUTPUT_DIR"
echo "============================================================"

# Change to pipeline dir so Python imports work correctly
cd "$SCRIPT_DIR"

run_clip() {
  local VIDEO="$1" STORE="$2" CAM="$3" TYPE="$4" OUT="$5"
  if [ -f "$VIDEO" ]; then
    echo "  → $CAM ($TYPE): $(basename "$VIDEO")"
    python detect.py \
      --video       "$VIDEO" \
      --store-id    "$STORE" \
      --camera-id   "$CAM" \
      --camera-type "$TYPE" \
      --layout      "$LAYOUT" \
      --output      "$OUT" \
      --api-url     "$API_URL" \
      --confidence  "$CONF" \
      --skip-frames "$SKIP"
  else
    echo "  ✗ $CAM ($TYPE): file not found — $VIDEO"
  fi
}

# ── STORE 1 (ST1008) ─────────────────────────────────────────────────────────
echo ""
echo "── Store 1 (ST1008) ──"
run_clip "$STORE1_DIR/CAM 3 - entry.mp4"   ST1008 CAM3 entry   "$OUTPUT_DIR/events_ST1008_CAM3.jsonl"
run_clip "$STORE1_DIR/CAM 1 - zone.mp4"    ST1008 CAM1 zone    "$OUTPUT_DIR/events_ST1008_CAM1.jsonl"
run_clip "$STORE1_DIR/CAM 2 - zone.mp4"    ST1008 CAM2 zone    "$OUTPUT_DIR/events_ST1008_CAM2.jsonl"
run_clip "$STORE1_DIR/CAM 5 - billing.mp4" ST1008 CAM5 billing "$OUTPUT_DIR/events_ST1008_CAM5.jsonl"

# ── STORE 2 (ST1076) ─────────────────────────────────────────────────────────
echo ""
echo "── Store 2 (ST1076) ──"
run_clip "$STORE2_DIR/entry 1.mp4"       ST1076 CAM1  entry   "$OUTPUT_DIR/events_ST1076_CAM1.jsonl"
run_clip "$STORE2_DIR/entry 2.mp4"       ST1076 CAM1B entry   "$OUTPUT_DIR/events_ST1076_CAM1B.jsonl"
run_clip "$STORE2_DIR/zone.mp4"          ST1076 CAM2  zone    "$OUTPUT_DIR/events_ST1076_CAM2.jsonl"
run_clip "$STORE2_DIR/billing_area.mp4"  ST1076 CAM6  billing "$OUTPUT_DIR/events_ST1076_CAM6.jsonl"

echo ""
echo "============================================================"
echo "  All clips processed."
echo "  Event files:"
ls -lh "$OUTPUT_DIR/" 2>/dev/null || echo "  (none)"
echo "============================================================"