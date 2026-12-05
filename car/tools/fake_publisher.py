#!/usr/bin/env python3
"""
fake_publisher.py - synthetic telemetry, so you can build and validate the
entire server stack before any car hardware exists.

This is step 1 of the bring-up order: get a sine wave onto a Grafana
dashboard. Everything downstream of MQTT is then proven, and when real
data doesn't show up you know the problem is on the car.

Usage:
    python3 fake_publisher.py --host telemetry.example.com \
        --user car1 --password SECRET --ca ca.crt

    # plaintext local broker:
    python3 fake_publisher.py --host localhost --port 1883 --no-tls

It also publishes a synthetic GPS track at 1 Hz, so the Grafana map panel can
be proven from the PC alone -- no Pi, no modem, no sky. `--no-gps` turns that
off. See docs/MANUAL.md Part 7.3.
"""

import argparse
import math
import random
import time

import paho.mqtt.client as mqtt

try:
    from paho.mqtt.client import CallbackAPIVersion
    _PAHO2 = True
except ImportError:
    _PAHO2 = False


# --------------------------------------------------------------------------
# A synthetic lap, matching the agent's own `gps.source: fake`
#
# Same figure-eight around Poli-USP, so the map looks identical whether the
# points came from here or from a real agent running the fake GNSS source.
# That similarity is the point: it means proving the map with this script also
# proves the Grafana query, the Telegraf topic and the field types that the
# agent will use for real.
#
# GPS is published at 1 Hz regardless of --hz, because that is what the module
# actually delivers (Part 7.1) and a 20 Hz map would be a lie about resolution.
# --------------------------------------------------------------------------
GPS_LAT0, GPS_LON0 = -23.5577, -46.7312      # Escola Politecnica da USP
GPS_SIZE_M, GPS_LAP_S = 150.0, 90.0


def _gps_xy(t: float) -> tuple[float, float]:
    u = 2.0 * math.pi * (t / GPS_LAP_S)
    return GPS_SIZE_M * math.sin(u), GPS_SIZE_M * math.sin(u) * math.cos(u)


def gps_line(t: float, ts: int, car: str, n: int) -> str:
    x, y = _gps_xy(t)
    px, py = _gps_xy(t - 1.0)
    lat = GPS_LAT0 + y / 111320.0
    lon = GPS_LON0 + x / (111320.0 * math.cos(math.radians(GPS_LAT0)))
    speed = math.hypot(x - px, y - py) * 3.6
    course = math.degrees(math.atan2(x - px, y - py)) % 360.0
    # NINE significant figures on lat/lon, not the six used everywhere else.
    # Six leaves four decimal places at this latitude and 0.0001 deg is 11 m,
    # which draws a 150 m track as a staircase. The agent does the same thing
    # for the same reason -- see _HI_PRECISION in baja_agent.py.
    # sats and fix are integers on EVERY point: a field that changes type is
    # rejected by InfluxDB for the life of the shard.
    return (
        f"GPS,car={car} lat={lat:.9g},lon={lon:.9g},alt_m=760,"
        f"speed_kmh={speed:.3f},course_deg={course:.2f},"
        f"sats=9i,hdop=0.9,fix=1i,seq={n}i {ts}"
    )


