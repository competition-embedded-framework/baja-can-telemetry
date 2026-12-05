#!/usr/bin/env python3
"""
collector.py - subscribe to the broker, parse, buffer in RAM, log to disk.

This is the whole of what Telegraf + InfluxDB used to do for the bench, minus
the parts a bench doesn't need. Two jobs:

  1. A rolling in-memory window per measurement, for the live plots. Bounded
     by time AND by row count, so a runaway forger can't exhaust RAM.
  2. An append-only CSV per measurement, written as rows arrive, so a session
     can be loaded into pandas afterwards.

CSV, not Parquet, for the live write. Parquet has to be finalised to be
readable; an append-only CSV survives a Ctrl-C, an OOM or a power cut with
every row up to the last flush intact. That's the same reasoning as design
rule 5 (`.ts`, never `.mp4`) applied to a text file. Export to Parquet at the
end of the session, once the data has stopped moving.

Threading: paho runs its own network thread. It appends under a lock; the
Streamlit script thread reads snapshots under the same lock. Nothing else is
shared.
"""

from __future__ import annotations

import csv
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import paho.mqtt.client as mqtt

try:  # paho-mqtt 2.x
    from paho.mqtt.client import CallbackAPIVersion

    _PAHO2 = True
except ImportError:  # paho-mqtt 1.x
    _PAHO2 = False

from lineproto import parse_payload

# Hard ceiling per measurement, whatever the time window says. IMU_ACCEL and
# IMU_GYRO arrive at 25 Hz each, so 30 000 rows is ~20 minutes of either.
MAX_ROWS = 30_000


@dataclass
class Stats:
    connected: bool = False
    connect_error: str = ""
    messages: int = 0
    points: int = 0
    bad_lines: int = 0
    non_lineproto: int = 0
    last_rx_monotonic: float = 0.0
    rows_logged: int = 0
    measurements: dict[str, int] = field(default_factory=dict)

    @property
    def age_s(self) -> float:
        if not self.last_rx_monotonic:
            return float("inf")
        return time.monotonic() - self.last_rx_monotonic


