#!/usr/bin/env python3
"""
gps_plot.py - draw the car's path from a GPS log. No internet, no map tiles.

    python3 gps_plot.py logs/20260906-143000/GPS.csv
    python3 gps_plot.py track.csv -o lap.png --title "Enduro run 3"
    python3 gps_plot.py influx_export.csv          # format is auto-detected

This is the offline half of the two ways to look at position. The other is the
Grafana geomap panel, which is live and prettier and needs the viewing device
to reach openstreetmap.org for its tiles. This one needs nothing, which is why
it exists: a Baja track is exactly the kind of place where the map tiles do not
load.

WHAT IT DRAWS, AND WHY IN METRES
--------------------------------
Plotting raw latitude against longitude is wrong at any latitude but the
equator: a degree of longitude in Sao Paulo is 102 km while a degree of
latitude is 111 km, so a lat/lon scatter squashes the track by ~8% along one
axis and every radius you measure off it is wrong. This projects to metres
about the mean latitude of the data first, then plots with an equal aspect
ratio, so the shape on screen is the shape on the ground and you can read
distances straight off the axes.

INPUT
-----
Any CSV with latitude and longitude columns. Both of these work as they come:

  the bench dashboard's session log   dashboard/logs/<stamp>/GPS.csv
      _time,car,lat,lon,alt_m,speed_kmh,course_deg,sats,hdop,fix,seq

  an InfluxDB CSV export (annotated, long format - the # comment lines and the
  _field/_value pair are detected and pivoted automatically)
      influx query --raw '...' > export.csv
"""

from __future__ import annotations

import argparse
import csv
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

# Column names accepted for each quantity, first match wins.
LAT_KEYS = ("lat", "latitude", "gps_lat")
LON_KEYS = ("lon", "long", "longitude", "gps_lon")
SPEED_KEYS = ("speed_kmh", "speed", "gps_speed_kmh")
TIME_KEYS = ("_time", "time", "timestamp")


def die(msg: str, code: int = 1):
    print(f"gps_plot: {msg}", file=sys.stderr)
    sys.exit(code)


# --------------------------------------------------------------------------
# Reading
# --------------------------------------------------------------------------


def read_rows(path: Path) -> list[dict]:
    """Read a CSV, pivoting InfluxDB's long format into wide if needed."""
    with path.open(newline="", encoding="utf-8-sig") as fh:
        # Influx annotated CSV starts every annotation line with '#'. Dropping
        # them leaves a normal header row.
        lines = [ln for ln in fh if not ln.startswith("#")]
    if not lines:
        die(f"{path} is empty")

    rows = list(csv.DictReader(lines))
    if not rows:
        die(f"{path} has a header but no data rows")

    cols = set(rows[0])
    if "_field" in cols and "_value" in cols:
        rows = pivot_long(rows)
    return rows


def pivot_long(rows: list[dict]) -> list[dict]:
    """InfluxDB long format -> one dict per timestamp."""
    wide: dict[str, dict] = {}
    for r in rows:
        t = r.get("_time")
        field, value = r.get("_field"), r.get("_value")
        if not t or not field:
            continue
        wide.setdefault(t, {"_time": t})[field] = value
    return [wide[k] for k in sorted(wide)]


def pick(row: dict, keys) -> str | None:
    for k in keys:
        if k in row and row[k] not in (None, ""):
            return row[k]
    return None