def build(args) -> mqtt.Client:
    if _PAHO2:
        c = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=f"{args.car}-fake")
    else:
        c = mqtt.Client(client_id=f"{args.car}-fake")
    if args.user:
        c.username_pw_set(args.user, args.password)
    if not args.no_tls:
        c.tls_set(ca_certs=args.ca)
    # The last-will goes on /lwt, NOT /status. `status` carries the health
    # record in line protocol; these are bare strings, and Telegraf allows one
    # parser per input. Publishing them to /status makes every birth and death
    # message a `metric parse error` -- and because they are RETAINED, that
    # error replays on every Telegraf reconnect. Same bug the agent had until
    # 2026-08-31; see Part 11.2 of docs/MANUAL.md.
    c.will_set(f"baja/{args.car}/lwt", "offline", qos=1, retain=True)

    # connect() is asynchronous: without this callback the script prints
    # "publishing..." and looks healthy while the broker is refusing its
    # credentials. Same class of lie as the agent logging "MQTT connected"
    # before its reader thread has touched a frame.
    def _on_connect(client, userdata, flags, rc, properties=None):
        ok = (getattr(rc, "is_failure", None) is False) or (rc == 0)
        if ok:
            print(f"connected to {args.host}:{args.port}")
            client.publish(f"baja/{args.car}/lwt", "online", qos=1, retain=True)
        else:
            print(f"CONNECT REFUSED by {args.host}:{args.port} -- {rc}")
            print("  rc=4/5 or 'not authorised' means the username or password is wrong.")
            print("  Read it straight out of the file rather than retyping it:")
            print("    grep '^MQTT_CAR1_PASSWORD=' server/pc/.env")
    c.on_connect = _on_connect

    c.connect(args.host, args.port, 30)
    c.loop_start()
    return c


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--host", required=True)
    p.add_argument("--port", type=int, default=8883)
    p.add_argument("--car", default="car1")
    p.add_argument("--user")
    p.add_argument("--password")
    p.add_argument("--ca", default="ca.crt")
    p.add_argument("--no-tls", action="store_true")
    p.add_argument("--hz", type=float, default=20.0, help="sample rate")
    p.add_argument("--batch-hz", type=float, default=5.0, help="publish rate")
    p.add_argument("--no-gps", action="store_true",
                   help="omit the synthetic GPS track (it is on by default)")
    args = p.parse_args()

    client = build(args)
    print(f"publishing to baja/{args.car}/telemetry at {args.hz} Hz")

    dt = 1.0 / args.hz
    per_batch = max(1, int(args.hz / args.batch_hz))
    t0 = time.monotonic()
    n = 0
    next_gps = 0.0

    try:
        while True:
            lines = []
            for _ in range(per_batch):
                t = time.monotonic() - t0
                ts = time.time_ns()
                n += 1

                # Field names must match the DBC signal names, because the
                # Grafana panels filter on them explicitly. This script once
                # published `speed_kmh` while the DBC said `fl_kmh`, and the
                # wheel-speed panel stayed blank with the data landing
                # perfectly well. Mirrors baja.dbc v0.2: rpm, fuel level, one
                # wheel speed, brake pressure front/rear, 3-axis accel,
                # 3-axis gyro, battery voltage.
                rpm = 2600 + 900 * math.sin(t / 7.0) + random.gauss(0, 25)
                speed = 28 + 14 * math.sin(t / 11.0)
                brake = max(0.0, 40 * math.sin(t / 5.0)) + random.gauss(0, 1)
                fuel = max(4.0, 85.0 - t / 90.0)

                lines.append(
                    f"ENGINE_STATUS,car={args.car} rpm={rpm:.1f},"
                    f"fuel_pct={fuel:.1f},seq={n}i {ts}"
                )
                lines.append(
                    f"WHEEL_SPEED,car={args.car} "
                    f"speed_kmh={speed + random.gauss(0, 0.4):.2f},seq={n}i {ts}"
                )
                lines.append(
                    f"BRAKE_PRESSURE,car={args.car} front_bar={brake:.2f},"
                    f"rear_bar={brake * 0.6:.2f},seq={n}i {ts}"
                )
                lines.append(
                    f"IMU_ACCEL,car={args.car} accel_x={math.sin(t * 2.3) * 0.6:.3f},"
                    f"accel_y={math.sin(t * 1.7) * 0.5:.3f},"
                    f"accel_z={1.0 + random.gauss(0, 0.05):.3f},seq={n}i {ts}"
                )
                lines.append(
                    f"IMU_GYRO,car={args.car} gyro_x={40 * math.sin(t * 1.3):.2f},"
                    f"gyro_y={25 * math.sin(t * 0.9 + 1.0):.2f},"
                    f"gyro_z={30 * math.sin(t / 4.0):.2f},seq={n}i {ts}"
                )
                lines.append(
                    f"BATTERY,car={args.car} "
                    f"voltage_v={12.6 + 0.4 * math.sin(t / 30.0):.2f},seq={n}i {ts}"
                )
                if not args.no_gps and t >= next_gps:
                    next_gps += 1.0
                    lines.append(gps_line(t, ts, args.car, n))

                time.sleep(dt)

            client.publish(f"baja/{args.car}/telemetry", "\n".join(lines).encode(), qos=0)

            # A plausible health record, so the dashboard's status panels
            # have something to show too.
            client.publish(
                f"baja/{args.car}/status",
                f"health,car={args.car} cpu_temp_c={48 + random.gauss(0, 2):.1f},"
                f"rsrp={-95 + random.gauss(0, 6):.1f},"
                f"points_sent={n * 4}i,spool_files=0i,"
                # The GNSS panel reads these, so publish them here too -- or
                # that panel stays empty and reads like a broken query.
                f"gps_fix=1i,gps_sats=9i,gps_hdop=0.9,"
                f"gps_points={int(t)}i,gps_errors=0i,gps_fix_age_s=0.5"
                f" {time.time_ns()}".encode(),
                qos=1,
            )
    except KeyboardInterrupt:
        client.publish(f"baja/{args.car}/lwt", "offline", qos=1, retain=True)
        time.sleep(0.3)
        client.loop_stop()
        print(f"\nstopped after {n} samples")


if __name__ == "__main__":
    main()
