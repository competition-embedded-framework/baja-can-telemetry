#!/usr/bin/env python3
"""
app.py - Poli Baja live bench dashboard, straight off MQTT.

    streamlit run app.py

Replaces Telegraf + InfluxDB + Grafana for the forging bench. The agent
publishes InfluxDB line protocol to Mosquitto; this subscribes to the same
topic, parses it, keeps a rolling window in RAM and plots it. Four containers
become one broker and one Python process.

What that costs, stated plainly so nobody is surprised later:

  - No query engine and no history. You see the rolling window and whatever
    CSVs the session wrote; you cannot ask "show me lap 4 of last Tuesday".
  - The window lives in this process. Restart the app and it starts empty.
  - One viewer at a time, effectively. Every browser tab that opens this app
    gets its own subscription and its own buffer.

For a bench that is the right trade. For race weekend with sponsors watching,
it is not - that is what the full stack in `server/pc/` is
for, and the agent publishes the identical bytes to both, so nothing on the
car changes when you switch.

Broker settings come from the sidebar, seeded by environment variables:
BAJA_MQTT_HOST, BAJA_MQTT_PORT, BAJA_MQTT_TOPIC, BAJA_MQTT_USER,
BAJA_MQTT_PASS, BAJA_MQTT_CA.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd  # noqa: E402

from collector import Collector  # noqa: E402
from gps_plot import metres_per_degree  # noqa: E402

st.set_page_config(page_title="Baja - Live", layout="wide")

_fragment = getattr(st, "fragment", None) or getattr(st, "experimental_fragment", None)
if _fragment is None:
    st.error(
        "This app needs Streamlit >= 1.37 for auto-refreshing fragments.\n"
        "Upgrade with:  pip install -U streamlit"
    )
    st.stop()

# Panels for baja.dbc v0.2 - the sensors the car actually carries. This table
# is the only thing that needs editing when the DBC changes: the collector and
# parser are signal-agnostic, and the Explore tab plots whatever actually
# arrives regardless of what is listed here. A measurement listed here that
# never arrives shows as an empty panel, which is the useful failure - it says
# "this channel is missing" rather than hiding it.
PANELS = [
    ("Engine RPM", "ENGINE_STATUS", ["rpm"], "rpm"),
    ("Wheel speed", "WHEEL_SPEED", ["speed_kmh"], "km/h"),
    ("Brake pressure", "BRAKE_PRESSURE", ["front_bar", "rear_bar"], "bar"),
    ("IMU - acceleration", "IMU_ACCEL", ["accel_x", "accel_y", "accel_z"], "g"),
    ("IMU - angular rate", "IMU_GYRO", ["gyro_x", "gyro_y", "gyro_z"], "deg/s"),
    ("Fuel level", "ENGINE_STATUS", ["fuel_pct"], "%"),
    ("Battery", "BATTERY", ["voltage_v"], "V"),
]

HIDE_COLS = {"car", "session", "seq", "host", "topic"}


# ---------------------------------------------------------------------------
# Connection
# ---------------------------------------------------------------------------


@st.cache_resource(show_spinner=False)
def get_collector(host, port, topic, user, password, ca, window_s, log_dir, _gen):
    """One Collector per (settings, generation). `_gen` bumps on Reconnect."""
    c = Collector(
        host=host,
        port=port,
        topic=topic,
        username=user or None,
        password=password or None,
        ca_cert=ca or None,
        window_s=window_s,
        log_dir=log_dir,
    )
    c.start()
    return c


with st.sidebar:
    st.header("Broker")
    host = st.text_input("Host", os.environ.get("BAJA_MQTT_HOST", "localhost"))
    port = st.number_input(
        "Port", value=int(os.environ.get("BAJA_MQTT_PORT", "1883")), step=1
    )
    topic = st.text_input("Topic", os.environ.get("BAJA_MQTT_TOPIC", "baja/+/#"))
    with st.expander("Auth / TLS (production broker)"):
        user = st.text_input("Username", os.environ.get("BAJA_MQTT_USER", ""))
        password = st.text_input(
            "Password", os.environ.get("BAJA_MQTT_PASS", ""), type="password"
        )
        ca = st.text_input("CA certificate path", os.environ.get("BAJA_MQTT_CA", ""))

    st.header("View")
    window_s = st.slider("Window (s)", 10, 600, 120, step=10)
    refresh_s = st.select_slider("Refresh", [0.5, 1.0, 2.0, 5.0], value=1.0)

    st.header("Recording")
    record = st.checkbox("Log to disk (CSV)", value=True)
    log_root = st.text_input(
        "Log folder", str(Path(__file__).resolve().parent / "logs")
    )

    st.session_state.setdefault("gen", 0)

col = get_collector(
    host,
    int(port),
    topic,
    user,
    password,
    ca,
    float(window_s),
    log_root if record else None,
    st.session_state["gen"],
)
col.window_s = float(window_s)


# ---------------------------------------------------------------------------
# Header strip
# ---------------------------------------------------------------------------


@_fragment(run_every=f"{refresh_s}s")
def header_strip():
    s = col.stats
    a, b, c, d, e = st.columns(5)
    if s.connected and s.age_s < 5:
        a.success(f"live  {host}:{int(port)}")
    elif s.connected:
        a.warning(f"connected, no data for {s.age_s:.0f}s")
    else:
        a.error(s.connect_error or f"not connected to {host}:{int(port)}")
    b.metric("Points", f"{s.points:,}")
    c.metric("Batches", f"{s.messages:,}")
    d.metric("Bad lines", f"{s.bad_lines:,}")
    e.metric("Rows logged", f"{s.rows_logged:,}")


@_fragment(run_every=f"{refresh_s}s")
def kpi_strip():
    eng = col.latest("ENGINE_STATUS") or {}
    whl = col.latest("WHEEL_SPEED") or {}
    bat = col.latest("BATTERY") or {}
    hlt = col.latest("health") or {}
    speed = whl.get("speed_kmh")
    fuel = eng.get("fuel_pct")
    a, b, c, d = st.columns(4)
    a.metric("RPM", f"{eng.get('rpm', float('nan')):,.0f}" if eng else "-")
    a.caption(f"fuel {fuel:.0f}%" if fuel is not None else " ")
    b.metric("Speed", f"{speed:.1f} km/h" if speed is not None else "-")
    c.metric("Battery", f"{bat.get('voltage_v', 0):.2f} V" if bat else "-")
    spool = hlt.get("spool_files")
    d.metric("Agent spool", f"{spool:.0f} files" if spool is not None else "-")
    d.caption("0 = link healthy" if spool is not None else " ")


st.title("Poli Baja - live telemetry")
header_strip()
kpi_strip()
st.divider()

tab_live, tab_track, tab_explore, tab_health, tab_raw = st.tabs(
    ["Live", "Track", "Explore", "Agent health", "Raw"]
)


# ---------------------------------------------------------------------------
# Live
# ---------------------------------------------------------------------------


def plot(meas: str, cols: list[str], unit: str) -> None:
    df = col.frame(meas)
    if df.empty:
        st.caption(f"no {meas} yet")
        return
    present = [c for c in cols if c in df.columns]
    if not present:
        present = [
            c
            for c in df.columns
            if c not in HIDE_COLS and df[c].dtype.kind in "if"
        ]
    if not present:
        st.caption(f"{meas}: no numeric signals")
        return
    st.line_chart(df[present], height=200)
    st.caption(f"{meas} · {unit} · {len(df)} pts in window")


with tab_live:

    @_fragment(run_every=f"{refresh_s}s")
    def live_panels():
        known = {p[1] for p in PANELS}
        seen = set(col.measurements())
        rows = [PANELS[i : i + 2] for i in range(0, len(PANELS), 2)]
        for row in rows:
            cols_ui = st.columns(len(row))
            for ui, (title, meas, sigs, unit) in zip(cols_ui, row):
                with ui:
                    st.subheader(title)
                    plot(meas, sigs, unit)
        extra = sorted(seen - known - {"health"})
        if extra:
            st.info(
                "Also arriving, not in the panel table: "
                + ", ".join(extra)
                + " — see the Explore tab, or add them to PANELS in app.py."
            )

    live_panels()


# ---------------------------------------------------------------------------
# Track - where the car actually went
#
# Two ways to draw it, because the two places you look at this have opposite
# constraints. In the pit with a phone hotspot, a real map with the track on
# top is what you want. At a rural track with no signal, map tiles never load
# and a tile-based view is a blank rectangle -- so the default here is the
# offline projected plot, which needs nothing but the data.
# ---------------------------------------------------------------------------

with tab_track:
    gps_meas = "GPS"

    c1, c2 = st.columns([1, 2])
    with c1:
        use_tiles = st.checkbox(
            "Map tiles (needs internet)", value=False,
            help="Draws on a real basemap. The tiles are fetched by this "
                 "browser, so with no internet you get an empty rectangle -- "
                 "leave this off at the track.")
    with c2:
        trail_s = st.slider(
            "Trail (s)", 10, 600, min(300, int(window_s)), step=10,
            help="How much of the recent path to draw. The collector only "
                 "retains the sidebar Window, so anything longer than that is "
                 "clamped -- raise Window to keep more.")

    @_fragment(run_every=f"{refresh_s}s")
    def track_view():
        # The collector already windows by time, so ask it for exactly the
        # trail we want rather than guessing a row count from the refresh rate.
        trail = min(float(trail_s), float(window_s))
        df = col.frame(gps_meas, window_s=trail)
        if df.empty or "lat" not in df.columns or "lon" not in df.columns:
            st.caption(
                "no GPS yet. On the bench, set `gps.source: fake` in "
                "car/config/agent.local.yaml to prove this view without a fix; "
                "on the car, check `sudo python3 tools/gps_check.py` first."
            )
            return

        # Same Null Island guard the agent and gps_plot.py apply: one (0, 0)
        # point stretches the axes across the Atlantic.
        df = df[(df["lat"].abs() > 1e-7) | (df["lon"].abs() > 1e-7)]
        if df.empty:
            st.caption("GPS is publishing, but every point so far is (0, 0) - no fix.")
            return

        hlt = col.latest("health") or {}
        last = df.iloc[-1]
        a, b, c, d = st.columns(4)
        fix = hlt.get("gps_fix")
        a.metric("Fix", {0: "searching", 1: "GPS", 2: "DGPS"}.get(fix, "-")
                 if fix is not None else "-")
        b.metric("Satellites", f"{hlt.get('gps_sats', 0):.0f}"
                 if hlt.get("gps_sats") is not None else "-")
        c.metric("HDOP", f"{hlt.get('gps_hdop', 0):.1f}"
                 if hlt.get("gps_hdop") is not None else "-")
        d.metric("Speed", f"{last.get('speed_kmh', float('nan')):.1f} km/h"
                 if "speed_kmh" in df.columns else "-")

        if use_tiles:
            st.map(df.rename(columns={"lat": "latitude", "lon": "longitude"})
                     [["latitude", "longitude"]], size=2)
            return

        # Offline: project to metres about the mean latitude, then draw with a
        # true 1:1 aspect. Plotting lat against lon directly would squash the
        # track by ~8% at this latitude - see gps_plot.py for the reasoning.
        lat0 = float(df["lat"].mean())
        lon0 = float(df["lon"].mean())
        m_lat, m_lon = metres_per_degree(lat0)
        east = (df["lon"] - lon0) * m_lon
        north = (df["lat"] - lat0) * m_lat

        try:
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
        except ImportError:
            st.warning("matplotlib is not installed - falling back to a "
                       "scatter with no fixed aspect ratio "
                       "(`pip install matplotlib` fixes this).")
            st.scatter_chart(
                pd.DataFrame({"east (m)": east, "north (m)": north}),
                x="east (m)", y="north (m)", size=8, height=420)
            return

        fig, ax = plt.subplots(figsize=(7, 5))
        if "speed_kmh" in df.columns:
            sc = ax.scatter(east, north, c=df["speed_kmh"], s=7, cmap="viridis")
            fig.colorbar(sc, ax=ax, label="speed (km/h)", shrink=0.85)
        else:
            ax.plot(east, north, "-", lw=1.5)
        ax.plot(east.iloc[-1], north.iloc[-1], "o", ms=10,
                color="#d62728", zorder=5, label="now")
        ax.set_aspect("equal", adjustable="box")
        ax.set_xlabel("east (m)")
        ax.set_ylabel("north (m)")
        ax.grid(alpha=0.3, linestyle=":")
        ax.legend(loc="best")
        fig.tight_layout()
        st.pyplot(fig, clear_figure=True)
        plt.close(fig)

        st.caption(
            f"{len(df)} points · centre {lat0:.6f}, {lon0:.6f} · "
            f"{east.max() - east.min():.0f} m x {north.max() - north.min():.0f} m"
            + (f" · trail clamped to the {window_s:.0f}s Window"
               if trail_s > window_s else "")
            + ". For a full session use  python3 gps_plot.py logs/<session>/GPS.csv"
        )

    track_view()

# ---------------------------------------------------------------------------
# Explore - plot anything that shows up, whatever the DBC says
# ---------------------------------------------------------------------------

with tab_explore:
    meas_list = col.measurements()
    if not meas_list:
        st.caption("nothing received yet")
    else:
        pick = st.selectbox("Measurement", meas_list)
        df0 = col.frame(pick)
        numeric = [
            c for c in df0.columns if c not in HIDE_COLS and df0[c].dtype.kind in "if"
        ]
        chosen = st.multiselect("Signals", numeric, default=numeric[:4])

        @_fragment(run_every=f"{refresh_s}s")
        def explore_chart():
            df = col.frame(pick)
            if df.empty or not chosen:
                st.caption("no data in window")
                return
            have = [c for c in chosen if c in df.columns]
            st.line_chart(df[have], height=380)
            st.dataframe(df[have].tail(8))

        explore_chart()


# ---------------------------------------------------------------------------
# Agent health - this is how you watch store-and-forward work
# ---------------------------------------------------------------------------

with tab_health:
    st.caption(
        "From `baja/<car>/status`. `spool_files` climbing means the agent has "
        "lost the broker and is buffering to disk; it should fall back to 0 "
        "within seconds of the broker returning, and the gap backfills at the "
        "timestamps the data was captured."
    )

    @_fragment(run_every=f"{refresh_s}s")
    def health_panel():
        df = col.frame("health", window_s=max(window_s, 300))
        if df.empty:
            st.caption("no health records yet (the agent sends one every 10 s)")
            return
        left, right = st.columns(2)
        with left:
            for c in ("spool_files", "spool_bytes"):
                if c in df.columns:
                    st.line_chart(df[[c]], height=160)
                    st.caption(c)
        with right:
            for c in ("points_sent", "points_spooled", "cpu_temp_c"):
                if c in df.columns:
                    st.line_chart(df[[c]], height=160)
                    st.caption(c)
        st.dataframe(df.tail(5))

    health_panel()


# ---------------------------------------------------------------------------
# Raw
# ---------------------------------------------------------------------------

with tab_raw:
    st.caption("Last rows per measurement, exactly as parsed from line protocol.")

    @_fragment(run_every=f"{refresh_s}s")
    def raw_panel():
        for meas in col.measurements():
            latest = col.latest(meas)
            if latest:
                shown = {
                    k: (round(v, 4) if isinstance(v, float) else v)
                    for k, v in latest.items()
                    if k != "_time"
                }
                st.write(
                    f"**{meas}** · "
                    f"{time.strftime('%H:%M:%S', time.localtime(latest['_time']))}"
                )
                st.json(shown, expanded=False)

    raw_panel()


# ---------------------------------------------------------------------------
# Recording controls
# ---------------------------------------------------------------------------

with st.sidebar:
    if st.button("Reconnect / apply settings"):
        col.stop()                      # close the CSVs and drop the old subscription
        st.session_state["gen"] += 1
        st.cache_resource.clear()
        st.rerun()

    if col.logging_enabled and col.session_dir:
        st.caption(f"Writing to `{col.session_dir}`")

        @_fragment(run_every=f"{max(refresh_s, 2.0)}s")
        def rows_written():
            st.caption(f"{col.stats.rows_logged:,} rows so far")

        rows_written()
        if st.button("Export session to Parquet"):
            with st.spinner("converting"):
                made = col.export_parquet()
            st.success(f"{len(made)} Parquet files written")
    else:
        st.caption("Not recording. Tick the box, then Reconnect.")
