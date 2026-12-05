#!/usr/bin/env python3
"""
baja_agent.py - CAN -> MQTT telemetry agent for Poli Baja.

Design principles:
  1. Local disk is the source of truth. The network is best-effort.
     A dropped 4G link must never lose data.
  2. Batch at a few Hz, never one MQTT message per CAN frame.
  3. Payload is InfluxDB line protocol, so Telegraf needs zero glue code.
  4. Explicit nanosecond timestamps, so backfilled data lands in the right
     place on the graph instead of at the time it arrived.
  5. Backpressure drops cheap high-rate channels first, never events.

Threads:
  reader   - SocketCAN -> decode -> sample queue
  gps      - polls the modem's GNSS into that same sample queue
  batcher  - queue -> line protocol batches -> publisher
  modem    - polls signal quality every N seconds
  drainer  - replays the on-disk spool when the link comes back

Run:  python3 baja_agent.py /etc/baja-agent.yaml
"""

from __future__ import annotations

import getpass
import gzip
import hashlib
import json
import logging
import math
import os
import queue
import random
import re
import shutil
import signal
import socket
import string
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import can
import cantools
import yaml

try:  # paho-mqtt 2.x
    from paho.mqtt.client import CallbackAPIVersion
    import paho.mqtt.client as mqtt

    _PAHO2 = True
except ImportError:  # paho-mqtt 1.x
    import paho.mqtt.client as mqtt

    _PAHO2 = False

log = logging.getLogger("baja")

# --------------------------------------------------------------------------
# InfluxDB line protocol helpers
# --------------------------------------------------------------------------

_ESC_TAG = str.maketrans({",": r"\,", "=": r"\=", " ": r"\ "})
_ESC_MEAS = str.maketrans({",": r"\,", " ": r"\ "})

# Fields that need more than the default 6 significant digits.
#
# %.6g is right for every CAN signal here -- rpm, millimetres, g, degrees C --
# and it keeps 50 Hz channels cheap. It is WRONG for a coordinate. A Sao Paulo
# latitude is -23.191767: six significant digits leaves four decimal places,
# and 0.0001 deg is 11 m. That quantises a 150 m track into a staircase, and
# the damage happens here, on the wire, where nothing downstream can undo it.
# Nine significant digits is ~1 cm -- far below what the module can actually
# resolve -- and costs about 4 bytes on a 1 Hz channel.
_HI_PRECISION = {"lat", "lon", "gate_lat", "gate_lon"}


def esc_tag(s: str) -> str:
    return s.translate(_ESC_TAG)


def esc_meas(s: str) -> str:
    return s.translate(_ESC_MEAS)


def line(measurement: str, tags: dict, fields: dict, ts_ns: int) -> str:
    """Build one InfluxDB line protocol record."""
    tagstr = "".join(f",{esc_tag(k)}={esc_tag(str(v))}" for k, v in sorted(tags.items()))
    parts = []
    for k, v in fields.items():
        if isinstance(v, bool):
            parts.append(f"{esc_tag(k)}={'true' if v else 'false'}")
        elif isinstance(v, int):
            parts.append(f"{esc_tag(k)}={v}i")
        elif isinstance(v, float):
            digits = 9 if k in _HI_PRECISION else 6
            parts.append(f"{esc_tag(k)}={v:.{digits}g}")
        else:
            escaped = str(v).replace("\\", "\\\\").replace('"', '\\"')
            parts.append(f'{esc_tag(k)}="{escaped}"')
    return f"{esc_meas(measurement)}{tagstr} {','.join(parts)} {ts_ns}"


# --------------------------------------------------------------------------
# Spool - on-disk store-and-forward buffer
# --------------------------------------------------------------------------


class Spool:
    """Gzipped batches on disk, replayed when the link returns.

    Files are named <epoch_ns>-<rand>.gz so lexical order == chronological
    order. When the spool exceeds max_bytes we drop the OLDEST files: live
    data is worth more than stale data on a telemetry link.
    """

    def __init__(self, directory: str, max_bytes: int):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.max_bytes = max_bytes
        self._lock = threading.Lock()

    def _suffix(self) -> str:
        return "".join(random.choices(string.ascii_lowercase + string.digits, k=6))

    def put(self, payload: bytes) -> None:
        name = f"{time.time_ns()}-{self._suffix()}.gz"
        tmp = self.dir / (name + ".tmp")
        with self._lock:
            try:
                with gzip.open(tmp, "wb", compresslevel=6) as fh:
                    fh.write(payload)
                os.replace(tmp, self.dir / name)
            except OSError as exc:
                log.error("spool write failed: %s", exc)
                return
            self._enforce_cap()

    def _enforce_cap(self) -> None:
        files = sorted(self.dir.glob("*.gz"))
        total = 0
        sizes = []
        for f in files:
            try:
                s = f.stat().st_size
            except FileNotFoundError:
                continue
            sizes.append((f, s))
            total += s
        i = 0
        while total > self.max_bytes and i < len(sizes):
            f, s = sizes[i]
            try:
                f.unlink()
                total -= s
                log.warning("spool over cap, dropped oldest: %s", f.name)
            except FileNotFoundError:
                pass
            i += 1

    def oldest(self) -> Path | None:
        files = sorted(self.dir.glob("*.gz"))
        return files[0] if files else None

    def read(self, path: Path) -> bytes | None:
        try:
            with gzip.open(path, "rb") as fh:
                return fh.read()
        except (OSError, EOFError) as exc:
            log.error("corrupt spool file %s (%s), removing", path.name, exc)
            path.unlink(missing_ok=True)
            return None

    def depth(self) -> tuple[int, int]:
        files = list(self.dir.glob("*.gz"))
        total = 0
        for f in files:
            try:
                total += f.stat().st_size
            except FileNotFoundError:
                pass
        return len(files), total


# --------------------------------------------------------------------------
# SessionArchive - a copy of everything the agent publishes, kept on the card
# --------------------------------------------------------------------------


def _safe_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", s) or "session"


