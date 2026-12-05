#!/usr/bin/env python3
"""
lap_selfcheck.py - check the lap counter without a car, a track or a sky.

    cd car && python3 tools/lap_selfcheck.py

No hardware, no broker, no network; runs on the PC as well as on the Pi. It drives
the real LapTimer with synthetic 1 Hz fixes and asserts what comes out. The cases
are the ways a lap counter lies convincingly:

  * a session that starts in a distant paddock (the line must be found on the
    circuit, not where the car began), with lap 1 flagged as the out-lap;
  * a figure-eight, which crosses ITSELF twice a lap at 90 degrees -- a distance
    test alone would count four laps per lap;
  * a road driven out and back, which revisits every point the other way round;
  * GPS noise (3 m) and read-time jitter (+-0.4 s): lap times must stay within 2 s;
  * dropouts, bad HDOP/satellites, a parked car, a reversed crossing;
  * a fixed gate from the config;
  * the wiring in GpsReader (a LAP sample reaches the queue, field types constant).
"""

from __future__ import annotations

import math
import os
import queue
import random
import sys
import threading
import types

HERE = os.path.dirname(os.path.abspath(__file__))
CAR = os.path.dirname(HERE)
sys.path.insert(0, CAR)


def _stub_can_deps() -> None:
    """Same as gps_selfcheck: nothing here touches CAN or MQTT, so stub them if absent."""
    for name in ("can", "cantools", "paho", "paho.mqtt", "paho.mqtt.client"):
        if name in sys.modules:
            continue
        try:
            __import__(name)
        except ImportError:
            mod = types.ModuleType(name)
            if name == "can":
                mod.CanError = type("CanError", (Exception,), {})
                mod.Message = type("Message", (), {})
            if name == "cantools":
                mod.database = types.SimpleNamespace(load_file=lambda p: None)
            if name == "paho.mqtt.client":
                mod.Client = type("Client", (), {})
                mod.CallbackAPIVersion = types.SimpleNamespace(VERSION2=2)
            sys.modules[name] = mod
    if "paho.mqtt" in sys.modules and "paho" in sys.modules:
        sys.modules["paho"].mqtt = sys.modules["paho.mqtt"]
        sys.modules["paho.mqtt"].client = sys.modules["paho.mqtt.client"]


_stub_can_deps()
import baja_agent as agent  # noqa: E402

FAILED: list[str] = []
LAT0, LON0 = -23.5577, -46.7312
T0 = 1_790_000_000.0


def check(name: str, cond: bool, got=None) -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}" + (f"   -> {got!r}" if got is not None else ""))
        FAILED.append(name)


def to_ll(x: float, y: float) -> tuple[float, float]:
    return LAT0 + y / 111320.0, LON0 + x / (111320.0 * math.cos(math.radians(LAT0)))


# -- tracks: each maps distance driven (m) to (x, y) --------------------------


def stadium(s: float) -> tuple[float, float]:
    """Counter-clockwise: east along y=0 (x 0..200), up the right arc, west along y=100, down the left arc."""
    r, straight = 50.0, 200.0
    per = 2 * straight + 2 * math.pi * r
    s %= per
    if s < straight:
        return s, 0.0
    s -= straight
    if s < math.pi * r:
        a = -math.pi / 2 + s / r
        return straight + r * math.cos(a), r + r * math.sin(a)
    s -= math.pi * r
    if s < straight:
        return straight - s, 2 * r
    s -= straight
    a = math.pi / 2 + s / r
    return r * math.cos(a), r + r * math.sin(a)


STADIUM_LEN = 400.0 + 2 * math.pi * 50.0


def figure_eight(s: float, size: float = 150.0, per: float = 1000.0) -> tuple[float, float]:
    u = 2 * math.pi * (s / per)
    return size * math.sin(u), size * math.sin(u) * math.cos(u)


def run(path, speed_ms: float, duration_s: float, *, noise_m: float = 0.0, jitter_s: float = 0.0,
        drop=lambda t: False, sats: int = 9, hdop: float = 0.9, timer=None, cfg=None, seed: int = 7):
    """Feed a LapTimer one fix per second along path(distance); returns (timer, [events])."""
    rnd = random.Random(seed)
    lt = timer or agent.LapTimer(cfg)
    events = []
    t = 0.0
    prev = None
    while t <= duration_s:
        tt = t + (rnd.uniform(-jitter_s, jitter_s) if jitter_s else 0.0)
        if not drop(t):
            x, y = path(speed_ms * t)
            x += rnd.gauss(0, noise_m) if noise_m else 0.0
            y += rnd.gauss(0, noise_m) if noise_m else 0.0
            lat, lon = to_ll(x, y)
            course = None
            if prev is not None and math.hypot(x - prev[0], y - prev[1]) > 0.2:
                course = math.degrees(math.atan2(x - prev[0], y - prev[1])) % 360.0
            events += lt.update(T0 + tt, lat, lon, speed_ms * 3.6, course, sats, hdop, 1)
            prev = (x, y)
        t += 1.0
    return lt, events


