"""
assertions.py — 10 acceptance-gate assertions covering BOTH stores.
Tests every requirement from the PDF scoring criteria.

Run with:
    python tests/assertions.py http://localhost:8000
"""

import sys
import uuid
import requests
from datetime import datetime, timezone, timedelta

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
PASS, FAIL = "✅", "❌"
results = []

# Both stores get tested
STORES = {"ST1008": "Store 1", "ST1076": "Store 2"}

# Unique run ID so re-runs don't collide with existing DB data
RUN = uuid.uuid4().hex[:8]


def check(name: str, cond: bool, detail: str = ""):
    msg = f"{PASS if cond else FAIL} {name}"
    if detail:
        msg += f"  ({detail})"
    print(msg)
    results.append(cond)
    return cond


def ingest(events: list) -> dict:
    r = requests.post(f"{BASE}/events/ingest", json={"events": events}, timeout=10)
    assert r.status_code == 207, f"Ingest {r.status_code}: {r.text[:200]}"
    return r.json()


def ev(store_id: str, visitor_id: str, event_type: str, **kw) -> dict:
    return {
        "event_id":   str(uuid.uuid4()),
        "store_id":   store_id,
        "camera_id":  kw.get("camera_id", "CAM1"),
        "visitor_id": visitor_id,
        "event_type": event_type,
        "timestamp":  kw.get("timestamp", datetime.now(timezone.utc).isoformat()),
        "zone_id":    kw.get("zone_id"),
        "dwell_ms":   kw.get("dwell_ms", 0),
        "is_staff":   kw.get("is_staff", False),
        "confidence": kw.get("confidence", 0.88),
        "metadata": {
            "queue_depth": kw.get("queue_depth"),
            "sku_zone":    kw.get("sku_zone"),
            "session_seq": kw.get("session_seq", 1),
        },
    }


print(f"\n{'='*60}")
print(f"  Purplle Store Intelligence — Acceptance Assertions")
print(f"  API: {BASE}")
print(f"  Run ID: {RUN}")
print(f"{'='*60}\n")

# ══════════════════════════════════════════════════════════════
# SEED DATA — both stores, covering all event types
# ══════════════════════════════════════════════════════════════

for sid in STORES:
    c1 = f"VIS_C1_{sid}_{RUN}"
    c2 = f"VIS_C2_{sid}_{RUN}"
    c3 = f"VIS_C3_{sid}_{RUN}"   # will re-enter
    st = f"VIS_ST_{sid}_{RUN}"   # staff — must be excluded

    batch = [
        # 3 customer entries (tests group entry → 3 ENTRY events)
        ev(sid, c1, "ENTRY",      camera_id="CAM3"),
        ev(sid, c2, "ENTRY",      camera_id="CAM3"),
        ev(sid, c3, "ENTRY",      camera_id="CAM3"),
        # Zone visits
        ev(sid, c1, "ZONE_ENTER", zone_id="ZONE_KBEAUTY",  sku_zone="SKINCARE"),
        ev(sid, c2, "ZONE_ENTER", zone_id="ZONE_MAKEUP",   sku_zone="MAKEUP"),
        ev(sid, c3, "ZONE_ENTER", zone_id="ZONE_KBEAUTY",  sku_zone="SKINCARE"),
        # Dwell (30s+)
        ev(sid, c1, "ZONE_DWELL", zone_id="ZONE_KBEAUTY",  dwell_ms=35000),
        ev(sid, c2, "ZONE_DWELL", zone_id="ZONE_MAKEUP",   dwell_ms=42000),
        # Billing queue
        ev(sid, c1, "BILLING_QUEUE_JOIN",    zone_id="ZONE_BILLING", queue_depth=2),
        ev(sid, c2, "BILLING_QUEUE_JOIN",    zone_id="ZONE_BILLING", queue_depth=2),
        ev(sid, c2, "BILLING_QUEUE_ABANDON", zone_id="ZONE_BILLING"),  # c2 abandons
        # Zone exits
        ev(sid, c1, "ZONE_EXIT",  zone_id="ZONE_KBEAUTY"),
        ev(sid, c3, "ZONE_EXIT",  zone_id="ZONE_KBEAUTY"),
        # c3 exits then re-enters (REENTRY test)
        ev(sid, c3, "EXIT",       camera_id="CAM3"),
        ev(sid, c3, "REENTRY",    camera_id="CAM3"),
        ev(sid, c3, "ENTRY",      camera_id="CAM3"),
        # c1 exits
        ev(sid, c1, "EXIT",       camera_id="CAM3"),
        # Staff — must NOT appear in customer metrics
        ev(sid, st, "ENTRY",      is_staff=True),
        ev(sid, st, "ZONE_ENTER", zone_id="ZONE_KBEAUTY", is_staff=True),
        ev(sid, st, "EXIT",       is_staff=True),
    ]
    res = ingest(batch)
    print(f"  Seeded {res['accepted']} events for {STORES[sid]} ({sid})")

