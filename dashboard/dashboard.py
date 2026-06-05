"""
dashboard/dashboard.py — Live Store Intelligence Dashboard
============================================================
Polls the API every 5 seconds and re-renders the ENTIRE screen live.

Panels (all live-updating):
  ┌─────────────────────────────────────────────────────────┐
  │  HEADER  — store name, clock, live tick, refresh count  │
  ├────────────────────┬────────────────────────────────────┤
  │  STORE COMPARISON  │  CAMERA & FEED STATUS              │
  ├────────────────────┴────────────────────────────────────┤
  │  STORE 1 METRICS  │  STORE 2 METRICS                    │
  ├───────────────────┴─────────────────────────────────────┤
  │  STORE 1 FUNNEL   │  STORE 2 FUNNEL                     │
  ├───────────────────┴─────────────────────────────────────┤
  │  STORE 1 HEATMAP  │  STORE 2 HEATMAP                    │
  ├──────────────────────────┬──────────────────────────────┤
  │  DEEP ANALYTICS          │  ALL ANOMALIES  │  EVENT FEED│
  └──────────────────────────┴─────────────────┴────────────┘

Usage:
    python dashboard/dashboard.py --api http://localhost:8000
"""

import argparse
import time
import threading
from datetime import datetime, timezone
from collections import deque

import requests
from rich.console import Console
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich.align import Align
from rich.padding import Padding
from rich import box

# ── Config ────────────────────────────────────────────────────────────────────
API_URL    = "http://localhost:8000"
POLL_S     = 5
STORES     = ["ST1008", "ST1076"]
STORE_NAMES = {"ST1008": "Store 1 — Mall", "ST1076": "Store 2 — Mall"}

# ── Live data cache (updated by background thread) ────────────────────────────
_cache: dict = {}
_feed_buffer: deque = deque(maxlen=30)
_refresh_count = 0
_last_refresh   = "Never"
_fetch_errors   = 0

console = Console()

SEV_STYLE = {"CRITICAL": "bold red", "WARN": "yellow", "INFO": "cyan"}
ETYPE_STYLE = {
    "ENTRY":               "bold green",
    "EXIT":                "red",
    "ZONE_ENTER":          "cyan",
    "ZONE_EXIT":           "dim cyan",
    "ZONE_DWELL":          "yellow",
    "BILLING_QUEUE_JOIN":  "bold magenta",
    "BILLING_QUEUE_ABANDON":"bold red",
    "REENTRY":             "bold blue",
}


# ── Fetch helpers ─────────────────────────────────────────────────────────────

def _get(path: str):
    try:
        r = requests.get(f"{API_URL}{path}", timeout=4)
        return r.json() if r.status_code == 200 else None
    except Exception:
        return None


def _fmt_ms(ms) -> str:
    try:
        ms = float(ms)
    except Exception:
        return "—"
    if ms <= 0:
        return "—"
    s = ms / 1000
    return f"{s:.0f}s" if s < 60 else f"{s/60:.1f}m"


def _fmt_pct(v) -> str:
    try:
        return f"{float(v)*100:.1f}%"
    except Exception:
        return "—"


def _fmt_ts(ts: str) -> str:
    if not ts:
        return "—"
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.strftime("%H:%M:%S")
    except Exception:
        return ts[:8]


# ── Background polling thread ─────────────────────────────────────────────────

def _poll_loop():
    global _refresh_count, _last_refresh, _fetch_errors
    while True:
        try:
            new = {}
            for sid in STORES:
                new[f"metrics_{sid}"]   = _get(f"/stores/{sid}/metrics")
                new[f"funnel_{sid}"]    = _get(f"/stores/{sid}/funnel")
                new[f"heatmap_{sid}"]   = _get(f"/stores/{sid}/heatmap")
                new[f"anomalies_{sid}"] = _get(f"/stores/{sid}/anomalies")
            new["health"] = _get("/health")

            # Live event feed — real events from API
            for sid in STORES:
                feed = _get(f"/events/recent?store_id={sid}&limit=15")
                if feed and feed.get("events"):
                    for ev in feed["events"]:
                        # avoid duplicates by event_id
                        existing_ids = {e.get("event_id") for e in _event_feed}
                        if ev.get("event_id") not in existing_ids:
                            _feed_buffer.append(ev)

            _cache.update(new)
            _refresh_count += 1
            _last_refresh = datetime.now().strftime("%H:%M:%S")
            _fetch_errors = 0
        except Exception as e:
            _fetch_errors += 1
        time.sleep(POLL_S)


