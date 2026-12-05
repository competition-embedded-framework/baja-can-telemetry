#!/usr/bin/env python3
"""
gps_forge.py - forge a GPS track into the running agent, from a process of
its own, alongside can_forge.py.

WHY THIS EXISTS
---------------
The car has a real GNSS module (the SIM7600's own receiver, read through
`mmcli` - Part 7.1). Indoors it never gets a fix, so every bench test of the
map is a test of nothing: "no points on the map" looks identical whether the
antenna is unplugged, ModemManager lacks permission, Telegraf is not
subscribed, or the Flux query is wrong.

Position on this car does NOT ride on the CAN bus, so it cannot be forged by
can_forge.py. It comes in beside the bus instead, and the two tools together
drive the entire agent with no hardware at all:

    can_forge.py  --->  vcan0            --->  agent reader thread
    gps_forge.py  --->  127.0.0.1:5005   --->  agent gps thread   (this file)
                                               |
                                   the ONE production path: queue -> batch ->
                                   spool -> MQTT -> Telegraf -> Influx -> map

Set `gps.source: udp` in the agent config to listen. Nothing else changes:
the agent, the broker, Telegraf, InfluxDB and Grafana cannot tell these
points from the modem's.

USAGE
-----
    # terminal 1 - the CAN half
    python3 tools/can_forge.py --channel vcan0

    # terminal 2 - the GPS half (this)
    python3 tools/gps_forge.py

    # terminal 3 - the agent, reading both
    python3 baja_agent.py config/agent.local.yaml

    # a different track, faster laps, and print what is being sent:
    python3 tools/gps_forge.py --lat -22.0 --lon -47.9 --size-m 220 \
        --lap-s 60 --print

    # prove the agent's "fix lost" path: stop this with Ctrl-C and watch the
    # agent go to no-fix after gps.udp.stale_s seconds, instead of parking
    # the car at its last known position forever.

The lap itself is imported from baja_agent.FakeGnss rather than written out
again here, so the track this sends and the track `gps.source: fake` produces
are the same figure-eight to the last decimal. Two implementations of one lap
is how you end up debugging a 3 m offset that nobody introduced on purpose.

!! Sends to the LOOPBACK by default and the agent binds the loopback by
   default. There is no authentication on this port. Keep it that way. !!
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time

# baja_agent.py lives one directory up in the repo, or in /opt/baja on an
# installed Pi. Import FakeGnss from whichever is present.
_HERE = os.path.dirname(os.path.abspath(__file__))
for _candidate in (os.path.dirname(_HERE), "/opt/baja"):
    if os.path.isfile(os.path.join(_candidate, "baja_agent.py")):
        sys.path.insert(0, _candidate)
        break

try:
    from baja_agent import FakeGnss
except ImportError as exc:  # pragma: no cover - environment problem, not logic
    print(f"cannot import FakeGnss from baja_agent.py ({exc}).\n"
          "Run this from the repo's car/ directory, or install the agent "
          "first so /opt/baja/baja_agent.py exists.", file=sys.stderr)
    raise SystemExit(2)


def main() -> int:
    p = argparse.ArgumentParser(
        description="Forge a synthetic GPS track into a running agent over UDP.")
    p.add_argument("--host", default="127.0.0.1",
                   help="where the agent is listening (default 127.0.0.1)")
    p.add_argument("--port", type=int, default=5005,
                   help="must match gps.udp.port in the agent config (default 5005)")
    p.add_argument("--lat", type=float, default=-23.5577,
                   help="track centre latitude (default: Escola Politecnica da USP)")
    p.add_argument("--lon", type=float, default=-46.7312, help="track centre longitude")
    p.add_argument("--size-m", type=float, default=150.0,
                   help="figure-eight half-width in metres (default 150)")
    p.add_argument("--lap-s", type=float, default=90.0,
                   help="seconds per lap (default 90, ~35 km/h mean)")
    p.add_argument("--rate-hz", type=float, default=1.0,
                   help="datagrams per second (default 1, what the module gives)")
    p.add_argument("--sats", type=int, default=9, help="satellite count to report")
    p.add_argument("--hdop", type=float, default=0.9, help="HDOP to report")
    p.add_argument("--duration", type=float, default=0.0,
                   help="seconds to run, 0 = until Ctrl-C")
    p.add_argument("--print", action="store_true", dest="do_print",
                   help="print each point as it is sent")
    args = p.parse_args()

    if args.rate_hz <= 0:
        print("--rate-hz must be positive", file=sys.stderr)
        return 2

    source = FakeGnss({"lat": args.lat, "lon": args.lon,
                       "size_m": args.size_m, "lap_s": args.lap_s})
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    dest = (args.host, args.port)

    print(f"forging a {args.size_m:.0f} m figure-eight around "
          f"{args.lat:.4f},{args.lon:.4f} at {args.rate_hz:g} Hz "
          f"-> udp {args.host}:{args.port}. Ctrl-C to stop.")
    print("  the agent must have  gps.source: udp  for this to land.")

    period = 1.0 / args.rate_hz
    t0 = time.monotonic()
    sent = 0
    last_report = t0
    try:
        while True:
            now = time.monotonic()
            if args.duration and now - t0 >= args.duration:
                break

            point = source.read() or {}
            point["sats"] = int(args.sats)
            point["hdop"] = float(args.hdop)
            # Stamp the point with when it was MADE, not when it is read. The
            # agent judges staleness from this: datagrams the agent has not
            # got to yet sit in a kernel buffer, so arrival time would make a
            # backlog from a generator that has already stopped look live.
            # Same machine, same clock, so this is exact.
            point["t_unix"] = time.time()
            # json.dumps keeps full double precision on lat/lon. Do NOT format
            # these to a fixed number of decimals on the way out: 0.0001 deg is
            # 11 m at this latitude, which quantises a 150 m track into a
            # staircase. Same trap as _HI_PRECISION in baja_agent.py.
            try:
                sock.sendto(json.dumps(point).encode("utf-8"), dest)
            except OSError as exc:
                # Nothing listening is NOT an error worth stopping for: the
                # agent may not be started yet, or may be restarting. UDP has
                # no connection to lose, so just keep sending.
                print(f"  send failed ({exc}); still sending", file=sys.stderr)
            sent += 1

            if args.do_print:
                print(f"  lat={point['lat']:.7f} lon={point['lon']:.7f} "
                      f"speed={point.get('speed_kmh', 0):.1f} km/h "
                      f"course={point.get('course_deg', 0):.0f} deg")
            elif now - last_report >= 10.0:
                print(f"  ... {sent} points sent")
                last_report = now

            time.sleep(period)
    except KeyboardInterrupt:
        pass
    finally:
        sock.close()
    print(f"\ndone: {sent} points forged over {time.monotonic() - t0:.1f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