print()

# ══════════════════════════════════════════════════════════════
# ASSERTION 1: GET /health returns 200 with required fields
# ══════════════════════════════════════════════════════════════
r = requests.get(f"{BASE}/health", timeout=5)
ok = r.status_code == 200
check("1. GET /health returns 200", ok)
if ok:
    h = r.json()
    check("   /health has 'status' field",        "status"    in h)
    check("   /health has 'db_status' field",     "db_status" in h)
    check("   /health has 'stores' array",        isinstance(h.get("stores"), list))
    check("   /health db_status is 'ok'",         h.get("db_status") == "ok")

# ══════════════════════════════════════════════════════════════
# ASSERTION 2: Both stores appear in /health
# ══════════════════════════════════════════════════════════════
store_ids_in_health = {s["store_id"] for s in r.json().get("stores", [])}
check("2. Both stores visible in /health",
      "ST1008" in store_ids_in_health and "ST1076" in store_ids_in_health,
      f"found: {store_ids_in_health}")

# ══════════════════════════════════════════════════════════════
# ASSERTION 3: POST /events/ingest — idempotency (both stores)
# ══════════════════════════════════════════════════════════════
dup = ev("ST1008", f"VIS_DUP_{RUN}", "ENTRY")
ingest([dup])
r2 = ingest([dup])
check("3. POST /events/ingest is idempotent (same event_id → duplicate)",
      r2["duplicates"] == 1, f"duplicates={r2['duplicates']}")

# ══════════════════════════════════════════════════════════════
# ASSERTION 4: GET /stores/{id}/metrics — both stores
# ══════════════════════════════════════════════════════════════
print()
for sid, sname in STORES.items():
    r = requests.get(f"{BASE}/stores/{sid}/metrics", timeout=5)
    ok = r.status_code == 200
    check(f"4. GET /stores/{sid}/metrics returns 200  [{sname}]", ok)
    if ok:
        d = r.json()
        required = ["unique_visitors","conversion_rate","avg_dwell_ms",
                    "zone_dwell","queue_depth","abandonment_rate","data_confidence"]
        missing = [f for f in required if f not in d]
        check(f"   metrics has all required fields  [{sname}]",
              not missing, f"missing: {missing}" if missing else "")
        uv = d.get("unique_visitors", 0)
        check(f"   unique_visitors >= 3 (seeded 3 customers)  [{sname}]",
              uv >= 3, f"got {uv}")
        conv = d.get("conversion_rate", -1)
        check(f"   conversion_rate in [0,1]  [{sname}]",
              0.0 <= conv <= 1.0, f"got {conv}")
        ab = d.get("abandonment_rate", -1)
        check(f"   abandonment_rate in [0,1]  [{sname}]",
              0.0 <= ab <= 1.0, f"got {ab}")

# ══════════════════════════════════════════════════════════════
# ASSERTION 5: Staff excluded from unique_visitors
# ══════════════════════════════════════════════════════════════
print()
staff_store = f"ST_STAFFONLY_{RUN}"
staff_ev = {
    "event_id":  str(uuid.uuid4()),
    "store_id":  staff_store,
    "camera_id": "CAM1",
    "visitor_id": f"STAFF_ONLY_{RUN}",
    "event_type": "ENTRY",
    "timestamp":  datetime.now(timezone.utc).isoformat(),
    "zone_id": None, "dwell_ms": 0,
    "is_staff": True, "confidence": 0.9,
    "metadata": {"queue_depth": None, "sku_zone": None, "session_seq": 1},
}
ingest([staff_ev])
r = requests.get(f"{BASE}/stores/{staff_store}/metrics", timeout=5)
staff_uv = r.json().get("unique_visitors", -1)
check("5. Staff events excluded from unique_visitors (staff-only store = 0)",
      staff_uv == 0, f"got {staff_uv}")