# ── Panel builders ────────────────────────────────────────────────────────────

def _header(tick: int) -> Panel:
    now    = datetime.now().strftime("%Y-%m-%d  %H:%M:%S")
    spin   = ["⠋","⠙","⠹","⠸","⠼","⠴","⠦","⠧","⠇","⠏"][tick % 10]
    status = f"[green]{spin} LIVE[/green]" if _fetch_errors == 0 else \
             f"[red]✗ API ERROR ({_fetch_errors}x)[/red]"
    t = Text(justify="center")
    t.append("  🏪  PURPLLE STORE INTELLIGENCE  ", style="bold white on dark_blue")
    t.append(f" {now} ", style="white on dark_blue")
    t.append(f"  {status}  ", style="on dark_blue")
    t.append(f" ↻ #{_refresh_count}  last: {_last_refresh} ", style="dim on dark_blue")
    return Panel(Align(t, align="center"), style="dark_blue", height=3)


def _comparison() -> Panel:
    m1 = _cache.get("metrics_ST1008")
    m2 = _cache.get("metrics_ST1076")

    t = Table(box=box.SIMPLE_HEAD, expand=True)
    t.add_column("Metric",           style="cyan",    width=22)
    t.add_column("Store 1",          style="yellow",  justify="center")
    t.add_column("Store 2",          style="magenta", justify="center")
    t.add_column("🏆 Leader",        style="green",   justify="center", width=14)

    def row(label, key, fmt, higher_better=True):
        v1 = m1.get(key, 0) if m1 else None
        v2 = m2.get(key, 0) if m2 else None
        s1 = fmt(v1) if v1 is not None else "[dim]—[/dim]"
        s2 = fmt(v2) if v2 is not None else "[dim]—[/dim]"
        try:
            f1, f2 = float(v1 or 0), float(v2 or 0)
            if f1 == f2:      w = "TIE"
            elif (f1 > f2) == higher_better: w = "◀ Store 1"
            else:             w = "Store 2 ▶"
        except Exception:
            w = "—"
        t.add_row(label, s1, s2, w)

    row("👥 Unique Visitors",   "unique_visitors",  str)
    row("💰 Conversion Rate",   "conversion_rate",  _fmt_pct)
    row("⏱  Avg Dwell",        "avg_dwell_ms",     _fmt_ms)
    row("🔢 Queue Depth",      "queue_depth",      str,       higher_better=False)
    row("🚪 Abandon Rate",     "abandonment_rate", _fmt_pct,  higher_better=False)

    total_vis = (m1 or {}).get("unique_visitors", 0) + (m2 or {}).get("unique_visitors", 0)
    return Panel(t, title=f"[bold white]📈 Store Comparison  (total visitors: {total_vis})[/bold white]",
                 border_style="bright_blue")


def _metric_table(sid: str) -> Panel:
    m    = _cache.get(f"metrics_{sid}")
    name = STORE_NAMES.get(sid, sid)
    col  = "yellow" if sid == "ST1008" else "magenta"

    t = Table(box=box.SIMPLE, show_header=False, expand=True)
    t.add_column("", style="dim cyan", width=22)
    t.add_column("", style="bold", justify="right")

    if not m:
        t.add_row("[dim]Waiting for data…[/dim]", "")
    else:
        uv   = m.get("unique_visitors", 0)
        conv = m.get("conversion_rate", 0)
        dw   = m.get("avg_dwell_ms", 0)
        q    = m.get("queue_depth", 0)
        ab   = m.get("abandonment_rate", 0)
        conf = m.get("data_confidence", "?")

        t.add_row("👥 Unique Visitors",  f"[bold white]{uv}[/bold white]")
        t.add_row("💰 Conversion",
                  f"[{'green' if conv>=0.3 else 'yellow' if conv>=0.1 else 'red'}]"
                  f"{_fmt_pct(conv)}[/]")
        t.add_row("⏱  Avg Dwell",       _fmt_ms(dw))
        t.add_row("🔢 Queue Depth",
                  f"[{'red bold' if q>=5 else 'yellow' if q>=3 else 'green'}]{q}[/]")
        t.add_row("🚪 Abandon Rate",
                  f"[{'red' if ab>=0.4 else 'yellow' if ab>=0.2 else 'green'}]"
                  f"{_fmt_pct(ab)}[/]")
        t.add_row("📊 Confidence",
                  f"[{'green' if conf=='high' else 'yellow'}]{conf}[/]")

    return Panel(t, title=f"[bold {col}]🏪 {name}[/bold {col}]",
                 border_style=col)


