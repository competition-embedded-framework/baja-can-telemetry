#!/usr/bin/env python3
"""
gps_selfcheck.py - check the GPS path without a modem, a fix, or the sky.

    cd car && python3 tools/gps_selfcheck.py

Runs in about two seconds. No hardware, no broker, no root, no network. It
feeds canned SIM7600 output through the real parser and the real reader thread
and asserts what comes out the other end.

Companion to agent_selfcheck.py, and it exists for the same reason: the GPS
path has several ways to fail that all LOOK like "no fix", and a fix is the one
thing you cannot arrange at a desk. The specific bugs this pins down:

  * NMEA hemisphere and ddmm.mmmm conversion. An error here puts the car in the
    wrong hemisphere, which is obvious, or off by a few hundred metres, which
    is not.
  * Talker-id independence. The module emits $GPGGA while tracking GPS alone
    and $GNGGA once GLONASS joins, so code matching "$GPGGA" works at the desk
    and fails outdoors with a BETTER sky view.
  * The stale-cache guard. ModemManager keeps serving the last known position
    after the fix is lost; without the GGA fix-quality check the car parks
    itself at the last place it had sky.
  * Coordinate precision on the wire. The default %.6g leaves four decimal
    places at Sao Paulo's latitude, and 0.0001 deg is 11 m.
  * Field types. sats/fix must be integers and lat/lon floats on EVERY point.
    InfluxDB rejects a field that changes type for the life of the shard, and
    it complains in Telegraf's log, not anywhere the car can see.
  * The udp source's staleness rule, which must be judged from the SENDER's
    clock. Judging it by arrival time lets a kernel backlog keep a stopped
    generator looking alive, and every point it then shows is stale.
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CAR = os.path.dirname(HERE)
sys.path.insert(0, CAR)


def _stub_can_deps() -> bool:
    """Let this run on a machine with no python-can, cantools or paho-mqtt.

    baja_agent imports all three at module scope, for the CAN reader and the
    publisher. NOTHING in the GPS path touches any of them. Without this, a two-second test that needs no
    hardware would still only run on the Pi -- which defeats the point, because
    the person editing the parser is sitting at a Windows PC where `can` and
    `cantools` are not installed and have no reason to be.

    Stubs go in ahead of the import and only if the real thing is absent, so on
    the Pi this function does nothing at all.
    """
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
            db = types.SimpleNamespace(messages=[])
            mod.database = types.SimpleNamespace(load_file=lambda p: db)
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

FAILED: list[str] = []


def check(name: str, cond: bool, got=None) -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}" + (f"   -> {got!r}" if got is not None else ""))
        FAILED.append(name)


# A real burst from a SIM7600G-H with a fix: GSV, then GGA, RMC and VTG.
FIX = [
    "$GPGSV,3,1,10,01,50,120,30,03,20,045,25,08,75,300,38,11,35,200,33*7A",
    "$GNGGA,143012.00,2311.50600,S,04643.87200,W,1,09,0.90,760.4,M,-3.5,M,,*4C",
    "$GNRMC,143012.00,A,2311.50600,S,04643.87200,W,10.500,142.30,060926,,,A*55",
    "$GNVTG,142.30,T,,M,10.500,N,19.446,K,A*2B",
]
# The same module while searching: GGA quality 0, and an RMC marked void that
# STILL carries coordinates.
SEARCHING = [
    "$GNGGA,143012.00,,,,,0,03,99.99,,M,,M,,*61",
    "$GNRMC,143012.00,V,2311.50600,S,04643.87200,W,,,060926,,,N*5B",
]
LAT, LON = -23.191766666666666, -46.7312


def main() -> int:
    if _STUBBED:
        print("note: python-can / cantools / paho-mqtt are not all installed")
        print("      here, so the CAN reader and the publisher were stubbed out.")
        print("      Every GPS check below is unaffected.")
        print()
    print("== NMEA coordinates ==")
    check("ddmm.mmmm latitude, south is negative",
          abs(agent.nmea_deg("2311.5060", "S") - LAT) < 1e-9, agent.nmea_deg("2311.5060", "S"))
    check("dddmm.mmmm longitude, west is negative",
          abs(agent.nmea_deg("04643.8720", "W") - LON) < 1e-9, agent.nmea_deg("04643.8720", "W"))
    check("east is positive", agent.nmea_deg("04643.8720", "E") > 0)
    check("empty field -> None", agent.nmea_deg("", "N") is None)
    check("garbage -> None", agent.nmea_deg("abc", "N") is None)
    check("minutes >= 60 rejected", agent.nmea_deg("2361.0000", "N") is None)

    print("== a burst with a fix ==")
    f = agent.parse_nmea(FIX)
    check("fix quality", f.get("fix") == 1, f.get("fix"))
    check("satellites used (GGA), not in view (GSV)", f.get("sats") == 9, f.get("sats"))
    check("hdop", f.get("hdop") == 0.9, f.get("hdop"))
    check("altitude", abs(f.get("alt_m", 0) - 760.4) < 1e-9, f.get("alt_m"))
    check("position", abs(f["lat"] - LAT) < 1e-9 and abs(f["lon"] - LON) < 1e-9,
          (f.get("lat"), f.get("lon")))
    check("speed in km/h, not knots", abs(f["speed_kmh"] - 19.446) < 1e-3, f.get("speed_kmh"))
    check("course", abs(f["course_deg"] - 142.30) < 1e-9, f.get("course_deg"))
    no_vtg = agent.parse_nmea([s for s in FIX if "VTG" not in s])
    check("knots converted when VTG is absent",
          abs(no_vtg["speed_kmh"] - 19.446) < 1e-3, no_vtg.get("speed_kmh"))

    print("== searching ==")
    g = agent.parse_nmea(SEARCHING)
    check("fix quality 0", g.get("fix") == 0, g.get("fix"))
    check("satellites still reported while searching", g.get("sats") == 3, g.get("sats"))
    check("no position leaks out of a void RMC", "lat" not in g, g)

    print("== talker id is ignored ==")
    for talker in ("GP", "GN", "GL", "GA", "GB"):
        s = "$" + talker + "GGA,143012.00,2311.50600,S,04643.87200,W,1,09,0.90,760.4,M,-3.5,M,,*4C"
        check(f"${talker}GGA parses", agent.parse_nmea([s]).get("fix") == 1)

    print("== malformed input never raises ==")
    for junk in ([""], ["$"], ["not nmea"], ["$GNGGA,,,,,,,,"], [None],
                 ["$GNRMC,143012.00,A,zz,S,qq,W,x,y,060926,,,A*55"], None):
        try:
            agent.parse_nmea(junk)
        except Exception as exc:  # noqa: BLE001
            check(f"survives {junk!r}", False, exc)
    check("all malformed input survived", True)

    print("== Null Island and out-of-range ==")
    check("(0, 0) rejected", not agent.plausible(0.0, 0.0))
    check("latitude > 90 rejected", not agent.plausible(95.0, 10.0))
    check("None rejected", not agent.plausible(None, 1.0))
    check("a real place accepted", agent.plausible(LAT, LON))

    print("== ModemManager output ==")
    src = agent.ModemManagerGnss()
    doc = {"modem": {"location": {"3gpp": {"cid": "--"}, "gps": {
        "altitude": "760.400000", "latitude": f"{LAT}", "longitude": f"{LON}",
        "nmea": FIX, "utc": "143012.00"}}}}
    check("finds the gps block whatever the nesting",
          "nmea" in agent.ModemManagerGnss._gps_block(doc))
    check("'--' means absent", agent.ModemManagerGnss._num("--") is None)
    src._run = lambda: json.dumps(doc)
    r = src.read()
    check("a fix is returned", r and r.get("fix") == 1, r)
    check("position comes from NMEA", abs(r["lat"] - LAT) < 1e-9, r.get("lat"))

    # The important one: ModemManager is still serving cached coordinates while
    # GGA says there is no fix. The cache must not win.
    src._run = lambda: json.dumps(
        {"modem": {"location": {"gps": {"latitude": f"{LAT}", "longitude": f"{LON}",
                                        "nmea": SEARCHING}}}})
    check("cached position does not fake a fix", src.read().get("_nofix") is True)

    src._run = lambda: (
        "  ------------------\n"
        "  GPS  |     nmea: " + FIX[1] + "\n"
        "       |           " + FIX[2] + "\n")
    check("plain-text mmcli output still parses", src.read().get("fix") == 1)

    print("== the reader thread ==")
    q: queue.Queue = queue.Queue(maxsize=200)
    stop = threading.Event()
    gps = agent.GpsReader({"source": "fake", "rate_hz": 25, "measurement": "GPS"}, q, stop)
    gps.start()
    time.sleep(0.6)
    stop.set()
    gps.join(timeout=2)
    check("samples were produced", q.qsize() >= 5, q.qsize())

    s = q.get()
    check("measurement name", s.measurement == "GPS", s.measurement)
    check("fix is an int", isinstance(s.fields["fix"], int), type(s.fields["fix"]).__name__)
    check("sats is an int", isinstance(s.fields["sats"], int), type(s.fields["sats"]).__name__)
    check("lat is a float", isinstance(s.fields["lat"], float))
    check("hdop is a float", isinstance(s.fields["hdop"], float))
    st = gps.stats()
    check("health fields have stable types",
          isinstance(st["gps_fix"], int) and isinstance(st["gps_hdop"], float), st)

    print("== the line protocol on the wire ==")
    ln = agent.line("GPS", {"car": "car1", "session": "test"},
                    dict(s.fields, seq=s.seq), s.ts_ns)
    print("     " + ln)
    check("integers carry the i suffix", "fix=1i" in ln and "sats=9i" in ln)
    lat_txt = ln.split("lat=")[1].split(",")[0]
    decimals = len(lat_txt.split(".")[1]) if "." in lat_txt else 0
    # 6 decimals is ~0.11 m; the old %.6g gave 4, which is 11 m.
    check(f"latitude keeps sub-metre precision ({decimals} dp)", decimals >= 6, lat_txt)

    print("== a bad config is refused, not crashed on ==")
    try:
        agent.GpsReader({"source": "gpsd"}, q, stop)
        check("unknown source raises", False)
    except ValueError:
        check("unknown source raises ValueError", True)

    print("== the udp source (tools/gps_forge.py feeds this) ==")
    import socket as _socket

    port = 5099
    u = agent.UdpGnss({"port": port, "stale_s": 1.0})
    check("silent socket reports no fix, not a stale point",
          (u.read() or {}).get("_nofix") is True)

    tx = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)

    def send(doc):
        tx.sendto(json.dumps(doc).encode(), ("127.0.0.1", port))
        time.sleep(0.15)

    good = {"lat": -23.5577, "lon": -46.7312, "alt_m": 760.0, "speed_kmh": 34.9,
            "course_deg": 118.2, "sats": 9, "hdop": 0.9, "fix": 1,
            "t_unix": time.time()}
    send(good)
    got = u.read() or {}
    check("a good datagram becomes a fix", not got.get("_nofix"), got)
    check("lat survives the wire to <1 cm", abs(got.get("lat", 0) + 23.5577) < 1e-9, got.get("lat"))
    check("sats is an int", isinstance(got.get("sats"), int), type(got.get("sats")))
    check("lat is a float", isinstance(got.get("lat"), float), type(got.get("lat")))
    check("t_unix is NOT published as a field", "t_unix" not in got, sorted(got))

    send({**good, "lat": 0.0, "lon": 0.0})
    check("Null Island is rejected", (u.read() or {}).get("_nofix") is True)

    send({**good, "fix": 0})
    check("fix=0 is rejected", (u.read() or {}).get("_nofix") is True)

    tx.sendto(b"{not json", ("127.0.0.1", port))
    time.sleep(0.15)
    send(good)
    check("a corrupt datagram does not kill the source", not (u.read() or {}).get("_nofix"))

    # The bug this file exists to pin down: send a burst the reader has not
    # drained, stamped OLD. Arrival time would call it fresh.
    stale_stamp = time.time() - 30.0
    for _ in range(5):
        tx.sendto(json.dumps({**good, "t_unix": stale_stamp}).encode(), ("127.0.0.1", port))
    time.sleep(0.2)
    check("a backlog of old points is stale, not fresh",
          (u.read() or {}).get("_nofix") is True)

    u.sock.close()
    tx.close()
    print()

    print("== udp config wiring ==")
    gu = agent.GpsReader({"source": "udp", "rate_hz": 20,
                          "udp": {"port": 5098, "stale_s": 1.0}},
                         queue.Queue(), threading.Event())
    check("gps.source: udp is accepted", gu.source.name == "udp", gu.source.name)
    check("udp binds the loopback, not 0.0.0.0", gu.source.host == "127.0.0.1",
          gu.source.host)
    gu.source.sock.close()
    print()

    print("== a failing source backs off instead of dying ==")
    q2: queue.Queue = queue.Queue()
    stop2 = threading.Event()
    g2 = agent.GpsReader({"source": "fake", "rate_hz": 50}, q2, stop2)
    calls = {"n": 0}

    def boom():
        calls["n"] += 1
        raise RuntimeError("couldn't find modem at '0'")

    g2.source.read = boom
    g2.start()
    time.sleep(0.8)
    check("thread survives repeated failures", g2.is_alive())
    check("failures are counted", g2.stats()["gps_errors"] > 0, g2.stats())
    check("it backed off rather than spinning", calls["n"] < 20, calls["n"])
    stop2.set()
    g2.join(timeout=3)

    print()
    if FAILED:
        print(f"{len(FAILED)} CHECK(S) FAILED: " + ", ".join(FAILED))
        return 1
    print("GPS SELFCHECK PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