def _fsync_dir(path: Path) -> None:
    """Make a rename/create durable. Best effort: not every filesystem allows it."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


class SessionArchive:
    """Append-only, per-session copy of every payload handed to MQTT.

    Why it exists. The Spool only holds what could NOT be sent, and deletes each
    batch the moment it is published. With the link up, nothing stayed on the SD
    card at all -- so "local disk is the source of truth" (design rule 2) was only
    true while the link was down. This keeps one copy of everything, link up or
    not, as a backup of what the server received.

    What is written. The payloads exactly as they were published: InfluxDB line
    protocol, telemetry and health lines interleaved in the order the agent
    produced them. It is the decimated stream, not full-rate CAN. Because it is
    line protocol it can be loaded into InfluxDB as it is (`influx write`).

    Layout, one directory per session (= one agent run):

        <dir>/<session>/manifest.json     what this is, and whether it ended cleanly
        <dir>/<session>/seg-000001.lp.gz  closed segments, gzip, in order
        <dir>/<session>/seg-000003.lp     the segment being written (plain text)

    Surviving a power cut. The open segment is plain text so that whatever
    reached the card is readable: a cut costs the last `fsync_s` seconds and at
    most one torn line, which tools/session_export.py drops. Closed segments are
    compressed (~5x) off the hot path. `manifest.json` has `clean_shutdown:
    false` from the first second and flips to true only on an orderly stop, so a
    session that was cut short says so.

    It must never hurt the agent. Writes happen in their own thread behind a
    bounded queue: a slow or failing card makes this drop (and count) archive
    batches, it never blocks the batcher and never raises into it. The counters
    go out in the health record, so a dead archive is visible from the paddock.
    """

    SCHEMA = 1

    def __init__(self, cfg: dict, car_id: str, session: str | None, meta: dict | None = None):
        self.enabled = bool(cfg.get("enabled", True))
        self.root = Path(cfg.get("dir", "/data/sessions"))
        self.segment_s = float(cfg.get("segment_s", 600))
        self.segment_max = int(cfg.get("segment_max_bytes", 32 * 1024 * 1024))
        self.max_bytes = int(cfg.get("max_bytes", 4 * 1024**3))
        self.min_free = int(float(cfg.get("min_free_mb", 500)) * 1e6)
        self.fsync_s = float(cfg.get("fsync_s", 1))
        self.compress = bool(cfg.get("compress", True))
        self.level = int(cfg.get("compress_level", 5))
        self.car_id = car_id
        self.session = session or f"nosession-{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}"
        self.meta = dict(meta or {})
        self.dir = self.root / _safe_name(self.session)
        self.q: queue.Queue = queue.Queue(maxsize=int(cfg.get("queue_size", 5000)))
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="archive", daemon=True)
        self._lock = threading.Lock()  # guards `dropped`, bumped from two threads
        self._dead = False
        self.lines = 0
        self.bytes = 0
        self.dropped = 0
        self.errors = 0
        self._rows: list[dict] = []
        self._fh = None
        self._path: Path | None = None
        self._seg_no = 0
        self._seg_started = 0.0
        self._seg_lines = 0
        self._seg_bytes = 0
        self._seg_t_min: int | None = None
        self._seg_t_max: int | None = None
        self._retry_at = 0.0
        self._last_err_log = 0.0
        self._started_ns = 0
        self._clock: dict = {}

    # -- public ------------------------------------------------------------

    def start(self) -> None:
        if self.enabled:
            self._thread.start()

    def put(self, payload: bytes) -> None:
        """Called from the publisher on every payload. Never blocks, never raises."""
        if not self.enabled or self._dead:
            return
        try:
            self.q.put_nowait(payload)
        except queue.Full:
            with self._lock:
                self.dropped += 1

    def stop(self) -> None:
        if not self.enabled or not self._thread.is_alive():
            return
        self._stop.set()
        self._thread.join(timeout=15)

    def stats(self) -> dict:
        return {
            "archive_lines": self.lines,
            "archive_bytes": self.bytes,
            "archive_segments": len(self._rows),
            "archive_dropped": self.dropped,
            "archive_errors": self.errors,
        }

    # -- writer thread -----------------------------------------------------

    def _run(self) -> None:
        try:
            self._open_session()
        except Exception as exc:  # noqa: BLE001
            log.error("session archive disabled - cannot start (%s)", exc)
            self._dead = True
            return
        last_sync = time.monotonic()
        while True:
            items: list[bytes] = []
            try:
                items.append(self.q.get(timeout=0.5))
                while True:
                    items.append(self.q.get_nowait())
            except queue.Empty:
                pass
            if items:
                self._write(items)
            now = time.monotonic()
            if self._fh is not None:
                if now - last_sync >= self.fsync_s:
                    self._sync()
                    last_sync = now
                if now - self._seg_started >= self.segment_s or self._seg_bytes >= self.segment_max:
                    self._rotate()
            if self._stop.is_set() and self.q.empty():
                break
        self._finish()

    def _err(self, what: str, exc: Exception) -> None:
        self.errors += 1
        now = time.monotonic()
        if now - self._last_err_log > 30:  # a full card must not fill the journal too
            self._last_err_log = now
            log.error("session archive: %s failed (%s)", what, exc)

    def _write(self, items: list[bytes]) -> None:
        if self._fh is None:
            if time.monotonic() < self._retry_at:
                with self._lock:
                    self.dropped += len(items)
                return
            try:
                self._open_segment()
            except OSError as exc:
                self._err("open segment", exc)
                self._retry_at = time.monotonic() + 5
                with self._lock:
                    self.dropped += len(items)
                return
        # Fill the segment up to its size cap, rotate, carry on: when the card is
        # slow and batches pile up, one write must not overshoot the cap by a
        # whole backlog.
        i = 0
        while i < len(items):
            if self._seg_bytes >= self.segment_max and self._seg_lines:
                self._rotate()
                if self._fh is None:
                    with self._lock:
                        self.dropped += len(items) - i
                    return
            j = i
            size = self._seg_bytes
            while j < len(items) and (size < self.segment_max or j == i):
                size += len(items[j]) + 1
                j += 1
            buf = b"".join(p if p.endswith(b"\n") else p + b"\n" for p in items[i:j])
            try:
                self._fh.write(buf)
                self._fh.flush()
            except OSError as exc:
                self._err("write", exc)
                with self._lock:
                    self.dropped += len(items) - i
                self._abandon_handle()
                self._retry_at = time.monotonic() + 5
                return
            self._account(buf)
            i = j

    def _account(self, buf: bytes) -> None:
        self._seg_bytes += len(buf)
        self.bytes += len(buf)
        for ln in buf.split(b"\n"):
            if not ln or ln[:1] == b"#":
                continue
            self._seg_lines += 1
            self.lines += 1
            try:
                t = int(ln[ln.rfind(b" ") + 1:])
            except ValueError:
                continue
            if self._seg_t_min is None or t < self._seg_t_min:
                self._seg_t_min = t
            if self._seg_t_max is None or t > self._seg_t_max:
                self._seg_t_max = t

    def _sync(self) -> None:
        try:
            self._fh.flush()
            os.fsync(self._fh.fileno())
        except OSError as exc:
            self._err("fsync", exc)

    def _abandon_handle(self) -> None:
        """The card errored under us: drop the handle, keep the file for recovery."""
        try:
            self._fh.close()
        except OSError:
            pass
        self._fh = None

    # -- session / segment lifecycle ----------------------------------------

    def _open_session(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self._started_ns = time.time_ns()
        self._clock = self._clock_info()
        self._recover_old()
        self._write_manifest(ended=False, clean=False)
        self._enforce_caps()
        self._open_segment()

    @staticmethod
    def _clock_info() -> dict:
        """Was the clock trustworthy when this session began? (Part 7.7: no RTC.)"""
        info: dict = {"ntp_synced": None, "uptime_s": None}
        try:
            info["uptime_s"] = float(Path("/proc/uptime").read_text().split()[0])
        except (OSError, ValueError, IndexError):
            pass
        try:
            out = subprocess.run(
                ["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                capture_output=True, text=True, timeout=3,
            )
            if out.returncode == 0 and out.stdout.strip() in ("yes", "no"):
                info["ntp_synced"] = out.stdout.strip() == "yes"
        except (OSError, subprocess.SubprocessError):
            pass
        return info

    def _open_segment(self) -> None:
        self._seg_no += 1
        self._path = self.dir / f"seg-{self._seg_no:06d}.lp"
        self._fh = open(self._path, "ab")
        self._seg_started = time.monotonic()
        self._seg_lines = self._seg_bytes = 0
        self._seg_t_min = self._seg_t_max = None
        self._rows.append({"name": self._path.name, "closed": False})
        self._write_manifest(ended=False, clean=False)

    def _close_segment(self) -> None:
        """Seal the open segment: fsync, drop it if empty, otherwise gzip it."""
        if self._fh is None or self._path is None:
            return
        row = self._rows[-1]
        try:
            self._fh.flush()
            os.fsync(self._fh.fileno())
        except OSError as exc:
            self._err("fsync", exc)
        try:
            self._fh.close()
        except OSError:
            pass
        self._fh = None
        path = self._path
        if self._seg_lines == 0:
            path.unlink(missing_ok=True)
            self._rows.pop()
            return
        row.update(lines=self._seg_lines, bytes=self._seg_bytes,
                   t_first_ns=self._seg_t_min, t_last_ns=self._seg_t_max, closed=True)
        if self.compress:
            try:
                gz = self._gzip(path)
                row["name"] = gz.name
                row["gz_bytes"] = gz.stat().st_size
            except OSError as exc:  # keep the plain file: data beats tidiness
                self._err("compress", exc)
        _fsync_dir(self.dir)

    def _gzip(self, path: Path) -> Path:
        gz = path.with_name(path.name + ".gz")
        tmp = path.with_name(path.name + ".gz.tmp")
        try:
            with open(path, "rb") as src, open(tmp, "wb") as raw:
                with gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=self.level, mtime=0) as dst:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        dst.write(chunk)
                raw.flush()
                os.fsync(raw.fileno())
            os.replace(tmp, gz)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise
        path.unlink(missing_ok=True)
        return gz

    def _rotate(self) -> None:
        self._close_segment()
        self._enforce_caps()
        try:
            self._open_segment()
        except OSError as exc:
            self._err("open segment", exc)
            self._retry_at = time.monotonic() + 5

    def _finish(self) -> None:
        self._close_segment()
        self._write_manifest(ended=True, clean=True)

    # -- manifest ----------------------------------------------------------

    def _write_manifest(self, ended: bool, clean: bool) -> None:
        doc = {
            "schema": self.SCHEMA,
            "session": self.session,
            "car": self.car_id,
            "host": socket.gethostname(),
            "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self._started_ns / 1e9)),
            "started_epoch_ns": self._started_ns,
            "ended_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) if ended else None,
            "clean_shutdown": clean,
            "ntp_synced_at_start": self._clock.get("ntp_synced"),
            "uptime_s_at_start": self._clock.get("uptime_s"),
            "format": "influxdb line protocol, exactly as published (telemetry + health)",
            "segments": self._rows,
            "totals": {"lines": self.lines, "bytes": self.bytes,
                       "dropped_batches": self.dropped, "errors": self.errors},
        }
        doc.update(self.meta)
        tmp = self.dir / "manifest.json.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(doc, fh, indent=1)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.dir / "manifest.json")
        except OSError as exc:
            self._err("manifest", exc)

    # -- recovery and retention -------------------------------------------

    def _recover_old(self) -> None:
        """A power cut leaves the last segment of an old session as plain `.lp`.
        Seal it (gzip) so it is not mistaken for a live one, and say so in its manifest."""
        for d in sorted(p for p in self.root.iterdir() if p.is_dir() and p != self.dir):
            left = sorted(d.glob("seg-*.lp"))
            if not left:
                continue
            man = d / "manifest.json"
            try:
                doc = json.loads(man.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                doc = None
            for f in left:
                name = f.name
                if self.compress:
                    try:
                        name = self._gzip(f).name
                    except OSError as exc:
                        self._err("recover", exc)
                if doc:
                    for row in doc.get("segments", []):
                        if row.get("name") == f.name:
                            row.update(name=name, closed=True, recovered=True)
            if doc:
                doc["recovered_after_unclean_stop"] = True
                try:
                    tmp = man.with_suffix(".json.tmp")
                    tmp.write_text(json.dumps(doc, indent=1), encoding="utf-8")
                    os.replace(tmp, man)
                except OSError as exc:
                    self._err("recover manifest", exc)
            log.warning("session archive: sealed %d segment(s) left by an unclean stop in %s",
                        len(left), d.name)

    def _enforce_caps(self) -> None:
        """Keep the archive under `max_bytes` and the card above `min_free`.

        Deletes the OLDEST closed segments of OTHER sessions, whole, one at a time.
        The session being written is never touched: this is a backup, and losing
        the start of an old run is better than a full card losing the live one."""
        def started(d: Path) -> int:
            # Order sessions by when they began (manifest), NOT by directory
            # mtime: deleting a file inside a directory changes its mtime, which
            # would reshuffle "oldest first" in the middle of the loop below.
            try:
                return int(json.loads((d / "manifest.json").read_text(encoding="utf-8"))
                           .get("started_epoch_ns") or 0)
            except (OSError, ValueError, TypeError):
                return 0

        def listing():
            segs = []
            total = 0
            for d in self.root.iterdir():
                if not d.is_dir():
                    continue
                key = started(d)
                for f in d.iterdir():
                    try:
                        sz = f.stat().st_size
                    except OSError:
                        continue
                    total += sz
                    if d != self.dir and f.name.startswith("seg-") and (
                            f.name.endswith(".lp.gz") or f.name.endswith(".lp")):
                        segs.append((key, d.name, f.name, f, sz))
            return sorted(segs, key=lambda s: s[:3]), total

        try:
            while True:
                segs, total = listing()
                free = shutil.disk_usage(self.root).free
                if total <= self.max_bytes and free >= self.min_free:
                    return
                if not segs:
                    if total > self.max_bytes:
                        log.warning("session archive over cap (%d MB) but only the live session is left",
                                    total // 1_000_000)
                    return
                _, _, _, victim, _ = segs[0]
                victim.unlink(missing_ok=True)
                log.warning("session archive over cap or card nearly full, dropped oldest: %s/%s",
                            victim.parent.name, victim.name)
                left = [f for f in victim.parent.iterdir() if f.name.startswith("seg-")]
                if not left:
                    shutil.rmtree(victim.parent, ignore_errors=True)
        except OSError as exc:
            self._err("retention", exc)


def archive_meta(cfg: dict, cfg_path: str) -> dict:
    """Identify the code and config that produced a session, for its manifest."""
    def sha12(p: str) -> str | None:
        try:
            return hashlib.sha256(Path(p).read_bytes()).hexdigest()[:12]
        except OSError:
            return None

    can_cfg = cfg.get("can") or {}
    dbc = can_cfg.get("dbc")
    return {
        "agent": {"file": Path(__file__).name, "sha256_12": sha12(__file__)},
        "dbc": {"path": dbc, "sha256_12": sha12(dbc) if dbc else None},
        "can_interface": can_cfg.get("interface"),
        "rates_hz": can_cfg.get("rates"),
        "default_rate_hz": can_cfg.get("default_rate_hz"),
        "gps_source": (cfg.get("gps") or {}).get("source"),
        "config": cfg_path,
    }


# --------------------------------------------------------------------------
# Publisher - MQTT with spool fallback
# --------------------------------------------------------------------------


class Publisher:
    def __init__(self, cfg: dict, car_id: str, spool: Spool):
        self.cfg = cfg
        self.car_id = car_id
        self.spool = spool
        self.prefix = cfg.get("topic_prefix", "baja")
        self.connected = threading.Event()
        self._stop = threading.Event()
        # Optional SessionArchive: gets a copy of every payload, link up or not.
        self.archive: "SessionArchive | None" = None

        cid = f"{car_id}-{os.getpid()}"
        if _PAHO2:
            self.client = mqtt.Client(
                CallbackAPIVersion.VERSION2, client_id=cid, clean_session=False
            )
        else:
            self.client = mqtt.Client(client_id=cid, clean_session=False)

        self.password_from = "none"
        if cfg.get("username"):
            self.client.username_pw_set(cfg["username"], self._password(cfg))
        if cfg.get("ca_cert"):
            self.client.tls_set(ca_certs=cfg["ca_cert"])

        # LWT lives on its own topic, NOT on .../status.
        #
        # `status` carries health records in InfluxDB line protocol. These are
        # bare strings. Telegraf has exactly one parser per input, so putting
        # both on one topic makes every birth/death message a `metric parse
        # error` in the server log -- and because the message is retained, it
        # replays on every Telegraf reconnect. The Streamlit dashboard tolerates
        # it (see dashboard/collector.py); the server stack cannot.
        self.client.will_set(
            f"{self.prefix}/{car_id}/lwt", payload="offline", qos=1, retain=True
        )
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.reconnect_delay_set(min_delay=1, max_delay=30)
        # Keep an in-memory queue bounded; overflow goes to the spool instead.
        self.client.max_queued_messages_set(1000)

    def _password(self, cfg: dict) -> str | None:
        """The broker password, from a file, the environment, or the config.

        THE POINT OF THE FIRST TWO IS THAT `car/config/agent.local.yaml` IS A
        TRACKED FILE. Typing the password into it works and then quietly waits
        to be committed to a public repo -- the one rule in this project that
        cannot be undone by a later fix, because a pushed secret is spent
        whatever you do to the file afterwards. So:

          password_file: /etc/baja-agent.secret   preferred on the Pi. Not in
                                                  the repo, survives a git pull,
                                                  and `chmod 600` means it does
                                                  not leak to other users.
          password_env:  MQTT_CAR1_PASSWORD       for a one-off run:
                                                  MQTT_CAR1_PASSWORD=... python3 ...
          password:      <literal>                still works. Fine for a
                                                  throwaway anonymous broker,
                                                  wrong for a real one.

        Most specific wins. A configured source that is missing or empty is
        LOGGED LOUDLY AND THEN IGNORED -- it must never raise.

        That last part is design rule 2 and it is not a style choice. This
        method runs at agent start, in the car, at a track. If an unreadable
        secret file could stop the agent, then a typo in a path -- or an
        `/etc` that is still read-only when the unit starts -- would cost the
        whole session's DATA to save a link that was only ever best-effort.
        A car with no broker still records to disk and backfills later; a car
        with no agent has nothing to backfill. So: say exactly what is wrong,
        carry on unauthenticated, spool, and let `_on_connect` repeat the
        diagnosis when the broker refuses.
        """
        path = cfg.get("password_file")
        if path:
            try:
                pw = Path(path).read_text().strip()
            except PermissionError:
                # The common one, and it has a specific fix. baja-agent.service
                # runs as root, so a 0600 root-owned secret works perfectly as
                # a SERVICE and fails the moment you run the agent by hand on
                # the bench -- which is the documented bench workflow. Give the
                # group read instead of telling people to use sudo, because a
                # bench agent run under sudo writes a root-owned spool that the
                # packaged one then cannot use.
                log.error("mqtt.password_file: %s exists but this user (%s) "
                          "may not read it -- connecting with NO password",
                          path, getpass.getuser())
                log.error("  fix:  sudo chown root:$(id -gn) %s && sudo chmod 640 %s",
                          path, path)
                self.password_from = f"password_file {path} (PERMISSION DENIED)"
                return None
            except OSError as exc:
                log.error("mqtt.password_file: cannot read %s (%s) -- "
                          "connecting with NO password", path, exc)
                self.password_from = f"password_file {path} (UNREADABLE)"
                return None
            if not pw:
                log.error("mqtt.password_file: %s is empty -- "
                          "connecting with NO password", path)
                self.password_from = f"password_file {path} (EMPTY)"
                return None
            self.password_from = f"password_file {path}"
            return pw

        name = cfg.get("password_env")
        if name:
            pw = os.environ.get(name, "")
            if not pw:
                log.error("mqtt.password_env: $%s is not set -- "
                          "connecting with NO password", name)
                self.password_from = f"password_env ${name} (UNSET)"
                return None
            self.password_from = f"password_env ${name}"
            return pw

        pw = cfg.get("password")
        if pw:
            self.password_from = "password in the config file"
            return str(pw)
        self.password_from = "none - no password configured"
        return None

    # -- callbacks (signatures differ between paho 1.x and 2.x) --
    def _on_connect(self, client, userdata, flags, rc, properties=None):
        ok = (getattr(rc, "is_failure", None) is False) or (rc == 0)
        if ok:
            log.info("MQTT connected to %s", self.cfg["host"])
            self.connected.set()
            client.publish(
                f"{self.prefix}/{self.car_id}/lwt", "online", qos=1, retain=True
            )
        else:
            log.error("MQTT connect failed: %s", rc)
            # Log the diagnosis ONCE, not on every reconnect attempt -- this
            # retries every second and the useful line would scroll away.
            if not getattr(self, "_explained", False):
                self._explained = True
                if "auth" in str(rc).lower() or str(rc).strip() == "5":
                    log.error(
                        "  the broker refused the CREDENTIALS, not the network: "
                        "user=%r, password from %s",
                        self.cfg.get("username"), self.password_from,
                    )
                    if not self.cfg.get("username"):
                        log.error(
                            "  no mqtt.username is set, so this connected "
                            "anonymously. server/pc/ requires a username and "
                            "password; see docs/MANUAL.md Part 9.")

    def _on_disconnect(self, client, userdata, *args):
        log.warning("MQTT disconnected")
        self.connected.clear()

    def start(self) -> None:
        try:
            self.client.connect_async(self.cfg["host"], int(self.cfg.get("port", 8883)), 30)
        except Exception as exc:  # noqa: BLE001
            log.error("initial connect_async failed: %s", exc)
        self.client.loop_start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self.client.publish(
                f"{self.prefix}/{self.car_id}/lwt", "offline", qos=1, retain=True
            )
            time.sleep(0.3)
            self.client.loop_stop()
            self.client.disconnect()
        except Exception:  # noqa: BLE001
            pass

    def topic(self, leaf: str) -> str:
        return f"{self.prefix}/{self.car_id}/{leaf}"

    def send(self, leaf: str, payload: bytes, qos: int = 0) -> bool:
        """Publish if connected, otherwise spool. Returns True if it went out.

        Every payload is also copied to the session archive FIRST, whatever the
        link is doing: the archive is the record of what the agent produced, the
        spool is only the retry queue. Spool replays (drain_loop) are not copied
        again -- they were archived when they were first produced."""
        if self.archive is not None:
            self.archive.put(payload)
        if not self.connected.is_set():
            self.spool.put(payload)
            return False
        info = self.client.publish(self.topic(leaf), payload, qos=qos)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            self.spool.put(payload)
            return False
        return True

    def drain_loop(self) -> None:
        """Replay spooled batches whenever the link is up."""
        while not self._stop.is_set():
            if not self.connected.is_set():
                time.sleep(2)
                continue
            path = self.spool.oldest()
            if path is None:
                time.sleep(2)
                continue
            payload = self.spool.read(path)
            if payload is None:
                continue
            info = self.client.publish(self.topic("telemetry"), payload, qos=1)
            try:
                info.wait_for_publish(timeout=15)
            except (ValueError, RuntimeError):
                time.sleep(1)
                continue
            if info.is_published():
                path.unlink(missing_ok=True)
                # Gentle pacing so backfill never starves live data.
                time.sleep(0.05)
            else:
                time.sleep(2)


# --------------------------------------------------------------------------
# CAN reader
# --------------------------------------------------------------------------


@dataclass
class Sample:
    measurement: str
    fields: dict
    ts_ns: int
    seq: int


class Reader(threading.Thread):
    """SocketCAN -> decoded samples, with per-message decimation."""

    def __init__(self, cfg: dict, out: queue.Queue, stop: threading.Event):
        super().__init__(name="reader", daemon=True)
        self.cfg = cfg
        self.out = out
        self.stop = stop
        self.seq = 0
        self.dropped = 0
        self.db = cantools.database.load_file(cfg["dbc"])
        default_hz = float(cfg.get("default_rate_hz", 10))
        rates = cfg.get("rates", {}) or {}
        # message name -> minimum interval between published samples
        self.min_interval = {}
        for msg in self.db.messages:
            hz = float(rates.get(msg.name, default_hz))
            self.min_interval[msg.frame_id] = (1.0 / hz) if hz > 0 else 0.0
        self.last_pub: dict[int, float] = {}
        self._bad_logged: set[int] = set()

    def run(self) -> None:
        bus = None
        while not self.stop.is_set():
            try:
                if bus is None:
                    bus = can.Bus(
                        channel=self.cfg["interface"],
                        interface="socketcan",
                        receive_own_messages=False,
                    )
                    log.info("CAN bus open on %s", self.cfg["interface"])
                msg = bus.recv(timeout=1.0)
                if msg is None or msg.is_error_frame:
                    continue
                self._on_frame(msg)
            except (can.CanError, OSError) as exc:
                log.error("CAN error: %s - reopening in 2s", exc)
                try:
                    if bus:
                        bus.shutdown()
                except Exception:  # noqa: BLE001
                    pass
                bus = None
                time.sleep(2)
        if bus:
            bus.shutdown()

    # NOT `_handle`: threading.Thread.__init__ assigns self._handle = _ThreadHandle()
    # on Python 3.13+, which shadows any method of that name on a Thread subclass
    # and makes the call below raise "'_thread._ThreadHandle' object is not
    # callable". Keep private helpers on Thread subclasses out of threading's
    # namespace.
    def _on_frame(self, msg: can.Message) -> None:
        interval = self.min_interval.get(msg.arbitration_id)
        if interval is None:
            return  # not in the DBC: ignored (full-rate CAN is recorded nowhere)
        now = msg.timestamp or time.time()
        last = self.last_pub.get(msg.arbitration_id, 0.0)
        if interval > 0 and (now - last) < interval:
            return
        self.last_pub[msg.arbitration_id] = now

        try:
            decoded = self.db.decode_message(msg.arbitration_id, msg.data)
        except (KeyError, ValueError, cantools.database.errors.Error) as exc:
            # cantools raises DecodeError for a frame SHORTER than the DBC says
            # (a module sending DLC 4 against a DLC 8 message). It is not a
            # ValueError, and uncaught it ends this thread: the agent keeps
            # logging "agent up" and publishes no CAN at all. So catch it, and
            # say so ONCE per ID -- at debug level it was invisible, and a
            # wrong DLC is exactly the fault that looks like "no data".
            if msg.arbitration_id not in self._bad_logged:
                self._bad_logged.add(msg.arbitration_id)
                log.warning("frame 0x%X (%d bytes) does not decode: %s -- "
                            "check the DLC against the DBC; dropping these frames",
                            msg.arbitration_id, len(msg.data), exc)
            else:
                log.debug("decode failed for 0x%X: %s", msg.arbitration_id, exc)
            return

        name = self.db.get_message_by_frame_id(msg.arbitration_id).name
        fields = {}
        for k, v in decoded.items():
            # NamedSignalValue (enums) stringify cleanly
            fields[k] = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)

        self.seq += 1
        sample = Sample(name, fields, int(now * 1e9), self.seq)
        try:
            self.out.put_nowait(sample)
        except queue.Full:
            self.dropped += 1


# --------------------------------------------------------------------------
# GNSS - position from the modem, into the same pipeline as CAN
# --------------------------------------------------------------------------
#
# WHY ModemManager, AND NOT gpsd OR RAW NMEA
# ------------------------------------------
# The SIM7600G-H exposes GNSS three ways, and only ONE of them can hold
# /dev/ttyUSB1 at a time:
#
#   mmcli --location-get   ModemManager already owns that port, because it
#                          already owns the modem for the 4G link. No second
#                          claimant, no new daemon, no new package -- and this
#                          agent already shells out to mmcli for signal
#                          quality, so the failure modes are ones we know.
#   gpsd                   a second daemon wanting the SAME port. Whichever of
#                          the two starts first wins, and that changes between
#                          boots. This is the single most common reason "GPS
#                          worked yesterday" stops being true.
#   raw NMEA on ttyUSB1    possible only after telling ModemManager to ignore
#                          the port with a udev rule -- which then breaks
#                          mmcli --location-get, and with it the signal
#                          reporting in Health above.
#
# ModemManager it is. That decision is written up in docs/MANUAL.md Part 7.1,
# and it has to be switched on: --location-enable-gps-nmea/-raw plus a 1 s
# refresh rate. ModemManager forgets all of that on every reboot and every MM
# restart, so config/modem-boot.sh sets it on EVERY boot (tools/modem_setup.sh
# only on the first). An empty map with gps_errors at 0 means: check
# `mmcli -m any --location-status` before blaming the sky.
#
# THE COST IS THE RATE, AND IT IS WORTH STATING PLAINLY.
# One `mmcli` fork per sample caps this at ~1 Hz, which is also the module's
# default NMEA output rate. At 60 km/h that is a point every 17 m: enough to
# draw the lap and to say which part of the track a data spike happened on,
# NOT enough to resolve a corner apex or to differentiate lines through it.
# If the dynamics subteam ever needs 5-10 Hz, the upgrade is the udev rule in
# Part 7.1 plus a serial reader on ttyUSB1 behind the same GnssSource
# interface below -- and nothing else in this file, in the batcher, in
# Telegraf or in Grafana changes, because the samples land in the same queue
# either way.

# Talker id is deliberately not matched. The SIM7600 emits $GPGGA while it is
# tracking GPS alone and $GNGGA the moment GLONASS or Galileo joins, so code
# that greps for "$GPGGA" works on the bench and then quietly stops working
# outdoors with a better sky view -- which is the worst possible direction for
# that bug to fail in. Match on the last three characters instead.
_NMEA_MIN_LEN = 9


def nmea_deg(value: str, hemi: str) -> float | None:
    """NMEA ddmm.mmmm + hemisphere -> signed decimal degrees.

    Latitude is ddmm.mmmm and longitude is dddmm.mmmm, so the split between
    degrees and minutes is two characters left of the decimal point in both.
    Slicing from the point handles either without being told which it is.
    """
    if not value or not hemi:
        return None
    dot = value.find(".")
    if dot < 3:
        return None
    try:
        deg = float(value[: dot - 2])
        minutes = float(value[dot - 2 :])
    except ValueError:
        return None
    if minutes >= 60.0:
        return None
    out = deg + minutes / 60.0
    return -out if hemi.upper() in ("S", "W") else out


def parse_nmea(sentences) -> dict:
    """Reduce a burst of NMEA sentences to the fields worth publishing.

    Three sentence types carry different halves of the answer and none has all
    of it: GGA has fix quality, satellites USED (not in view) and HDOP; RMC has
    speed over ground and course; VTG has speed in km/h directly. Later
    sentences win, which is what we want -- a burst is in chronological order.

    Returns a dict that may be empty. `fix` is present whenever a GGA was seen,
    and `fix == 0` is the authoritative "no position right now": ModemManager
    caches the LAST known location and will keep serving it after the fix is
    lost, so trusting its lat/long without this check draws a car parked at the
    last place it had sky.
    """
    out: dict = {}
    for raw in sentences or ():
        s = (raw or "").strip()
        if len(s) < _NMEA_MIN_LEN or s[0] != "$":
            continue
        star = s.rfind("*")
        body = s[1:star] if star > 0 else s[1:]
        f = body.split(",")
        if len(f[0]) < 5:
            continue
        kind = f[0][2:5]
        try:
            if kind == "GGA" and len(f) >= 10:
                quality = int(f[6]) if f[6] else 0
                out["fix"] = quality
                if f[7]:
                    out["sats"] = int(f[7])
                if f[8]:
                    out["hdop"] = float(f[8])
                if quality:
                    if f[9]:
                        out["alt_m"] = float(f[9])
                    lat = nmea_deg(f[2], f[3])
                    lon = nmea_deg(f[4], f[5])
                    if lat is not None and lon is not None:
                        out["lat"], out["lon"] = lat, lon
            elif kind == "RMC" and len(f) >= 9:
                # Field 2 is 'A' for valid, 'V' for warning. A 'V' RMC still
                # carries stale coordinates, so this gate is not optional.
                if f[2] == "A":
                    lat = nmea_deg(f[3], f[4])
                    lon = nmea_deg(f[5], f[6])
                    if lat is not None and lon is not None:
                        out["lat"], out["lon"] = lat, lon
                    if f[7]:
                        # Speed over ground is in KNOTS here, not km/h.
                        out["speed_kmh"] = float(f[7]) * 1.852
                    if f[8]:
                        out["course_deg"] = float(f[8])
            elif kind == "VTG" and len(f) >= 8:
                if f[7]:
                    out["speed_kmh"] = float(f[7])
                if f[1]:
                    out["course_deg"] = float(f[1])
        except (ValueError, IndexError):
            # One malformed sentence in a burst is normal at the moment a fix
            # is acquired or lost. Skip it; the next burst is 1 s away.
            continue
    return out


def plausible(lat: float | None, lon: float | None) -> bool:
    """Reject the two coordinates that mean 'no fix' rather than 'a place'.

    (0, 0) -- Null Island, in the Gulf of Guinea -- is what an uninitialised
    GNSS struct serialises to, and it will happily plot as a point 6000 km off
    the coast of Africa with a line drawn to it from the track. One bad point
    ruins the auto-zoom on every map panel for the whole session.
    """
    if lat is None or lon is None:
        return False
    if abs(lat) > 90.0 or abs(lon) > 180.0:
        return False
    return not (abs(lat) < 1e-7 and abs(lon) < 1e-7)


class GnssSource:
    """read() -> a dict of fields, or None when there is no usable fix."""

    name = "none"

    def read(self) -> dict | None:
        raise NotImplementedError


class ModemManagerGnss(GnssSource):
    """`mmcli --location-get`, parsed.

    Prefers the NMEA block over ModemManager's own decimal `latitude` /
    `longitude` keys, for the staleness reason in parse_nmea(): the NMEA burst
    is this second's answer, the decimal keys are a cache. The decimals are
    still used as a fallback for a Pi where only --location-enable-gps-raw was
    turned on, but then `fix` is unknown and the point is published with
    fix = -1 so that the ambiguity is visible in the data rather than hidden.
    """

    name = "modemmanager"

    # "any", never "0": ModemManager renumbers the modem every time it
    # re-enumerates (PWRKEY pulse, watchdog power-cycle, MM restart), so a
    # fixed index works on the bench and breaks after the first recovery.
    def __init__(self, modem: str = "any", timeout_s: float = 8.0):
        self.modem = str(modem)
        self.timeout_s = float(timeout_s)

    def _run(self) -> str:
        out = subprocess.run(
            ["mmcli", "-J", "-m", self.modem, "--location-get"],
            capture_output=True,
            text=True,
            timeout=self.timeout_s,
        )
        if out.returncode != 0:
            err = (out.stderr or "").strip().splitlines()
            raise RuntimeError(err[-1] if err else f"mmcli exit {out.returncode}")
        return out.stdout

    @staticmethod
    def _gps_block(doc) -> dict:
        """Find the 'gps' object without hard-coding ModemManager's nesting.

        The documented path is modem.location.gps, but that layout has moved
        between ModemManager releases and this has to survive an OS upgrade on
        a Pi nobody wants to re-debug at a track.
        """
        stack = [doc]
        while stack:
            node = stack.pop()
            if not isinstance(node, dict):
                continue
            gps = node.get("gps")
            if isinstance(gps, dict) and ("nmea" in gps or "latitude" in gps):
                return gps
            stack.extend(v for v in node.values() if isinstance(v, dict))
        return {}

    @staticmethod
    def _num(v) -> float | None:
        # ModemManager prints "--" for anything it does not have.
        if v in (None, "", "--"):
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    def read(self) -> dict | None:
        raw = self._run()
        sentences: list[str] = []
        gps: dict = {}
        try:
            gps = self._gps_block(json.loads(raw))
            nmea = gps.get("nmea")
            if isinstance(nmea, str):
                sentences = nmea.splitlines()
            elif isinstance(nmea, list):
                sentences = [str(x) for x in nmea]
        except (ValueError, TypeError):
            # Fall back to scraping NMEA out of the plain-text table. Every
            # field this class publishes comes from NMEA anyway, so a JSON
            # layout change costs the cached decimals and nothing else.
            for ln in raw.splitlines():
                # "        |    nmea: $GNGGA,..." -- the sentence is mid-line
                # in the table output, so anchor on the sentence, not the line.
                i = ln.find("$G")
                if i >= 0:
                    sentences.append(ln[i:].strip())

        fields = parse_nmea(sentences)

        if "lat" not in fields:
            lat = self._num(gps.get("latitude"))
            lon = self._num(gps.get("longitude"))
            if plausible(lat, lon):
                fields["lat"], fields["lon"] = lat, lon
                fields.setdefault("fix", -1)  # unknown, not "no fix"
                alt = self._num(gps.get("altitude"))
                if alt is not None:
                    fields.setdefault("alt_m", alt)

        if not fields.get("fix") or not plausible(fields.get("lat"), fields.get("lon")):
            # Still worth reporting satellites and HDOP while searching: it is
            # the difference between "no antenna" and "no sky yet".
            return {"_nofix": True, **{k: fields[k] for k in ("sats", "hdop", "fix") if k in fields}}
        return fields


class FakeGnss(GnssSource):
    """A synthetic lap, so the GPS chain can be proven indoors.

    Part 7.1: there is no fix inside a building. That matters more than it
    sounds, because "no points on the map" looks identical whether the cause is
    a disconnected GNSS antenna, a ModemManager permission, a missing Telegraf
    topic, a wrong Flux query or a Grafana panel pointed at the wrong bucket.
    This source removes the first two from the list: with source: fake, if the
    map is still empty the fault is downstream of the agent.

    The track is a figure-eight, deliberately. Nobody mistakes it for real
    data, and it exercises both turn directions and a full 0-360 of course.
    """

    name = "fake"

    def __init__(self, cfg: dict):
        # Default centre: Escola Politecnica da USP, Sao Paulo.
        self.lat0 = float(cfg.get("lat", -23.5577))
        self.lon0 = float(cfg.get("lon", -46.7312))
        self.size_m = float(cfg.get("size_m", 150.0))
        self.lap_s = float(cfg.get("lap_s", 90.0))
        self.t0 = time.monotonic()
        self._prev: tuple[float, float, float] | None = None

    def _xy(self, t: float) -> tuple[float, float]:
        # Lemniscate of Gerono: x = a*sin(u), y = a*sin(u)*cos(u)
        u = 2.0 * math.pi * (t / self.lap_s)
        return self.size_m * math.sin(u), self.size_m * math.sin(u) * math.cos(u)

    def read(self) -> dict | None:
        t = time.monotonic() - self.t0
        x, y = self._xy(t)
        # Metres -> degrees. 111320 m per degree of latitude is good to ~0.1%
        # anywhere, and longitude shrinks by cos(latitude).
        lat = self.lat0 + y / 111320.0
        lon = self.lon0 + x / (111320.0 * math.cos(math.radians(self.lat0)))

        if self._prev is None:
            # Seed one nominal second behind, so the very first sample already
            # has a sensible speed and course. Reporting 0 km/h instead puts a
            # spurious "the car was stopped" spike at the start of every bench
            # plot, which is exactly the kind of artefact people then go and
            # look for in the CAN data.
            self._prev = (t - 1.0, *self._xy(t - 1.0))

        pt, px, py = self._prev
        dt = max(t - pt, 1e-3)
        dx, dy = x - px, y - py
        speed_kmh = math.hypot(dx, dy) / dt * 3.6
        course = math.degrees(math.atan2(dx, dy)) % 360.0
        self._prev = (t, x, y)

        return {
            "lat": lat,
            "lon": lon,
            "alt_m": 760.0,
            "speed_kmh": speed_kmh,
            "course_deg": course,
            "sats": 9,
            "hdop": 0.9,
            "fix": 1,
        }


class UdpGnss(GnssSource):
    """Position handed in by a SEPARATE process on this Pi, over localhost UDP.

    This is the GPS half of the bench pair, and it exists because of one very
    specific problem: the car HAS a real GNSS module, but a module indoors
    never gets a fix. Bench-testing the whole chain therefore means faking
    position -- and the CAN bus is the wrong place to fake it, because on this
    car position does not ride on CAN at all (see the DBC header). So it comes
    in beside the bus rather than on it:

        tools/can_forge.py  -> vcan0        -> the agent's reader thread
        tools/gps_forge.py  -> this socket  -> the agent's gps thread

    Both are ordinary processes you start by hand, both can be stopped and
    restarted independently while the agent keeps running, and the agent's own
    code path -- queue, batcher, spool, backfill, line protocol -- is exactly
    the production one in both cases.

    Why a socket and not just `gps.source: fake`
    --------------------------------------------
    `fake` is still there and is still the fastest thing to reach for. What it
    cannot do is let anything OUTSIDE the agent decide where the car is: you
    cannot drive it from a track file, you cannot pause it, you cannot point
    two agents at one track, and you cannot swap in a real recorded lap. A
    datagram feed can do all four, and costs about forty lines.

    Why UDP and not a FIFO or a file
    --------------------------------
    A dead reader must never block the writer, and a dead writer must never
    block the agent. UDP on the loopback gives that for free and loses nothing
    at 1 Hz. It also means the generator can be killed with Ctrl-C mid-lap
    without leaving the agent wedged on a half-written line -- which a FIFO
    would happily do.

    BOUND TO 127.0.0.1 BY DEFAULT, DELIBERATELY. This accepts position from
    anything that can reach the port, with no authentication whatsoever. On
    the loopback that is fine. Do not move it to 0.0.0.0 to "test from the
    PC" -- on a tailnet that is an open invitation to write to the map.
    """

    name = "udp"

    # A payload is one JSON object: the same field names the other sources
    # produce, so nothing downstream can tell them apart.
    #   {"lat": -23.5577, "lon": -46.7312, "alt_m": 760.0,
    #    "speed_kmh": 34.9, "course_deg": 118.2, "sats": 9, "hdop": 0.9,
    #    "fix": 1}
    # t_unix is transport metadata, deliberately absent here: it is used for
    # the staleness check and must never reach InfluxDB as a field.
    _FLOATS = ("lat", "lon", "alt_m", "speed_kmh", "course_deg", "hdop")
    _INTS = ("sats", "fix")

    def __init__(self, cfg: dict):
        self.host = str(cfg.get("host", "127.0.0.1"))
        self.port = int(cfg.get("port", 5005))
        # How long a point stays usable. The generator sends at 1 Hz, so
        # anything older than a few seconds means it stopped -- and reporting
        # the last known point forever is the exact ModemManager caching bug
        # that Part 7.1 warns about. Go to no-fix instead: an empty map is a
        # true statement, a frozen car is not.
        #
        # AGE IS MEASURED FROM THE SENDER'S CLOCK (`t_unix` in the payload),
        # NOT FROM WHEN THE DATAGRAM ARRIVED. That distinction is the whole
        # correctness of this check, and it cost a bug to find: the kernel
        # buffers datagrams the agent has not read yet, so a generator sending
        # at 10 Hz into a reader polling at 1 Hz leaves a backlog. Judge by
        # arrival and that backlog reads as "fresh" for as long as it takes to
        # drain -- a generator killed with Ctrl-C keeps the map alive for
        # seconds afterwards, and every point it shows is stale. Same machine,
        # same clock, so the sender's timestamp is exact here.
        self.stale_s = float(cfg.get("stale_s", 5.0))
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((self.host, self.port))
        self.sock.setblocking(False)
        self._last: dict | None = None
        self._last_mono = 0.0
        self._bad = 0
        self._opened_mono = time.monotonic()
        self._warned_silent = False

    def read(self) -> dict | None:
        # Drain the socket and keep only the NEWEST datagram. If the agent is
        # polled at 1 Hz and the generator sends at 10, reading one per poll
        # would replay a queue that falls further behind every second -- the
        # car would lag its own position by a growing amount, which looks
        # exactly like a bad antenna.
        newest = None
        while True:
            try:
                newest = self.sock.recv(4096)
            except BlockingIOError:
                break
            except OSError:
                break

        if newest is not None:
            try:
                doc = json.loads(newest.decode("utf-8", "replace"))
                if not isinstance(doc, dict):
                    raise ValueError("payload is not a JSON object")
            except ValueError as exc:
                # Do not raise: a single corrupt datagram must not push the
                # gps thread into its exponential backoff and take the good
                # ones down with it. Count it and keep the last good point.
                self._bad += 1
                if self._bad in (1, 10, 100):
                    log.warning("gps udp: %d malformed datagram(s) (%s)",
                                self._bad, exc)
                doc = None
            if doc is not None:
                self._last = doc
                self._last_mono = time.monotonic()

        # Everything below this line is drain-order-independent: it asks how
        # old the point IS, never how recently it turned up.

        if self._last is None:
            # Nothing has EVER arrived. On this source that has exactly one
            # likely cause, so say it out loud once instead of leaving an
            # empty map to be diagnosed as a Grafana problem. A no-fix from
            # the modem is normal and says nothing; a no-fix from a loopback
            # socket means the other process is not running.
            if not self._warned_silent and time.monotonic() - self._opened_mono > 10.0:
                self._warned_silent = True
                log.warning("gps udp: nothing received on %s:%d after 10 s -- "
                            "is tools/gps_forge.py running?", self.host, self.port)
            return {"_nofix": True, "fix": 0, "sats": 0, "hdop": 0.0}

        stamped = self._last.get("t_unix")
        if stamped is not None:
            try:
                age = time.time() - float(stamped)
            except (TypeError, ValueError):
                age = time.monotonic() - self._last_mono
        else:
            # An unstamped sender (something hand-rolled with netcat, say).
            # Fall back to arrival time and accept the backlog caveat above.
            age = time.monotonic() - self._last_mono
        if age > self.stale_s:
            return {"_nofix": True, "fix": 0,
                    "sats": int(self._last.get("sats", 0) or 0),
                    "hdop": float(self._last.get("hdop", 0.0) or 0.0)}

        out: dict = {}
        for key in self._FLOATS:
            if self._last.get(key) is not None:
                try:
                    out[key] = float(self._last[key])
                except (TypeError, ValueError):
                    pass
        for key in self._INTS:
            if self._last.get(key) is not None:
                try:
                    out[key] = int(self._last[key])
                except (TypeError, ValueError):
                    pass

        if not out.get("fix") or not plausible(out.get("lat"), out.get("lon")):
            return {"_nofix": True, **{k: out[k] for k in ("sats", "hdop", "fix")
                                       if k in out}}
        return out


def _wrap180(a: float) -> float:
    """Smallest signed difference between two headings, in (-180, 180]."""
    return (a + 180.0) % 360.0 - 180.0


class LapTimer:
    """Counts laps from GPS fixes and finds the start/finish line BY ITSELF.

    There is no track defined in advance and the session may start far from the
    line (a distant paddock). So the line is not where the car begins: it is the
    first place the car comes back to. The car leaves the paddock, joins the
    circuit, runs a lap, and the first time it passes through a point it was at
    before -- far enough along the road to be a lap, going the same way -- that
    point is the line. After that it is an ordinary gate: a segment across the
    track, crossed in the right direction, one lap per crossing.

    Why heading matters: a figure-eight crosses itself, and an out-and-back road
    revisits every point the other way round. Both pass within a few metres of
    an earlier position, and a distance test alone would call them laps.

    Precision is what 1 Hz GPS gives, about +-1 s on a lap time: the crossing
    instant is interpolated between two fixes, but the fixes themselves are read
    once a second with the agent's clock. That was judged enough (2026-10-11).
    The first lap found this way starts wherever the car joined the circuit, so
    the dashboard hides lap 1 by default.

    It does no I/O, takes the time as an argument and never raises: it is fed by
    the GPS thread and must not be able to stop it (design rule 2 one level down).

    A fixed gate can be given instead of discovering one:
        gate: {lat: ..., lon: ..., heading_deg: ...}   # heading of travel, from north
    """

    M_PER_DEG = 111320.0

    def __init__(self, cfg: dict | None = None):
        cfg = cfg or {}
        self.enabled = bool(cfg.get("enabled", True))
        self.radius_m = float(cfg.get("radius_m", 25.0))            # "back at the same place"
        self.min_loop_m = float(cfg.get("min_loop_m", 150.0))       # road driven before it can be a lap
        self.min_lap_s = float(cfg.get("min_lap_s", 30.0))          # also the debounce at the line
        self.heading_tol = float(cfg.get("heading_tol_deg", 45.0))
        self.half_width_m = float(cfg.get("gate_half_width_m", 30.0))
        self.min_speed_kmh = float(cfg.get("min_speed_kmh", 3.0))   # a parked car jitters
        self.min_sats = int(cfg.get("min_sats", 4))
        self.max_hdop = float(cfg.get("max_hdop", 6.0))
        self.max_gap_s = float(cfg.get("max_gap_s", 10.0))          # a longer hole is not interpolated
        self.window_s = float(cfg.get("search_window_s", 1800.0))   # forget the trail after this
        self.lat0 = self.lon0 = None
        self.gate: tuple[float, float, float, float] | None = None  # (cx, cy, hx, hy), metres
        self.trail: list[tuple[float, float, float, float, float]] = []  # t, x, y, heading, along
        self.prev: tuple[float, float, float] | None = None
        self.lap = 0
        self.last_cross_t: float | None = None
        self.best: float | None = None
        self._fixed = cfg.get("gate")
        if self.enabled and isinstance(self._fixed, dict):
            try:
                self.lat0, self.lon0 = float(self._fixed["lat"]), float(self._fixed["lon"])
                h = math.radians(float(self._fixed["heading_deg"]))
                self.gate = (0.0, 0.0, math.sin(h), math.cos(h))
            except (KeyError, TypeError, ValueError):
                self.gate = None
                self.lat0 = self.lon0 = None

    # -- geometry ----------------------------------------------------------

    def _xy(self, lat: float, lon: float) -> tuple[float, float]:
        return ((lon - self.lon0) * self.M_PER_DEG * math.cos(math.radians(self.lat0)),
                (lat - self.lat0) * self.M_PER_DEG)

    def _latlon(self, x: float, y: float) -> tuple[float, float]:
        return (self.lat0 + y / self.M_PER_DEG,
                self.lon0 + x / (self.M_PER_DEG * math.cos(math.radians(self.lat0))))

    def _crossing(self, a: tuple[float, float, float], b: tuple[float, float, float]):
        """Time at which the segment a->b crosses the gate going the right way, or None."""
        cx, cy, hx, hy = self.gate
        s0 = (a[1] - cx) * hx + (a[2] - cy) * hy
        s1 = (b[1] - cx) * hx + (b[2] - cy) * hy
        if not (s0 < 0.0 <= s1):                  # must go from behind the line to ahead of it
            return None
        frac = (0.0 - s0) / (s1 - s0)
        lat0 = (a[1] - cx) * -hy + (a[2] - cy) * hx
        lat1 = (b[1] - cx) * -hy + (b[2] - cy) * hx
        if abs(lat0 + frac * (lat1 - lat0)) > self.half_width_m:   # beside the gate, not through it
            return None
        seg = math.degrees(math.atan2(b[1] - a[1], b[2] - a[2]))
        if abs(_wrap180(seg - math.degrees(math.atan2(hx, hy)))) > self.heading_tol:
            return None
        return a[0] + frac * (b[0] - a[0])

    # -- the stream --------------------------------------------------------

    def update(self, t: float, lat: float, lon: float, speed_kmh: float | None = None,
               course_deg: float | None = None, sats: int | None = None,
               hdop: float | None = None, fix: int | None = 1) -> list[dict]:
        """Feed one fix. Returns the lap events it completed (usually none)."""
        if not self.enabled:
            return []
        try:
            if fix is not None and int(fix) == 0:
                return []
            if sats is not None and sats < self.min_sats:
                return []
            if hdop is not None and hdop > self.max_hdop > 0 and hdop > 0:
                return []
            return self._update(float(t), float(lat), float(lon), speed_kmh, course_deg)
        except Exception as exc:  # noqa: BLE001 - never take the GPS thread down
            log.warning("lap timer error (%s); ignoring this fix", exc)
            return []

    def _update(self, t, lat, lon, speed_kmh, course_deg) -> list[dict]:
        if self.lat0 is None:
            self.lat0, self.lon0 = lat, lon
        x, y = self._xy(lat, lon)
        cur = (t, x, y)
        prev, self.prev = self.prev, cur
        if prev is None or t <= prev[0]:
            return []
        dt = t - prev[0]
        step = math.hypot(x - prev[1], y - prev[2])
        events: list[dict] = []
        if self.gate is not None:
            if dt <= self.max_gap_s:
                ev = self._cross(prev, cur)
                if ev:
                    events.append(ev)
            return events
        # -- still looking for the line --
        speed_ms = (speed_kmh / 3.6) if speed_kmh is not None else step / dt
        if speed_ms * 3.6 < self.min_speed_kmh or step < 0.5:
            return events
        if course_deg is not None:
            heading = float(course_deg) % 360.0
        else:
            heading = math.degrees(math.atan2(x - prev[1], y - prev[2])) % 360.0
        along = (self.trail[-1][4] + step) if self.trail else 0.0
        self.trail.append((t, x, y, heading, along))
        while self.trail and self.trail[0][0] < t - self.window_s:
            self.trail.pop(0)
        i = self._closure()
        if i is not None:
            events += self._arm(i, prev, cur)
        return events

    def _closure(self) -> int | None:
        """Index of the earlier fix this one has come back to, if any."""
        tj, xj, yj, hj, aj = self.trail[-1]
        best, best_d = None, self.radius_m
        for i in range(len(self.trail) - 1):
            ti, xi, yi, hi, ai = self.trail[i]
            if aj - ai < self.min_loop_m or tj - ti < self.min_lap_s:
                continue
            d = math.hypot(xj - xi, yj - yi)
            if d <= best_d and abs(_wrap180(hj - hi)) <= self.heading_tol:
                best, best_d = i, d
        return best

    def _arm(self, i: int, prev, cur) -> list[dict]:
        ti, xi, yi, hi, _ = self.trail[i]
        tj, xj, yj, hj, _ = self.trail[-1]
        # The line goes through the middle of the two passes, along their mean heading.
        hx = math.sin(math.radians(hi)) + math.sin(math.radians(hj))
        hy = math.cos(math.radians(hi)) + math.cos(math.radians(hj))
        n = math.hypot(hx, hy) or 1.0
        self.gate = ((xi + xj) / 2.0, (yi + yj) / 2.0, hx / n, hy / n)
        # When did the FIRST pass cross it? Look at the segments around fix i.
        t_start = ti
        for k in range(max(1, i - 2), min(len(self.trail), i + 3)):
            a, b = self.trail[k - 1], self.trail[k]
            tc = self._crossing((a[0], a[1], a[2]), (b[0], b[1], b[2]))
            if tc is not None:
                t_start = tc
                break
        self.trail = []
        self.last_cross_t = t_start
        events = [self._event(t_start, start=True)]
        # The car is already within `radius_m` of the line and may be past it. If it
        # crossed between the last two fixes the usual test finds it; if it went
        # through earlier than that, work the instant back from its speed along
        # the heading, or this lap would silently be merged into the next one.
        ev = self._cross(prev, cur)
        if ev is None:
            sp, sc = self._side(prev), self._side(cur)
            rate = (sc - sp) / (cur[0] - prev[0])
            if sc >= 0.0 and rate > 1.0:
                ev = self._lap_at(cur[0] - sc / rate)
        if ev:
            events.append(ev)
        return events

    def _side(self, p) -> float:
        cx, cy, hx, hy = self.gate
        return (p[1] - cx) * hx + (p[2] - cy) * hy

    def _cross(self, prev, cur) -> dict | None:
        tc = self._crossing(prev, cur)
        return None if tc is None else self._lap_at(tc)

    def _lap_at(self, tc: float) -> dict | None:
        if self.last_cross_t is None:           # a fixed gate: this crossing only starts the clock
            self.last_cross_t = tc
            return self._event(tc, start=True)
        if tc - self.last_cross_t < self.min_lap_s:   # noise at the line, or a pit-lane pass
            return None
        lap_time = tc - self.last_cross_t
        self.last_cross_t = tc
        self.lap += 1
        prior_best = self.best
        self.best = lap_time if prior_best is None else min(prior_best, lap_time)
        return self._event(tc, lap_time=lap_time,
                           delta=0.0 if prior_best is None else lap_time - prior_best)

    def _event(self, t: float, start: bool = False, lap_time: float | None = None,
               delta: float = 0.0) -> dict:
        cx, cy, hx, hy = self.gate
        glat, glon = self._latlon(cx, cy)
        fields: dict = {"lap": int(self.lap), "gate_lat": float(glat), "gate_lon": float(glon),
                        "gate_heading_deg": float(math.degrees(math.atan2(hx, hy)) % 360.0)}
        if not start:
            fields["lap_time_s"] = float(lap_time)
            fields["lap_best_s"] = float(self.best)
            fields["lap_delta_best_s"] = float(delta)
        return {"t_s": t, "fields": fields, "start": start}


class GpsReader(threading.Thread):
    """Poll a GnssSource and feed the same queue the CAN reader feeds.

    Putting GPS through the existing queue -> batcher -> line protocol -> spool
    -> MQTT path, rather than giving it a publisher of its own, is the whole
    design. It inherits store-and-forward, backfill at original timestamps, the
    car and session tags and the 200 ms batching for free, and the server end
    needs no change at all: Telegraf is already subscribed to .../telemetry and
    parses line protocol, so a GPS measurement appears in InfluxDB the first
    time one is published.

    This thread never takes the agent down. A missing mmcli, a modem that has
    not enumerated yet and a Pi with no sky all mean the same thing here: no
    position, keep recording CAN. baja-modem.service is allowed up to 300 s on
    a first boot and nothing waits for it (see its unit file), so patience with
    a quiet log is a requirement, not politeness.
    """

    MAX_BACKOFF_S = 30.0

    def __init__(self, cfg: dict, out: queue.Queue, stop: threading.Event):
        super().__init__(name="gps", daemon=True)
        self.cfg = cfg
        self.out = out
        self.stop = stop
        self.measurement = cfg.get("measurement", "GPS")
        hz = float(cfg.get("rate_hz", 1.0))
        self.interval = 1.0 / hz if hz > 0 else 1.0

        source = str(cfg.get("source", "modemmanager")).lower()
        if source in ("fake", "sim", "simulated"):
            self.source: GnssSource = FakeGnss(cfg.get("fake", {}) or {})
        elif source in ("modemmanager", "mm", "mmcli"):
            self.source = ModemManagerGnss(
                cfg.get("modem", "any"), float(cfg.get("timeout_s", 8.0))
            )
        elif source in ("udp", "socket", "forge"):
            self.source = UdpGnss(cfg.get("udp", {}) or {})
        else:
            raise ValueError(
                f"gps.source: {source!r} is not one of modemmanager, fake, udp"
            )

        self.seq = 0
        self.points = 0
        self.errors = 0
        self.fix = 0
        self.sats = 0
        self.hdop = 0.0
        self.last_fix_mono = 0.0
        self._had_fix = False
        self._backoff = 0.0
        self._logged_error = ""
        self._started_mono = time.monotonic()
        laps_cfg = cfg.get("laps", {}) or {}
        self.laps = LapTimer(laps_cfg)
        self.lap_measurement = laps_cfg.get("measurement", "LAP")
        self.lap_events = 0
        self.lap_seq = 0

    def run(self) -> None:
        log.info("GPS source: %s, %.3g Hz -> measurement %s",
                 self.source.name, 1.0 / self.interval, self.measurement)
        while not self.stop.wait(self.interval + self._backoff):
            try:
                fields = self.source.read()
                self._backoff = 0.0
                self._logged_error = ""
            except Exception as exc:  # noqa: BLE001
                self.errors += 1
                msg = str(exc)
                # Log each DISTINCT failure once. On a cold boot this thread
                # can lose to baja-modem.service for minutes, and a line per
                # second would bury the journal in the one situation where
                # somebody is reading it.
                if msg != self._logged_error:
                    log.warning("GPS read failed (%s); backing off", msg)
                    self._logged_error = msg
                self._backoff = min(
                    self.MAX_BACKOFF_S, (self._backoff * 2) if self._backoff else 2.0
                )
                continue

            if not fields:
                continue

            if fields.pop("_nofix", False):
                self.fix = int(fields.get("fix", 0) or 0)
                self.sats = int(fields.get("sats", 0) or 0)
                self.hdop = float(fields.get("hdop", 0.0) or 0.0)
                if self._had_fix:
                    log.warning("GNSS fix LOST (sats=%d)", self.sats)
                    self._had_fix = False
                continue

            if not self._had_fix:
                log.info(
                    "GNSS fix acquired after %.0f s (sats=%s hdop=%s)",
                    time.monotonic() - self._started_mono,
                    fields.get("sats", "?"), fields.get("hdop", "?"),
                )
                self._had_fix = True

            self.fix = int(fields.get("fix", 1) or 1)
            self.sats = int(fields.get("sats", 0) or 0)
            self.hdop = float(fields.get("hdop", 0.0) or 0.0)
            self.last_fix_mono = time.monotonic()
            self.points += 1
            self.seq += 1

            # Field TYPES must be identical on every write. InfluxDB rejects a
            # point whose field changed from float to int (or back) for the
            # rest of the shard's life, and the error surfaces in Telegraf's
            # log rather than anywhere the car can see -- so coerce here, once,
            # instead of trusting whatever the parse produced.
            payload = {
                "lat": float(fields["lat"]),
                "lon": float(fields["lon"]),
                "fix": int(self.fix),
                "sats": int(self.sats),
                "hdop": float(self.hdop),
            }
            for key in ("alt_m", "speed_kmh", "course_deg"):
                if fields.get(key) is not None:
                    payload[key] = float(fields[key])

            sample = Sample(self.measurement, payload, time.time_ns(), self.seq)
            try:
                self.out.put_nowait(sample)
            except queue.Full:
                # A GPS point is worth more than an IMU sample, but the queue
                # has no priority and inventing one for 1 Hz of data is not
                # worth the complexity. Count it; health reports it.
                self.errors += 1

            for ev in self.laps.update(sample.ts_ns / 1e9, payload["lat"], payload["lon"],
                                       payload.get("speed_kmh"), payload.get("course_deg"),
                                       self.sats, self.hdop, self.fix):
                self._put_lap(ev)

    def _put_lap(self, ev: dict) -> None:
        """A lap event is a point like any other: the same queue, spool and tags.

        Its timestamp is the interpolated instant the car crossed the line, not
        the time it was noticed, so a backfilled or re-ordered lap still lands
        where it happened.
        """
        self.lap_events += 1
        self.lap_seq += 1
        if not ev["start"]:
            log.info("LAP %d: %.2f s (best %.2f s, %+.2f s)", ev["fields"]["lap"],
                     ev["fields"]["lap_time_s"], ev["fields"]["lap_best_s"],
                     ev["fields"]["lap_delta_best_s"])
        else:
            log.info("lap line set at %.6f, %.6f, heading %.0f deg",
                     ev["fields"]["gate_lat"], ev["fields"]["gate_lon"],
                     ev["fields"]["gate_heading_deg"])
        try:
            self.out.put_nowait(Sample(self.lap_measurement, ev["fields"],
                                       int(ev["t_s"] * 1e9), self.lap_seq))
        except queue.Full:
            self.errors += 1

    def stats(self) -> dict:
        age = (time.monotonic() - self.last_fix_mono) if self.last_fix_mono else -1.0
        return {
            "gps_fix": int(self.fix),
            "gps_sats": int(self.sats),
            "gps_hdop": float(self.hdop),
            "gps_points": int(self.points),
            "gps_errors": int(self.errors),
            "gps_fix_age_s": float(age),
            "gps_laps": int(self.laps.lap),
        }


# --------------------------------------------------------------------------
# Batcher
# --------------------------------------------------------------------------


class Batcher(threading.Thread):
    def __init__(self, cfg, q: queue.Queue, pub: Publisher, car_id: str,
                 stop: threading.Event, reader: Reader, spool: Spool,
                 tags: dict | None = None):
        super().__init__(name="batcher", daemon=True)
        self.cfg = cfg
        self.q = q
        self.pub = pub
        self.car_id = car_id
        # Tags stamped on every point. `car` always; `session` when enabled,
        # so a query can say "this run" instead of "guess the time range".
        self.tags = dict(tags or {"car": car_id})
        self.stop = stop
        self.reader = reader
        self.spool = spool
        self.interval = float(cfg.get("interval_s", 0.2))
        self.max_points = int(cfg.get("max_points", 500))
        self.sent = 0
        self.spooled = 0

    def run(self) -> None:
        buf: list[str] = []
        deadline = time.monotonic() + self.interval
        while not self.stop.is_set():
            timeout = max(0.0, deadline - time.monotonic())
            try:
                s = self.q.get(timeout=timeout)
                buf.append(
                    line(s.measurement, self.tags, dict(s.fields, seq=s.seq), s.ts_ns)
                )
            except queue.Empty:
                pass
            if time.monotonic() >= deadline or len(buf) >= self.max_points:
                if buf:
                    payload = "\n".join(buf).encode()
                    # QoS 1, not 0. A 4G link that dies does not close the socket:
                    # paho only notices at the keepalive (30 s -> ~45 s), and until
                    # then publish() returns SUCCESS because the batch reached the
                    # socket buffer. At QoS 0 those batches were counted as sent and
                    # lost -- TST-608 (2026-12-02) lost 3 windows of 42-54 s out of a
                    # 5 min outage. At QoS 1 paho keeps each batch until the broker's
                    # PUBACK and, with clean_session=False, resends the unacked ones
                    # on reconnect. Its queue is bounded by max_queued_messages_set;
                    # past that publish() fails and the batch goes to the spool.
                    if self.pub.send("telemetry", payload, qos=1):
                        self.sent += len(buf)
                    else:
                        self.spooled += len(buf)
                    buf = []
                deadline = time.monotonic() + self.interval

    def stats(self) -> dict:
        n, nbytes = self.spool.depth()
        return {
            "points_sent": self.sent,
            "points_spooled": self.spooled,
            "queue_dropped": self.reader.dropped,
            "spool_files": n,
            "spool_bytes": nbytes,
        }


# --------------------------------------------------------------------------
# Health / modem signal reporter
# --------------------------------------------------------------------------


class Health(threading.Thread):
    def __init__(self, pub: Publisher, batcher: Batcher, car_id: str,
                 stop: threading.Event, interval: float = 10.0,
                 tags: dict | None = None, gps: "GpsReader | None" = None,
                 archive: "SessionArchive | None" = None):
        super().__init__(name="health", daemon=True)
        self.pub = pub
        self.batcher = batcher
        # Reporting the archive's counters is what makes "is the backup on the
        # card actually being written?" answerable from the paddock.
        self.archive = archive
        # Optional: absent on a bench agent with gps.enabled false. Reporting
        # fix, satellite count and HDOP in the health record is what makes
        # "is the GPS working?" answerable from the paddock without waiting to
        # see whether points appear on a map.
        self.gps = gps
        self.car_id = car_id
        self.tags = dict(tags or {"car": car_id})
        self.stop = stop
        self.interval = interval
        # time.monotonic() is relative to system boot, not to us.
        self.started = time.monotonic()

    @staticmethod
    def _cpu_temp() -> float | None:
        try:
            return int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000.0
        except (OSError, ValueError):
            return None

    @staticmethod
    def _throttled() -> str | None:
        try:
            out = subprocess.run(
                ["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=5
            )
            return out.stdout.strip().split("=")[-1] if out.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            return None

    @staticmethod
    def _signal() -> dict:
        """Parse `mmcli -m any --signal-get` into numeric fields."""
        fields = {}
        try:
            out = subprocess.run(
                ["mmcli", "-m", "any", "--signal-get"],
                capture_output=True, text=True, timeout=8,
            )
            if out.returncode != 0:
                return fields
            for raw in out.stdout.splitlines():
                if ":" not in raw:
                    continue
                key, _, val = raw.partition(":")
                key = key.strip(" |'").lower().replace(" ", "_")
                val = val.strip().split()[0] if val.strip() else ""
                if key in {"rssi", "rsrp", "rsrq", "snr", "sinr", "ecio", "rscp"}:
                    try:
                        fields[key] = float(val)
                    except ValueError:
                        pass
        except (OSError, subprocess.SubprocessError):
            pass
        return fields

    def run(self) -> None:
        while not self.stop.wait(self.interval):
            # Counters stay ints (line protocol `i` suffix). Mixing int and
            # float for the same field name makes InfluxDB reject the write
            # with a field-type conflict, and it is a nightmare to debug.
            f: dict = {"uptime_s": time.monotonic() - self.started}
            f.update(self.batcher.stats())
            t = self._cpu_temp()
            if t is not None:
                f["cpu_temp_c"] = t
            th = self._throttled()
            if th:
                f["throttled"] = th
            f.update(self._signal())
            if self.gps is not None:
                f.update(self.gps.stats())
            if self.archive is not None and self.archive.enabled:
                f.update(self.archive.stats())
            try:
                st = os.statvfs("/data")
                f["disk_free_mb"] = (st.f_bavail * st.f_frsize) / 1e6
            except OSError:
                pass
            payload = line("health", self.tags, f, time.time_ns()).encode()
            # Health is small and high-value: QoS 1, and never spooled at
            # the expense of telemetry.
            self.pub.send("status", payload, qos=1)


# --------------------------------------------------------------------------
# Session id
# --------------------------------------------------------------------------


def make_session_id(setting) -> str | None:
    """Resolve the `session:` config key into a tag value (or None for off).

    `auto` -> "<UTC timestamp>-<4 random chars>". The random suffix is not
    decoration: this board has no RTC and gets its clock from chrony over 4G,
    so an agent that starts before the first sync can stamp a wrong -- and
    therefore colliding -- timestamp. The suffix keeps two runs distinct even
    when the clock lies about both.
    """
    if setting in (None, False, "off", "none", ""):
        return None
    if setting == "auto" or setting is True:
        suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=4))
        return f"{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}-{suffix}"
    return str(setting)


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(threadName)-8s %(message)s",
    )
    cfg_path = sys.argv[1] if len(sys.argv) > 1 else "/etc/baja-agent.yaml"
    cfg = yaml.safe_load(Path(cfg_path).read_text())

    car_id = cfg["car_id"]
    stop = threading.Event()

    tags = {"car": car_id}
    session = make_session_id(cfg.get("session", "auto"))
    if session:
        tags["session"] = session

    spool = Spool(cfg["spool"]["dir"], int(cfg["spool"]["max_bytes"]))
    pub = Publisher(cfg["mqtt"], car_id, spool)
    q: queue.Queue = queue.Queue(maxsize=int(cfg["batch"].get("queue_size", 20000)))

    reader = Reader(cfg["can"], q, stop)

    # GPS is optional and must never be able to stop the agent starting: a
    # misconfigured `gps:` block on a car at a track has to cost the map, not
    # the whole dataset. Design rule 2 applied one level down.
    gps = None
    gps_cfg = cfg.get("gps") or {}
    if gps_cfg.get("enabled"):
        try:
            gps = GpsReader(gps_cfg, q, stop)
        except Exception as exc:  # noqa: BLE001
            log.error("GPS disabled - bad gps: config (%s)", exc)

    # The on-card copy of everything published. Like GPS, it must never be able
    # to stop the agent starting: a bad `archive:` block costs the backup, not
    # the live stream. On by default; `archive: {enabled: false}` turns it off.
    archive = None
    arch_cfg = cfg.get("archive") or {}
    if arch_cfg.get("enabled", True):
        try:
            archive = SessionArchive(arch_cfg, car_id, session, archive_meta(cfg, cfg_path))
            pub.archive = archive
        except Exception as exc:  # noqa: BLE001
            log.error("session archive disabled - bad archive: config (%s)", exc)

    batcher = Batcher(cfg["batch"], q, pub, car_id, stop, reader, spool, tags)
    health = Health(pub, batcher, car_id, stop,
                    float(cfg.get("health_interval_s", 10)), tags, gps, archive)
    drainer = threading.Thread(target=pub.drain_loop, name="drainer", daemon=True)

    def shutdown(signum, frame):  # noqa: ARG001
        log.info("signal %s - shutting down", signum)
        stop.set()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    if archive is not None:
        archive.start()  # before anything can publish, so the first batch is kept
    pub.start()
    reader.start()
    if gps is not None:
        gps.start()
    batcher.start()
    health.start()
    drainer.start()
    log.info("agent up: car=%s iface=%s session=%s gps=%s archive=%s", car_id,
             cfg["can"]["interface"], session or "(off)",
             gps.source.name if gps is not None else "off",
             archive.dir if archive is not None and archive.enabled else "off")

    while not stop.is_set():
        time.sleep(0.5)

    pub.stop()
    if archive is not None:
        archive.stop()  # drain the queue, seal the segment, mark the session clean
    log.info("stopped; final stats: %s", {**batcher.stats(),
                                          **(archive.stats() if archive else {})})
    return 0


if __name__ == "__main__":
    sys.exit(main())