def _funnel(sid: str) -> Panel:
    f    = _cache.get(f"funnel_{sid}")
    name = STORE_NAMES.get(sid, sid)
    col  = "blue" if sid == "ST1008" else "cyan"

    if not f or not f.get("stages"):
        return Panel("[dim]No funnel data[/dim]",
                     title=f"[bold]🔽 Funnel — {name}[/bold]",
                     border_style=col)

    stages = f["stages"]
    maxc   = max((s["count"] for s in stages), default=1) or 1

    t = Table(box=box.SIMPLE, show_header=False, expand=True)
    t.add_column("", width=14)
    t.add_column("", justify="right", width=5)
    t.add_column("", width=20)
    t.add_column("", justify="right", style="dim red", width=7)

    colours = ["white", "green", "yellow", "cyan"]
    for i, s in enumerate(stages):
        bw  = int(s["count"] / maxc * 16)
        bar = "█" * bw + "░" * (16 - bw)
        c   = colours[i % len(colours)]
        t.add_row(
            f"[{c}]{s['stage']}[/{c}]",
            f"[bold]{s['count']}[/bold]",
            f"[{c}]{bar}[/{c}]",
            f"-{s['dropoff_pct']:.0f}%" if s["dropoff_pct"] > 0 else "",
        )
    return Panel(t, title=f"[bold]🔽 Funnel — {name}[/bold]",
                 border_style=col)


def _heatmap(sid: str) -> Panel:
    h    = _cache.get(f"heatmap_{sid}")
    name = STORE_NAMES.get(sid, sid)
    col  = "magenta" if sid == "ST1008" else "bright_magenta"

    if not h or not h.get("cells"):
        return Panel("[dim]No heatmap data[/dim]",
                     title=f"[bold]🔥 Heatmap — {name}[/bold]",
                     border_style=col)

    t = Table(box=box.SIMPLE, show_header=True, expand=True)
    t.add_column("Zone",      width=20)
    t.add_column("Visits",    justify="right", width=7)
    t.add_column("Dwell",     justify="right", width=8)
    t.add_column("Heat 0▶100",width=18)

    heat_col = lambda n: "red" if n>=80 else "yellow" if n>=50 else "green" if n>=20 else "dim"
    for cell in h["cells"][:6]:
        n   = cell["normalised"]
        c   = heat_col(n)
        bar = "█" * int(n/10) + "░" * (10-int(n/10))
        t.add_row(
            cell["zone_name"][:19],
            str(cell["visit_count"]),
            _fmt_ms(cell["avg_dwell_ms"]),
            f"[{c}]{bar}[/{c}] {n:.0f}",
        )
    return Panel(t, title=f"[bold]🔥 Heatmap — {name}[/bold]",
                 border_style=col)