def laps_of(events):
    return [e for e in events if not e["start"]]


def paddock_then_stadium(s: float) -> tuple[float, float]:
    """400 m straight out of a paddock, collinear with the circuit's first straight, then laps."""
    return (s - 400.0, 0.0) if s < 400.0 else stadium(s - 400.0)


# -- cases --------------------------------------------------------------------


def case_paddock() -> None:
    print("distant paddock -> the line is found on the circuit")
    v = 12.0
    per = STADIUM_LEN / v
    lt, ev = run(paddock_then_stadium, v, 400 / v + per * 5.5)
    laps = laps_of(ev)
    check("line discovered (one start event)", sum(e["start"] for e in ev) == 1, [e["start"] for e in ev])
    check("5 laps counted", len(laps) == 5, len(laps))
    times = [e["fields"]["lap_time_s"] for e in laps]
    check(f"every lap {per:.1f} s +-2", all(abs(t - per) <= 2.0 for t in times), times)
    check("laps numbered 1..5", [e["fields"]["lap"] for e in laps] == [1, 2, 3, 4, 5],
          [e["fields"]["lap"] for e in laps])
    start = next(e for e in ev if e["start"])
    check("the line is on the circuit's approach, within 60 m of its first straight",
          abs(_dist_to(start, 0.0, 0.0)) < 60.0, _dist_to(start, 0.0, 0.0))
    check("best/delta fields consistent",
          all(abs(e["fields"]["lap_best_s"] - min(times[:i + 1])) < 1e-9 for i, e in enumerate(laps)))


def _dist_to(ev, x: float, y: float) -> float:
    gx = (ev["fields"]["gate_lon"] - LON0) * 111320.0 * math.cos(math.radians(LAT0))
    gy = (ev["fields"]["gate_lat"] - LAT0) * 111320.0
    return math.hypot(gx - x, gy - y)


def case_start_on_line() -> None:
    print("session that starts on the circuit itself")
    v = 10.0
    per = STADIUM_LEN / v
    lt, ev = run(stadium, v, per * 4.2)
    laps = laps_of(ev)
    check("3-4 laps, none invented", 3 <= len(laps) <= 4, len(laps))
    check("lap times " + f"{per:.1f} s +-2", all(abs(e["fields"]["lap_time_s"] - per) <= 2 for e in laps),
          [e["fields"]["lap_time_s"] for e in laps])


def case_figure_eight() -> None:
    print("figure-eight crosses itself every lap")
    v, per_m = 10.0, 1000.0
    per = per_m / v
    lt, ev = run(lambda s: figure_eight(s, per=per_m), v, per * 4.3)
    laps = laps_of(ev)
    check("one lap per lap, not four", 3 <= len(laps) <= 4, len(laps))
    check("lap times " + f"{per:.0f} s +-2", all(abs(e["fields"]["lap_time_s"] - per) <= 2 for e in laps),
          [e["fields"]["lap_time_s"] for e in laps])


def case_out_and_back() -> None:
    print("one out-and-back on the same road is not a circuit")
    # 400 m west and 400 m back east: every point is revisited, the other way round.
    # (Driven again and again it WOULD be a lap -- the same point, the same way.)
    lt, ev = run(lambda s: (abs((s % 800.0) - 400.0) - 400.0, 0.0), 10.0, 79.0)
    check("no line, no laps", not ev, ev)


def case_noise() -> None:
    print("3 m noise, +-0.4 s read jitter")
    v = 12.0
    per = STADIUM_LEN / v
    lt, ev = run(paddock_then_stadium, v, 400 / v + per * 6.5, noise_m=3.0, jitter_s=0.4)
    laps = laps_of(ev)
    check("6 laps counted", len(laps) == 6, len(laps))
    times = [e["fields"]["lap_time_s"] for e in laps]
    check(f"every lap {per:.1f} s +-2 (the stated tolerance)", all(abs(t - per) <= 2.0 for t in times), times)


def case_dropouts() -> None:
    print("fix lost for 6 s twice per lap")
    v = 12.0
    per = STADIUM_LEN / v
    lt, ev = run(paddock_then_stadium, v, 400 / v + per * 4.5,
                 drop=lambda t: (t % per) < 6.0 and t > 40.0 or 15.0 <= t % 59.0 < 18.0)
    laps = laps_of(ev)
    times = [e["fields"]["lap_time_s"] for e in laps]
    check("laps still counted", len(laps) >= 3, len(laps))
    check(f"none longer than a lap +2 s", all(t <= per + 2.0 for t in times) or len(times) == 0, times)


