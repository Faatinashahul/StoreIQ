"""
events_feed.py — In-memory rolling event buffer for live dashboard feed.
Stores the last 200 events ingested, queryable via GET /events/recent.
This is separate from the DB so the dashboard can poll without heavy SQL.
"""
from collections import deque
from datetime import datetime, timezone
from typing import List

_FEED: deque = deque(maxlen=200)


def push_events(events: List[dict]):
    """Called by ingestion layer after each successful batch."""
    for ev in events:
        _FEED.append(ev)


def get_recent(store_id: str = None, limit: int = 25) -> List[dict]:
    """Return most recent events, optionally filtered by store."""
    items = list(_FEED)
    if store_id:
        items = [e for e in items if e.get("store_id") == store_id]
    return list(reversed(items))[:limit]