# ══════════════════════════════════════════════════════════════
# ASSERTION 6: GET /stores/{id}/funnel — 4 stages, both stores
# ══════════════════════════════════════════════════════════════
print()
for sid, sname in STORES.items():
    r = requests.get(f"{BASE}/stores/{sid}/funnel", timeout=5)
    ok = r.status_code == 200
    check(f"6. GET /stores/{sid}/funnel returns 200  [{sname}]", ok)
    if ok:
        stages = r.json().get("stages", [])
        check(f"   funnel has exactly 4 stages  [{sname}]",
              len(stages) == 4, f"got {len(stages)}")
        names = [s["stage"] for s in stages]
        check(f"   funnel stage names correct  [{sname}]",
              names == ["Entry","Zone Visit","Billing Queue","Purchase"],
              f"got {names}")
        counts = [s["count"] for s in stages]
        mono = all(counts[i] >= counts[i+1] for i in range(len(counts)-1))
        check(f"   funnel counts decrease monotonically  [{sname}]",
              mono, f"counts={counts}")

# ══════════════════════════════════════════════════════════════
# ASSERTION 7: Re-entry does NOT double-count in funnel
# ══════════════════════════════════════════════════════════════
print()
reentry_store = f"ST_REENTRY_{RUN}"
reentry_vis   = f"VIS_RE_{RUN}"
reentry_batch = [
    ev(reentry_store, reentry_vis, "ENTRY"),
    ev(reentry_store, reentry_vis, "EXIT"),
    ev(reentry_store, reentry_vis, "REENTRY"),
    ev(reentry_store, reentry_vis, "ENTRY"),   # same visitor_id = NOT new visitor
]
ingest(reentry_batch)
r = requests.get(f"{BASE}/stores/{reentry_store}/funnel", timeout=5)
re_count = r.json().get("stages", [{}])[0].get("count", -1)
check("7. Re-entry visitor counted ONCE in funnel (not twice)",
      re_count == 1, f"funnel entry stage count = {re_count}")

# ══════════════════════════════════════════════════════════════
# ASSERTION 8: GET /stores/{id}/heatmap — both stores
# ══════════════════════════════════════════════════════════════
print()
for sid, sname in STORES.items():
    r = requests.get(f"{BASE}/stores/{sid}/heatmap", timeout=5)
    ok = r.status_code == 200
    check(f"8. GET /stores/{sid}/heatmap returns 200  [{sname}]", ok)
    if ok:
        cells = r.json().get("cells", [])
        norm_ok = all(0.0 <= c["normalised"] <= 100.0 for c in cells)
        check(f"   heatmap normalised values 0-100  [{sname}]",
              norm_ok, f"{len(cells)} cells")
        if cells:
            top = cells[0]["normalised"]
            check(f"   most-visited zone normalised to 100  [{sname}]",
                  top == 100.0, f"top={top}")

# ══════════════════════════════════════════════════════════════
# ASSERTION 9: GET /stores/{id}/anomalies — both stores
# ══════════════════════════════════════════════════════════════
print()
for sid, sname in STORES.items():
    r = requests.get(f"{BASE}/stores/{sid}/anomalies", timeout=5)
    ok = r.status_code == 200
    check(f"9. GET /stores/{sid}/anomalies returns 200  [{sname}]", ok)
    if ok:
        anoms = r.json().get("anomalies", [])
        struct_ok = all(
            {"anomaly_id","anomaly_type","severity","description",
             "suggested_action","detected_at"}.issubset(a.keys())
            for a in anoms
        )
        check(f"   anomalies have all required fields  [{sname}]",
              struct_ok, f"{len(anoms)} anomalies")
        sev_ok = all(a["severity"] in ("INFO","WARN","CRITICAL") for a in anoms)
        check(f"   anomaly severity values valid  [{sname}]", sev_ok)

# ══════════════════════════════════════════════════════════════
# ASSERTION 10: Zero-traffic store returns valid JSON (not crash)
# ══════════════════════════════════════════════════════════════
print()
empty_store = f"ST_EMPTY_{RUN}"
for endpoint in ["metrics", "funnel", "heatmap", "anomalies"]:
    r = requests.get(f"{BASE}/stores/{empty_store}/{endpoint}", timeout=5)
    check(f"10. Empty store /{endpoint} → 200 not crash",
          r.status_code == 200,
          f"got {r.status_code}")

# ══════════════════════════════════════════════════════════════
# SUMMARY
# ══════════════════════════════════════════════════════════════
passed = sum(results)
total  = len(results)
print(f"\n{'='*60}")
print(f"  Passed: {passed}/{total}  {'🎉 ALL PASS' if passed==total else '⚠ SOME FAILED'}")
print(f"{'='*60}")
if passed < total:
    sys.exit(1)