def _deep_analytics() -> Panel:
    m1 = _cache.get("metrics_ST1008") or {}
    m2 = _cache.get("metrics_ST1076") or {}
    h1 = _cache.get("heatmap_ST1008") or {}
    h2 = _cache.get("heatmap_ST1076") or {}

    t = Table(box=box.SIMPLE_HEAD, expand=True)
    t.add_column("Insight",    style="cyan",    width=28)
    t.add_column("Store 1",    style="yellow",  justify="right")
    t.add_column("Store 2",    style="magenta", justify="right")

    def r(label, v1, v2):
        t.add_row(label, str(v1) if v1 else "—", str(v2) if v2 else "—")

    # Active zones
    r("📍 Active zones tracked",
      len(h1.get("cells",[])), len(h2.get("cells",[])))

    # Hottest zone
    top1 = h1["cells"][0]["zone_name"][:18] if h1.get("cells") else "—"
    top2 = h2["cells"][0]["zone_name"][:18] if h2.get("cells") else "—"
    r("🔥 Hottest zone", top1, top2)

    # Highest dwell zone
    def best_dwell(hmap):
        cells = hmap.get("cells", [])
        if not cells:
            return "—"
        b = max(cells, key=lambda c: c["avg_dwell_ms"])
        return f"{b['zone_name'][:12]} ({_fmt_ms(b['avg_dwell_ms'])})"
    r("⏱  Longest dwell zone", best_dwell(h1), best_dwell(h2))

    # Estimated purchases
    def est_purch(m):
        uv = m.get("unique_visitors", 0)
        cv = m.get("conversion_rate", 0)
        return f"~{int(uv*cv)}" if uv else "—"
    r("🛒 Est. purchases today", est_purch(m1), est_purch(m2))

    # Queue status
    def q_status(m):
        q = m.get("queue_depth", 0)
        return f"[red]HIGH ⚠ ({q})[/red]" if q>=4 else f"[green]Normal ({q})[/green]"
    t.add_row("🔢 Queue pressure",
              q_status(m1) if m1 else "—",
              q_status(m2) if m2 else "—")

    # Abandon risk
    def ab_risk(m):
        ab = m.get("abandonment_rate", 0)
        return f"[red]HIGH {_fmt_pct(ab)}[/red]" if ab>=0.4 else \
               f"[yellow]{_fmt_pct(ab)}[/yellow]" if ab>=0.2 else \
               f"[green]OK {_fmt_pct(ab)}[/green]"
    t.add_row("🚪 Abandon risk",
              ab_risk(m1) if m1 else "—",
              ab_risk(m2) if m2 else "—")

    return Panel(t, title="[bold]🧠 Deep Analytics[/bold]",
                 border_style="bright_magenta")


def _camera_status() -> Panel:
    h = _cache.get("health") or {}
    t = Table(box=box.SIMPLE, show_header=True, expand=True)
    t.add_column("Store",      style="cyan",  width=18)
    t.add_column("Status",     width=16)
    t.add_column("Last Event", justify="right", width=10)
    t.add_column("Lag",        justify="right", width=8)

    for s in h.get("stores", []):
        status = s.get("status","?")
        lag    = s.get("lag_seconds")
        icon   = {"OK":"🟢","STALE_FEED":"🔴","NO_DATA":"🟡"}.get(status,"🟡")
        scol   = {"OK":"green","STALE_FEED":"red","NO_DATA":"yellow"}.get(status,"white")
        t.add_row(
            STORE_NAMES.get(s["store_id"], s["store_id"]),
            f"[{scol}]{icon} {status}[/{scol}]",
            _fmt_ts(s.get("last_event_ts","")),
            f"{lag:.0f}s" if lag is not None else "—",
        )

    db  = h.get("db_status","?")
    api = h.get("status","?")
    up  = h.get("uptime_s",0)
    footer = (f"API:[{'green' if api=='ok' else 'red'}]{api}[/]  "
              f"DB:[{'green' if db=='ok' else 'red'}]{db}[/]  "
              f"Up:{up:.0f}s")
    return Panel(t, title="[bold]📷 Camera & Feed Status[/bold]",
                 subtitle=footer, border_style="cyan")


def _anomalies_combined() -> Panel:
    all_a = []
    for sid in STORES:
        for a in (_cache.get(f"anomalies_{sid}") or {}).get("anomalies", []):
            all_a.append((sid, a))

    if not all_a:
        return Panel(Align(Text("✓  No active anomalies", style="bold green"),
                           align="center"),
                     title="[bold]⚠️  All Anomalies[/bold]",
                     border_style="green")

    priority = {"CRITICAL":0,"WARN":1,"INFO":2}
    all_a.sort(key=lambda x: priority.get(x[1]["severity"], 3))

    t = Table(box=box.SIMPLE, show_header=False, expand=True)
    t.add_column("",  width=9)
    t.add_column("",  width=5, style="dim")
    t.add_column("",  width=26)
    t.add_column("",  style="italic dim")

    for sid, a in all_a[:8]:
        sev  = a["severity"]
        col  = SEV_STYLE.get(sev,"white")
        snum = "S1" if sid=="ST1008" else "S2"
        t.add_row(f"[{col}]{sev}[/{col}]", snum,
                  a["anomaly_type"], a["suggested_action"][:28])

    has_crit = any(a["severity"]=="CRITICAL" for _,a in all_a)
    return Panel(t,
                 title=f"[bold]⚠️  Anomalies ({len(all_a)} active)[/bold]",
                 border_style="red" if has_crit else "yellow")