class Collector:
    """One live subscription. Create it once per Streamlit session and cache it."""

    def __init__(
        self,
        host: str,
        port: int = 1883,
        topic: str = "baja/+/#",
        username: str | None = None,
        password: str | None = None,
        ca_cert: str | None = None,
        window_s: float = 300.0,
        log_dir: str | Path | None = None,
    ):
        self.host = host
        self.port = int(port)
        self.topic = topic
        self.window_s = float(window_s)

        self._lock = threading.Lock()
        self._buf: dict[str, deque[dict[str, Any]]] = defaultdict(
            lambda: deque(maxlen=MAX_ROWS)
        )
        self.stats = Stats()

        # --- disk logging -------------------------------------------------
        self.session_dir: Path | None = None
        self._writers: dict[str, tuple[Any, csv.DictWriter]] = {}
        self.logging_enabled = log_dir is not None
        if self.logging_enabled:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            self.session_dir = Path(log_dir) / stamp
            self.session_dir.mkdir(parents=True, exist_ok=True)

        # --- mqtt ---------------------------------------------------------
        cid = f"baja-dash-{int(time.time())}"
        if _PAHO2:
            self.client = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=cid)
        else:
            self.client = mqtt.Client(client_id=cid)
        if username:
            self.client.username_pw_set(username, password or None)
        if ca_cert:
            self.client.tls_set(ca_certs=ca_cert)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.client.reconnect_delay_set(min_delay=1, max_delay=15)

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        try:
            self.client.connect_async(self.host, self.port, keepalive=30)
            self.client.loop_start()
        except Exception as exc:  # noqa: BLE001
            self.stats.connect_error = str(exc)

    def stop(self) -> None:
        try:
            self.client.loop_stop()
            self.client.disconnect()
        except Exception:  # noqa: BLE001
            pass
        with self._lock:
            for fh, _ in self._writers.values():
                try:
                    fh.close()
                except Exception:  # noqa: BLE001
                    pass
            self._writers.clear()

    # -- callbacks (paho 1.x and 2.x signatures differ) --------------------

    def _on_connect(self, client, userdata, flags, rc, properties=None):  # noqa: ANN001
        ok = (getattr(rc, "is_failure", None) is False) or (rc == 0)
        self.stats.connected = bool(ok)
        if ok:
            self.stats.connect_error = ""
            client.subscribe(self.topic, qos=0)
        else:
            self.stats.connect_error = f"connect refused: {rc}"

    def _on_disconnect(self, client, userdata, *args):  # noqa: ANN001
        self.stats.connected = False

    def _on_message(self, client, userdata, msg):  # noqa: ANN001
        points, bad = parse_payload(msg.payload)
        now_wall = time.time()
        if not points:
            # The agent's retained last-will payloads are the literal strings
            # "online" / "offline" on baja/<car>/lwt. Expected, not an error.
            # (They were on .../status until 2026-08-31; they moved because
            # Telegraf has one parser per input and choked on them. This
            # dashboard subscribes to baja/+/# and tolerates either.)
            self.stats.non_lineproto += 1
            self.stats.messages += 1
            self.stats.last_rx_monotonic = time.monotonic()
            return

        rows_by_meas: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for pt in points:
            ts = pt.ts_ns / 1e9 if pt.ts_ns else now_wall
            row: dict[str, Any] = {"_time": ts}
            row.update(pt.tags)
            row.update(pt.fields)
            rows_by_meas[pt.measurement].append(row)

        with self._lock:
            for meas, rows in rows_by_meas.items():
                self._buf[meas].extend(rows)
                self.stats.measurements[meas] = (
                    self.stats.measurements.get(meas, 0) + len(rows)
                )
                if self.logging_enabled:
                    self._write_csv(meas, rows)
            self.stats.messages += 1
            self.stats.points += len(points)
            self.stats.bad_lines += bad
            self.stats.last_rx_monotonic = time.monotonic()

    # -- disk --------------------------------------------------------------

    def _write_csv(self, meas: str, rows: list[dict[str, Any]]) -> None:
        """Append rows. Called with the lock held."""
        assert self.session_dir is not None
        entry = self._writers.get(meas)
        if entry is None:
            safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in meas)
            path = self.session_dir / f"{safe}.csv"
            fh = path.open("w", newline="", encoding="utf-8")
            # Field set is fixed by the first batch: every row of a given CAN
            # message carries the same signals, so a later surprise column
            # means the DBC changed mid-session and belongs in a new file.
            writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()),
                                    extrasaction="ignore")
            writer.writeheader()
            entry = (fh, writer)
            self._writers[meas] = entry
        fh, writer = entry
        writer.writerows(rows)
        fh.flush()
        self.stats.rows_logged += len(rows)

    def export_parquet(self) -> list[Path]:
        """Convert this session's CSVs to Parquet. Call when data has stopped."""
        import pandas as pd

        if self.session_dir is None:
            return []
        out: list[Path] = []
        with self._lock:
            for fh, _ in self._writers.values():
                fh.flush()
        for csv_path in sorted(self.session_dir.glob("*.csv")):
            df = pd.read_csv(csv_path)
            if df.empty:
                continue
            df["_time"] = pd.to_datetime(df["_time"], unit="s")
            pq = csv_path.with_suffix(".parquet")
            df.to_parquet(pq, index=False)
            out.append(pq)
        return out

    # -- reads -------------------------------------------------------------

    def measurements(self) -> list[str]:
        with self._lock:
            return sorted(self._buf.keys())

    def frame(self, meas: str, window_s: float | None = None):
        """Rolling window for one measurement as a DataFrame indexed by time."""
        import pandas as pd

        window = self.window_s if window_s is None else float(window_s)
        with self._lock:
            rows = list(self._buf.get(meas, ()))
        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows)
        cutoff = time.time() - window
        df = df[df["_time"] >= cutoff]
        if df.empty:
            return df
        df["_time"] = pd.to_datetime(df["_time"], unit="s")
        return df.set_index("_time").sort_index()

    def latest(self, meas: str) -> dict[str, Any] | None:
        with self._lock:
            buf = self._buf.get(meas)
            return dict(buf[-1]) if buf else None
