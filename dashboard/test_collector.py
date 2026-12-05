#!/usr/bin/env python3
"""
test_collector.py - exercise the buffer/CSV path without needing a broker,
by feeding the on_message callback the same bytes Mosquitto would deliver.
Run:  python3 test_collector.py
"""

import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from collector import Collector


def msg(topic, payload):
    return SimpleNamespace(topic=topic, payload=payload.encode())


tmp = tempfile.mkdtemp()
c = Collector(host="127.0.0.1", port=1883, window_s=60, log_dir=tmp)

now_ns = time.time_ns()
batch = "\n".join(
    f"ENGINE_STATUS,car=car1 rpm={4000 + i},fuel_pct=70,seq={i}i "
    f"{now_ns + i * 20_000_000}"
    for i in range(50)
)
batch += "\n" + "\n".join(
    f"WHEEL_SPEED,car=car1 speed_kmh={30 + i * 0.1},"
    f"seq={i}i {now_ns + i * 20_000_000}"
    for i in range(20)
)

c._on_message(None, None, msg("baja/car1/telemetry", batch))
c._on_message(
    None,
    None,
    msg(
        "baja/car1/status",
        f'health,car=car1 uptime_s=30.0,points_sent=70i,spool_files=0i,'
        f'cpu_temp_c=48.2,throttled="0x0" {now_ns}',
    ),
)
c._on_message(None, None, msg("baja/car1/status", "online"))  # retained LWT

fails = []


def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")


check("measurements", c.measurements(), ["ENGINE_STATUS", "WHEEL_SPEED", "health"])
check("points", c.stats.points, 71)
check("bad lines", c.stats.bad_lines, 0)
check("non-lineproto (the LWT)", c.stats.non_lineproto, 1)
check("rows logged", c.stats.rows_logged, 71)

df = c.frame("ENGINE_STATUS")
check("frame rows", len(df), 50)
check("index type", type(df.index).__name__, "DatetimeIndex")
check("index sorted", df.index.is_monotonic_increasing, True)
check("rpm first", df["rpm"].iloc[0], 4000.0)
check("rpm last", df["rpm"].iloc[-1], 4049.0)
check("tag kept", df["car"].iloc[0], "car1")

# window pruning: nothing older than the window survives
old = f"OLD,car=car1 v=1 {now_ns - 3600 * 10**9}"
c._on_message(None, None, msg("baja/car1/telemetry", old))
check("old row pruned by window", len(c.frame("OLD", window_s=60)), 0)
check("old row still buffered", len(c.frame("OLD", window_s=7200)), 1)

latest = c.latest("WHEEL_SPEED")
check("latest speed_kmh", round(latest["speed_kmh"], 2), 31.9)

# CSVs land one per measurement, with a header and one row per point
files = sorted(p.name for p in Path(c.session_dir).glob("*.csv"))
check("csv files", files, ["ENGINE_STATUS.csv", "OLD.csv", "WHEEL_SPEED.csv", "health.csv"])
lines = Path(c.session_dir, "ENGINE_STATUS.csv").read_text().splitlines()
check("csv line count (header + 50)", len(lines), 51)
check("csv header", lines[0], "_time,car,rpm,fuel_pct,seq")

made = c.export_parquet()
check("parquet files", len(made), 4)
import pandas as pd  # noqa: E402

pq = pd.read_parquet(Path(c.session_dir) / "ENGINE_STATUS.parquet")
check("parquet rows", len(pq), 50)
check("parquet time dtype", str(pq["_time"].dtype).startswith("datetime64"), True)

c.stop()

if fails:
    print(f"FAIL - {len(fails)} problem(s):")
    for f in fails:
        print("  " + f)
    raise SystemExit(1)
print(f"ok - collector tests passed (session dir {c.session_dir})")