def _event_feed() -> Panel:
    items = list(_feed_buffer)[-15:]

    t = Table(box=box.SIMPLE, show_header=True, expand=True)
    t.add_column("Time",    width=9,  style="dim")
    t.add_column("Store",   width=5,  style="cyan")
    t.add_column("Event",   width=24)
    t.add_column("Visitor", width=12, style="dim yellow")
    t.add_column("Zone",    style="dim magenta")

    if not items:
        t.add_row("—","—",
                  "[dim]No events yet. Run the pipeline:[/dim]","","")
        t.add_row("","",
                  "[dim]bash pipeline/run.sh[/dim]","","")
    else:
        for ev in reversed(items):
            etype = ev.get("event_type","?")
            ecol  = ETYPE_STYLE.get(etype,"white")
            snum  = "S1" if ev.get("store_id")=="ST1008" else "S2"
            t.add_row(
                _fmt_ts(ev.get("timestamp","")),
                snum,
                f"[{ecol}]{etype}[/{ecol}]",
                (ev.get("visitor_id") or "")[:11],
                (ev.get("zone_id") or "")[:16],
            )

    return Panel(t, title="[bold]📡 Live Event Feed[/bold]",
                 border_style="green")


# ── Main layout builder ───────────────────────────────────────────────────────

def build(tick: int) -> Layout:
    L = Layout()
    L.split_column(
        Layout(name="hdr",  size=3),
        Layout(name="r1",   size=9),
        Layout(name="r2",   size=11),
        Layout(name="r3",   size=12),
        Layout(name="r4",   size=12),
        Layout(name="r5",   size=14),
    )

    L["hdr"].update(_header(tick))

    L["r1"].split_row(Layout(name="comp", ratio=3),
                      Layout(name="cam",  ratio=2))
    L["r1"]["comp"].update(_comparison())
    L["r1"]["cam"].update(_camera_status())

    L["r2"].split_row(Layout(_metric_table("ST1008")),
                      Layout(_metric_table("ST1076")))

    L["r3"].split_row(Layout(_funnel("ST1008")),
                      Layout(_funnel("ST1076")))

    L["r4"].split_row(Layout(_heatmap("ST1008")),
                      Layout(_heatmap("ST1076")))

    L["r5"].split_row(Layout(name="deep",  ratio=2),
                      Layout(name="anom",  ratio=2),
                      Layout(name="feed",  ratio=3))
    L["r5"]["deep"].update(_deep_analytics())
    L["r5"]["anom"].update(_anomalies_combined())
    L["r5"]["feed"].update(_event_feed())

    return L


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    global API_URL
    parser = argparse.ArgumentParser(
        description="Purplle Store Intelligence — Live Dashboard"
    )
    parser.add_argument("--api", default="http://localhost:8000")
    args = parser.parse_args()
    API_URL = args.api.rstrip("/")

    # Initial fetch before launching dashboard so it's not blank
    console.print(f"\n[bold cyan]Purplle Store Intelligence Dashboard[/bold cyan]")
    console.print(f"  API:     [yellow]{API_URL}[/yellow]")
    console.print(f"  Stores:  [yellow]{', '.join(STORES)}[/yellow]")
    console.print(f"  Refresh: every [yellow]{POLL_S}s[/yellow]  (all panels live-update)")
    console.print("  Press [bold red]Ctrl+C[/bold red] to exit\n")

    # Start background poll thread
    t = threading.Thread(target=_poll_loop, daemon=True)
    t.start()

    # Wait for first poll
    time.sleep(1)

    tick = 0
    try:
        with Live(console=console, refresh_per_second=2, screen=True) as live:
            while True:
                live.update(build(tick))
                tick += 1
                time.sleep(0.5)   # render every 0.5s; data refreshes every 5s
    except KeyboardInterrupt:
        console.print("\n[yellow]Dashboard closed.[/yellow]")


if __name__ == "__main__":
    main()
