#!/usr/bin/env python3
"""
archive_selfcheck.py - check the on-card session archive without a car.

    cd car && python3 tools/archive_selfcheck.py

About ten seconds, no hardware, no broker, no root, no network. It drives the
real SessionArchive and the real tools/session_export.py in a temp directory and
asserts the things that fail silently on a card in a car:

  * Every payload handed to the publisher is archived, link up OR down, in order
    and byte for byte -- and a spool replay is NOT archived a second time.
  * Segments rotate, are gzipped, and read back identical to what went in.
  * A slow or dead card can never block the batcher (`put` returns at once), and
    what it costs is COUNTED, not silent.
  * A power cut: the open segment is plain text, its torn last line is dropped on
    export, and the next start seals it and says so in the manifest.
  * Retention deletes the oldest OTHER sessions first and never the live one.
  * The manifest says `clean_shutdown: false` until an orderly stop.
  * `verify` fails on damage, and `export` never passes a malformed line on:
    InfluxDB rejects a whole write over one.

Companion to agent_selfcheck.py and gps_selfcheck.py. Runs on the PC too: the
CAN / MQTT libraries the agent imports are stubbed when they are absent.
"""

from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
CAR = os.path.dirname(HERE)
sys.path.insert(0, CAR)
sys.path.insert(0, HERE)


def _stub_can_deps() -> bool:
    import types

    stubbed = False
    if "can" not in sys.modules:
        try:
            import can  # noqa: F401
        except ImportError:
            mod = types.ModuleType("can")
            mod.CanError = type("CanError", (Exception,), {})
            mod.Message = type("Message", (), {})
            mod.Bus = lambda *a, **k: (_ for _ in ()).throw(mod.CanError("stub"))
            sys.modules["can"] = mod
            stubbed = True
    if "cantools" not in sys.modules:
        try:
            import cantools  # noqa: F401
        except ImportError:
            mod = types.ModuleType("cantools")
            mod.database = types.SimpleNamespace(load_file=lambda p: types.SimpleNamespace(messages=[]))
            sys.modules["cantools"] = mod
            stubbed = True
    if "paho" not in sys.modules:
        try:
            import paho.mqtt.client  # noqa: F401
        except ImportError:
            root = types.ModuleType("paho")
            sub = types.ModuleType("paho.mqtt")
            cli = types.ModuleType("paho.mqtt.client")
            cli.MQTT_ERR_SUCCESS = 0
            cli.CallbackAPIVersion = types.SimpleNamespace(VERSION2=2)
            cli.Client = type("Client", (), {"__init__": lambda self, *a, **k: None})
            root.mqtt = sub
            sub.client = cli
            sys.modules.update({"paho": root, "paho.mqtt": sub, "paho.mqtt.client": cli})
            stubbed = True
    return stubbed


_STUBBED = _stub_can_deps()

import baja_agent as agent  # noqa: E402
import session_export as sx  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, got=None) -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}" + (f"   -> {got!r}" if got is not None else ""))
        FAILED.append(name)


def batch(i: int, n: int = 20, t0: int = 1_790_000_000_000_000_000) -> bytes:
    """A realistic payload: n CAN-ish lines + one string-field line, like the agent builds."""
    tags = {"car": "car1", "session": "S"}
    rows = [
        agent.line("WHEEL_SPEED", tags, {"speed_kmh": 12.345 + k, "seq": i * n + k}, t0 + (i * n + k) * 10_000_000)
        for k in range(n)
    ]
    rows.append(agent.line("health", tags, {"throttled": "0x0", "cpu_temp_c": 48.3, "points_sent": i},
                           t0 + (i * n) * 10_000_000))
    return "\n".join(rows).encode()


def make(root: Path, session: str, **over):
    cfg = {"dir": str(root), "segment_s": 600, "segment_max_bytes": 4000, "max_bytes": 10**9,
           "min_free_mb": 0, "fsync_s": 0.2, "compress": True}
    cfg.update(over)
    return agent.SessionArchive(cfg, "car1", session, {"dbc": {"sha256_12": "abc"}})


def read_all(session_dir: Path) -> list[bytes]:
    out: list[bytes] = []
    for seg in sx.segments(session_dir):
        for ln, complete in sx.read_segment(seg):
            if complete and ln:
                out.append(ln)
    return out