def case_bad_quality() -> None:
    print("bad fixes are not used")
    v = 12.0
    per = STADIUM_LEN / v
    _, ev = run(paddock_then_stadium, v, 400 / v + per * 3, hdop=9.0)
    check("HDOP 9 -> nothing", not ev, ev)
    _, ev = run(paddock_then_stadium, v, 400 / v + per * 3, sats=2)
    check("2 satellites -> nothing", not ev, ev)


def case_parked() -> None:
    print("parked car jitters")
    lt = agent.LapTimer({})
    rnd = random.Random(1)
    ev = []
    for k in range(600):
        lat, lon = to_ll(rnd.gauss(0, 3), rnd.gauss(0, 3))
        ev += lt.update(T0 + k, lat, lon, 0.4, rnd.uniform(0, 360), 9, 1.0, 1)
    check("no lap from GPS wander", not ev, ev)


def case_fixed_gate() -> None:
    print("fixed gate from the config")
    v = 12.0
    per = STADIUM_LEN / v
    lat, lon = to_ll(100.0, 0.0)
    cfg = {"gate": {"lat": lat, "lon": lon, "heading_deg": 90.0}}
    lt, ev = run(stadium, v, per * 3.5, cfg=cfg)
    laps = laps_of(ev)
    check("first crossing starts the clock, then 2-3 laps", 2 <= len(laps) <= 3, len(laps))
    check("lap times " + f"{per:.1f} s +-2", all(abs(e["fields"]["lap_time_s"] - per) <= 2 for e in laps),
          [e["fields"]["lap_time_s"] for e in laps])
    # the same circuit driven the other way never crosses the gate going the right way
    rev = lambda s: stadium(STADIUM_LEN - s)  # noqa: E731
    lt2, ev2 = run(rev, v, per * 3.5, cfg=cfg)
    check("reverse direction counts nothing", not laps_of(ev2), ev2)


def case_disabled_and_garbage() -> None:
    print("disabled, and garbage never raises")
    lt = agent.LapTimer({"enabled": False})
    check("disabled -> nothing", lt.update(T0, LAT0, LON0, 10, 0, 9, 1, 1) == [])
    lt = agent.LapTimer({})
    ok = True
    for args in ((T0, float("nan"), LON0), (T0, LAT0, float("inf")), ("x", 1, 2), (None, None, None)):
        try:
            lt.update(*args)
        except Exception:  # noqa: BLE001
            ok = False
    check("nan / inf / junk -> no exception", ok)


def case_reader_wiring() -> None:
    print("GpsReader: LAP samples reach the queue with constant field types")
    cfg = {"source": "fake", "rate_hz": 50, "fake": {"lat": LAT0, "lon": LON0, "size_m": 150, "lap_s": 5},
           "laps": {"min_lap_s": 2.0, "min_loop_m": 100.0}}
    q: queue.Queue = queue.Queue()
    stop = threading.Event()
    g = agent.GpsReader(cfg, q, stop)
    g.start()
    stop.wait(17.0)
    stop.set()
    g.join(2.0)
    samples = []
    while not q.empty():
        samples.append(q.get_nowait())
    laps = [s for s in samples if s.measurement == "LAP"]
    done = [s for s in laps if "lap_time_s" in s.fields]
    check("a line was found and laps were counted", len(laps) >= 2 and len(done) >= 1, (len(laps), len(done)))
    check("lap times about 5 s", all(abs(s.fields["lap_time_s"] - 5.0) < 0.6 for s in done),
          [s.fields["lap_time_s"] for s in done])
    kinds = {}
    ok = True
    for s in laps:
        for k, v in s.fields.items():
            if kinds.setdefault(k, type(v)) is not type(v):
                ok = False
    check("each field keeps one type on every point", ok, kinds)
    check("lap is an int, times are floats", kinds.get("lap") is int and
          all(kinds.get(k) in (float, None) for k in ("lap_time_s", "gate_lat", "gate_lon")), kinds)
    if laps:
        text = agent.line("LAP", {"car": "car1"}, dict(laps[-1].fields, seq=laps[-1].seq), laps[-1].ts_ns)
        check("line protocol keeps gate precision", "gate_lat=-23.55" in text and "lap=" in text, text)
    check("stats carries the lap count", g.stats()["gps_laps"] == done[-1].fields["lap"] if done else True)


def main() -> int:
    for fn in (case_paddock, case_start_on_line, case_figure_eight, case_out_and_back, case_noise,
               case_dropouts, case_bad_quality, case_parked, case_fixed_gate,
               case_disabled_and_garbage, case_reader_wiring):
        fn()
    print()
    if FAILED:
        print(f"{len(FAILED)} FAILED:", *FAILED, sep="\n  ")
        return 1
    print("all lap checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