def to_epoch(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        return float(raw)  # the dashboard log writes epoch seconds
    except ValueError:
        pass
    try:  # RFC3339, as Influx exports it
        return datetime.fromisoformat(
            raw.replace("Z", "+00:00")
        ).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


# --------------------------------------------------------------------------
# Projection
# --------------------------------------------------------------------------


def metres_per_degree(lat_deg: float) -> tuple[float, float]:
    """Metres per degree of latitude and of longitude, on WGS84, at `lat_deg`.

    The usual shortcut is a flat 111 320 m for both. That is ~0.5% out for
    latitude and ~9% out for longitude at Sao Paulo, which is a 13 m error
    across a 150 m track -- larger than the thing you are trying to see. These
    are the standard series expansions; they cost two lines and are good to
    well under a metre per degree.
    """
    phi = math.radians(lat_deg)
    m_lat = (111132.92
             - 559.82 * math.cos(2 * phi)
             + 1.175 * math.cos(4 * phi)
             - 0.0023 * math.cos(6 * phi))
    m_lon = (111412.84 * math.cos(phi)
             - 93.5 * math.cos(3 * phi)
             + 0.118 * math.cos(5 * phi))
    return m_lat, m_lon


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Draw a GPS path from a CSV log, in metres, offline.")
    ap.add_argument("csv", type=Path, help="GPS CSV (dashboard session log or Influx export)")
    ap.add_argument("-o", "--out", type=Path, help="output image (default: <input>.png)")
    ap.add_argument("--title", default=None, help="plot title")
    ap.add_argument("--no-speed", action="store_true",
                    help="omit the speed-vs-distance panel")
    ap.add_argument("--dpi", type=int, default=140)
    args = ap.parse_args()

    if not args.csv.is_file():
        die(f"no such file: {args.csv}")

    rows = read_rows(args.csv)

    lat, lon, spd, tim = [], [], [], []
    skipped = 0
    for r in rows:
        la, lo = pick(r, LAT_KEYS), pick(r, LON_KEYS)
        if la is None or lo is None:
            skipped += 1
            continue
        try:
            la, lo = float(la), float(lo)
        except ValueError:
            skipped += 1
            continue
        # The same Null Island guard the agent applies. A single (0, 0) point
        # draws a line from the track to the Gulf of Guinea and destroys the
        # axis limits for the whole plot.
        if abs(la) > 90 or abs(lo) > 180 or (abs(la) < 1e-7 and abs(lo) < 1e-7):
            skipped += 1
            continue
        lat.append(la)
        lon.append(lo)
        s = pick(r, SPEED_KEYS)
        try:
            spd.append(float(s) if s is not None else float("nan"))
        except ValueError:
            spd.append(float("nan"))
        tim.append(to_epoch(pick(r, TIME_KEYS)))

    if len(lat) < 2:
        die(f"found {len(lat)} usable position(s) in {args.csv} "
            f"({skipped} row(s) skipped). Are there lat/lon columns?")

    lat0 = sum(lat) / len(lat)
    lon0 = sum(lon) / len(lon)
    m_lat, m_lon = metres_per_degree(lat0)
    xs = [(lo - lon0) * m_lon for lo in lon]
    ys = [(la - lat0) * m_lat for la in lat]

    # Cumulative distance, and speed derived from position where the log has
    # no speed column of its own.
    dist = [0.0]
    for i in range(1, len(xs)):
        dist.append(dist[-1] + math.hypot(xs[i] - xs[i - 1], ys[i] - ys[i - 1]))

    have_speed = any(not math.isnan(v) for v in spd)
    if not have_speed and all(t is not None for t in tim):
        spd = [float("nan")]
        for i in range(1, len(xs)):
            dt = (tim[i] - tim[i - 1]) or float("nan")
            spd.append(math.hypot(xs[i] - xs[i - 1], ys[i] - ys[i - 1]) / dt * 3.6)
        have_speed = True

    # ---- summary, printed whether or not the plot succeeds ----------------
    duration = None
    if tim[0] is not None and tim[-1] is not None:
        duration = tim[-1] - tim[0]
    finite = [v for v in spd if not math.isnan(v)]
    print(f"points          {len(lat)}" + (f"  ({skipped} skipped)" if skipped else ""))
    print(f"centre          {lat0:.7f}, {lon0:.7f}")
    print(f"extent          {max(xs) - min(xs):.0f} m E-W x {max(ys) - min(ys):.0f} m N-S")
    print(f"path length     {dist[-1]:.0f} m")
    if duration:
        print(f"duration        {duration:.0f} s  "
              f"(mean sample interval {duration / max(len(lat) - 1, 1):.2f} s)")
    if finite:
        print(f"speed           max {max(finite):.1f} km/h, mean {sum(finite) / len(finite):.1f} km/h")

    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.collections import LineCollection
    except ImportError:
        die("matplotlib is not installed.  pip install matplotlib", 3)

    # Size the figure to the SHAPE OF THE TRACK, not to a fixed rectangle.
    # With an equal aspect ratio (which is non-negotiable, see below) a square
    # panel holding a 2:1 track pads the vertical axis until the path occupies
    # 40% of the height and the rest is white. Deriving the panel height from
    # the data instead costs three lines and makes every plot fill its frame.
    # Clamped, because a single straight run would otherwise ask for a figure
    # a hundred times wider than it is tall.
    span_x = max(max(xs) - min(xs), 1.0)
    span_y = max(max(ys) - min(ys), 1.0)
    ratio = min(2.2, max(0.35, span_y / span_x))
    W = 9.0
    track_h = W * ratio + 1.4          # + room for title, labels, colourbar

    if args.no_speed or not have_speed:
        fig, ax = plt.subplots(figsize=(W, track_h))
        ax_s = None
    else:
        speed_h = 2.6
        fig, (ax, ax_s) = plt.subplots(
            2, 1, figsize=(W, track_h + speed_h),
            gridspec_kw={"height_ratios": [track_h, speed_h]})

    if have_speed:
        segs = [[(xs[i], ys[i]), (xs[i + 1], ys[i + 1])] for i in range(len(xs) - 1)]
        cvals = [0.0 if math.isnan(spd[i + 1]) else spd[i + 1] for i in range(len(xs) - 1)]
        lc = LineCollection(segs, cmap="viridis", linewidths=2.4)
        lc.set_array(cvals)
        ax.add_collection(lc)
        cb = fig.colorbar(lc, ax=ax, shrink=0.8, pad=0.02)
        cb.set_label("speed (km/h)")
    else:
        ax.plot(xs, ys, "-", lw=1.8, color="#1f77b4")

    ax.plot(xs[0], ys[0], "o", ms=9, color="#2ca02c", zorder=5, label="start")
    ax.plot(xs[-1], ys[-1], "s", ms=9, color="#d62728", zorder=5, label="end")
    # Equal aspect is the whole point of projecting to metres: without it
    # matplotlib stretches one axis to fill the figure and the track shape
    # silently lies.
    #
    # adjustable="box", not "datalim". Both keep the scale honest, but datalim
    # honours it by INFLATING the axis limits -- a 2:1 track in a square panel
    # ends up drawn across 40% of the height with white above and below, and
    # the axis then claims a range twice the size of the data. "box" shrinks
    # the axes rectangle instead, so the limits stay the data's own and the
    # path fills its frame.
    ax.set_aspect("equal", adjustable="box")
    ax.set_xlabel("east (m)")
    ax.set_ylabel("north (m)")
    ax.grid(alpha=0.3, linestyle=":")
    ax.legend(loc="best", framealpha=0.9)
    ax.autoscale_view()
    ax.set_title(args.title or f"{args.csv.name}  -  {dist[-1]:.0f} m, {len(lat)} points")

    if ax_s is not None:
        ax_s.plot(dist, spd, lw=1.4, color="#1f77b4")
        ax_s.set_xlabel("distance along path (m)")
        ax_s.set_ylabel("speed (km/h)")
        ax_s.grid(alpha=0.3, linestyle=":")
        ax_s.margins(x=0)

    out = args.out or args.csv.with_suffix(".png")
    fig.tight_layout()
    fig.savefig(out, dpi=args.dpi)
    print(f"\nwrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