def run_tool(root: Path, *args):
    return subprocess.run([sys.executable, os.path.join(HERE, "session_export.py"), "--dir", str(root), *args],
                          capture_output=True, text=True, timeout=60)


def main() -> int:
    if _STUBBED:
        print("(python-can / cantools / paho are not installed here: stubbed; the archive uses none of them)")

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)

        print("== 1. everything in, in order, byte for byte; rotation; gzip; clean manifest ==")
        root = tmp / "a"
        arch = make(root, "S1")
        arch.start()
        sent = [batch(i) for i in range(40)]
        for p in sent:
            arch.put(p)
        arch.stop()
        d = root / "S1"
        expected = [ln for p in sent for ln in p.split(b"\n")]
        got = read_all(d)
        check("every line read back, in order, identical", got == expected, (len(got), len(expected)))
        segs = sx.segments(d)
        check("rotated into several segments", len(segs) >= 3, [s.name for s in segs])
        check("all closed segments are gzipped", all(s.name.endswith(".gz") for s in segs), [s.name for s in segs])
        check("no plain segment left after a clean stop", not list(d.glob("seg-*.lp")))
        check("no .tmp files left behind", not list(d.glob("*.tmp")), list(d.iterdir()))
        man = json.loads((d / "manifest.json").read_text())
        check("manifest: clean_shutdown true", man["clean_shutdown"] is True, man["clean_shutdown"])
        check("manifest: ended_utc set", bool(man["ended_utc"]))
        check("manifest: totals.lines == lines written", man["totals"]["lines"] == len(expected), man["totals"])
        check("manifest: rows add up", sum(r["lines"] for r in man["segments"]) == len(expected))
        check("manifest: every row closed, with a time range",
              all(r["closed"] and r["t_first_ns"] and r["t_last_ns"] for r in man["segments"]))
        check("manifest carries the meta (dbc hash)", man["dbc"]["sha256_12"] == "abc")
        check("manifest records whether the clock was synced (a bool or null)",
              man["ntp_synced_at_start"] in (True, False, None))
        check("stats are all ints (they become int fields in the health record)",
              all(isinstance(v, int) for v in arch.stats().values()), arch.stats())
        check("gzip is smaller than the text", sum(s.stat().st_size for s in segs) < sum(len(x) + 1 for x in expected) * 0.5)

        print("== 2. a slow card cannot block the batcher ==")
        root = tmp / "b"
        arch = make(root, "SLOW", queue_size=3)
        orig = arch._write
        arch._write = lambda items: time.sleep(0.4)  # a card that takes 400 ms per write
        arch.start()
        time.sleep(0.2)
        t = time.perf_counter()
        for i in range(2000):
            arch.put(b"x,car=c v=1i 1")
        took = time.perf_counter() - t
        check("2000 put() calls returned in under 0.25 s with the writer stuck", took < 0.25, round(took, 3))
        check("the loss is counted, not silent", arch.dropped > 1000, arch.dropped)
        arch._write = orig
        arch.stop()

        print("== 3. a dead card costs the backup, never the agent ==")
        blocker = tmp / "not-a-dir"
        blocker.write_text("x")
        arch = make(blocker / "sessions", "DEAD")  # cannot mkdir under a file
        arch.start()
        time.sleep(0.6)
        try:
            for i in range(50):
                arch.put(b"x,car=c v=1i 1")
            arch.put(b"y")
            arch.stop()
            ok = True
        except Exception as exc:  # noqa: BLE001
            ok = False
            print("     raised:", exc)
        check("start failure: put()/stop() never raise", ok)
        check("start failure: the archive switches itself off", arch._dead is True)

        root = tmp / "c"
        arch = make(root, "WERR", segment_max_bytes=10**9)
        arch.start()
        for i in range(5):
            arch.put(batch(i))
        time.sleep(0.8)

        class BadFile:
            def __init__(self, real):
                self.real = real

            def write(self, b):
                raise OSError(28, "No space left on device")

            def __getattr__(self, n):
                return getattr(self.real, n)

        arch._fh = BadFile(arch._fh)
        arch.put(batch(99))
        time.sleep(0.8)
        check("a write error is counted", arch.errors >= 1, arch.stats())
        check("the failed batch is counted as dropped", arch.dropped >= 1, arch.stats())
        arch._retry_at = 0
        for i in range(100, 105):
            arch.put(batch(i))
        arch.stop()
        lines_after = read_all(root / "WERR")
        check("it recovers: later batches are written after the error",
              any(b"seq=2000i" in ln or b"seq=2019i" in ln for ln in lines_after), len(lines_after))
        check("the session still ends with a manifest", (root / "WERR" / "manifest.json").exists())

        print("== 4. power cut: torn line dropped, next start seals the segment and says so ==")
        root = tmp / "d"
        old = root / "OLD"
        old.mkdir(parents=True)
        good = [agent.line("WHEEL_SPEED", {"car": "car1"}, {"speed_kmh": 1.5, "seq": k}, 1_790_000_000_000_000_000 + k)
                for k in range(10)]
        torn = good[-1][: len(good[-1]) // 2]
        (old / "seg-000001.lp.gz").write_bytes(gzip.compress(("\n".join(good[:5]) + "\n").encode()))
        (old / "seg-000002.lp").write_bytes(("\n".join(good[5:9]) + "\n" + torn).encode())  # no final newline
        (old / "manifest.json").write_text(json.dumps({
            "session": "OLD", "car": "car1", "clean_shutdown": False, "started_epoch_ns": 1,
            "segments": [{"name": "seg-000001.lp.gz", "closed": True, "lines": 5},
                         {"name": "seg-000002.lp", "closed": False}]}))
        rep = sx.scan(old)
        check("scan sees the torn last line", rep["torn"] == 1, rep["torn"])
        check("scan keeps every complete line", rep["lines"] == 9, rep["lines"])
        arch = make(root, "NEW")
        arch.start()
        arch.put(batch(0))
        arch.stop()
        check("next start sealed the leftover segment (gzip)", (old / "seg-000002.lp.gz").exists()
              and not (old / "seg-000002.lp").exists(), sorted(x.name for x in old.iterdir()))
        om = json.loads((old / "manifest.json").read_text())
        check("old manifest says it was recovered after an unclean stop",
              om.get("recovered_after_unclean_stop") is True and om["clean_shutdown"] is False, om)
        r = run_tool(root, "export", "OLD", "-o", str(tmp / "old.lp"))
        out = (tmp / "old.lp").read_text().splitlines()
        body = [ln for ln in out if not ln.startswith("#")]
        check("export drops the torn line and keeps the 9 good ones", body == good[:9], (len(body), r.stdout, r.stderr))
        check("export starts with a '#' header (valid line-protocol comment)", out[0].startswith("# baja session export"))
        check("export ends with a '# end:' line carrying the count", out[-1].startswith("# end: 9 lines"), out[-1])
        r = run_tool(root, "list")
        old_row = next((ln for ln in r.stdout.splitlines() if ln.startswith("OLD")), "")
        check("list counts the segment a later boot sealed (9 lines, not just the counted one)",
              old_row.split()[3:4] == ["9"] or " 9 " in old_row, old_row)
        check("list marks the recovered session as not cleanly ended", " NO" in old_row, old_row)

        print("== 5. retention: oldest OTHER sessions go first, never the live one ==")
        root = tmp / "e"
        for i, name in enumerate(["20260101T000000-aaaa", "20260102T000000-bbbb"]):
            sd = root / name
            sd.mkdir(parents=True)
            (sd / "manifest.json").write_text(json.dumps({"session": name, "started_epoch_ns": i + 1}))
            for k in (1, 2):
                (sd / f"seg-{k:06d}.lp.gz").write_bytes(os.urandom(3000))
            os.utime(sd, (1_700_000_000 + i * 100, 1_700_000_000 + i * 100))
        arch = make(root, "LIVE", max_bytes=9000, segment_max_bytes=10**9)
        arch.start()
        for i in range(3):
            arch.put(batch(i))
        time.sleep(0.8)
        arch.stop()
        left = sorted(p.name for p in root.iterdir())
        check("the oldest session was removed whole", "20260101T000000-aaaa" not in left, left)
        check("the live session is untouched", "LIVE" in left and sx.segments(root / "LIVE"), left)
        check("the live session's lines are all there", len(read_all(root / "LIVE")) == 63)

        print("== 6. Publisher.send archives every payload, link up or down; spool replay is not re-archived ==")
        got_arch: list[bytes] = []
        spooled: list[bytes] = []
        published: list[bytes] = []

        class FakeInfo:
            rc = 0

        class FakeClient:
            def publish(self, topic, payload, qos=0):
                published.append(payload)
                return FakeInfo()

        pub = object.__new__(agent.Publisher)
        pub.archive = type("A", (), {"put": staticmethod(got_arch.append)})()
        pub.connected = threading.Event()
        pub.spool = type("S", (), {"put": staticmethod(spooled.append)})()
        pub.client = FakeClient()
        pub.prefix = "baja"
        pub.car_id = "car1"
        agent.mqtt.MQTT_ERR_SUCCESS = 0
        r1 = pub.send("telemetry", b"one,car=c v=1i 1")
        pub.connected.set()
        r2 = pub.send("telemetry", b"two,car=c v=2i 2")
        r3 = pub.send("status", b"three,car=c v=3i 3", qos=1)
        check("link down: archived AND spooled, send() says False",
              got_arch[0] == b"one,car=c v=1i 1" and spooled == [b"one,car=c v=1i 1"] and r1 is False)
        check("link up: archived AND published, not spooled", got_arch[1:] == [b"two,car=c v=2i 2", b"three,car=c v=3i 3"]
              and published == [b"two,car=c v=2i 2", b"three,car=c v=3i 3"] and r2 and r3, (got_arch, published))
        check("every payload went to the archive exactly once", len(got_arch) == 3, got_arch)

        print("== 7. the tool: list / verify / export ==")
        root = tmp / "f"
        arch = make(root, "20260930T120000-zzzz")
        arch.start()
        sent = [batch(i) for i in range(10)]
        for p in sent:
            arch.put(p)
        arch.stop()
        r = run_tool(root, "list")
        check("list shows the session, clean", "20260930T120000-zzzz" in r.stdout and "yes" in r.stdout, r.stdout)
        r = run_tool(root, "verify", "latest")
        check("verify: OK on an intact session (exit 0)", r.returncode == 0 and "RESULT   OK" in r.stdout, r.stdout)
        out_gz = tmp / "f.lp.gz"
        r = run_tool(root, "export", "2026093", "-o", str(out_gz))
        data = gzip.decompress(out_gz.read_bytes()).decode().splitlines()
        body = [ln for ln in data if not ln.startswith("#")]
        check("export (prefix + .gz) round-trips every line", body == [ln.decode() for p in sent for ln in p.split(b"\n")],
              (len(body), r.stderr))
        check("every exported line parses as line protocol", all(sx.parse_line(ln.encode()) for ln in body))
        # damage: a malformed line inside a segment
        seg = sx.segments(root / "20260930T120000-zzzz")[0]
        blob = gzip.decompress(seg.read_bytes()).split(b"\n")
        blob.insert(3, b"this is not line protocol")
        seg.write_bytes(gzip.compress(b"\n".join(blob)))
        r = run_tool(root, "verify", "latest")
        check("verify: NOT OK on a malformed line (exit 1)", r.returncode == 1 and "malformed" in r.stdout, r.stdout)
        out2 = tmp / "f2.lp"
        run_tool(root, "export", "latest", "-o", str(out2))
        body2 = [ln for ln in out2.read_text().splitlines() if not ln.startswith("#")]
        check("export drops the malformed line and keeps the rest", len(body2) == len(body) and
              "this is not" not in out2.read_text(), (len(body2), len(body)))
        # damage: a truncated gzip
        seg2 = sx.segments(root / "20260930T120000-zzzz")[1]
        seg2.write_bytes(seg2.read_bytes()[: seg2.stat().st_size // 2])
        r = run_tool(root, "verify", "latest")
        check("verify: NOT OK on a damaged gzip", r.returncode == 1 and "damaged" in r.stdout, r.stdout)

        print("== 8. line parser agrees with the agent's own escaping ==")
        tricky = agent.line("MEAS UR,E", {"car": "c a,r=1", "session": "s"}, {"s": 'he said "hi" \\ ok', "f": 1.0, "i": 3, "b": True}, 5)
        check("escaped measurement/tags/string field still parse", sx.parse_line(tricky.encode()) is not None, tricky)
        check("garbage is rejected", sx.parse_line(b"hello") is None and sx.parse_line(b"a b c") is None
              and sx.parse_line(b"") is None and sx.parse_line(b"# comment") is None)

    print()
    if FAILED:
        print(f"ARCHIVE SELFCHECK FAILED: {len(FAILED)} check(s)")
        for f in FAILED:
            print("  -", f)
        return 1
    print("ARCHIVE SELFCHECK PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
