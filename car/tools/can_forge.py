#!/usr/bin/env python3
"""
can_forge.py - forge realistic CAN frames onto a (virtual) CAN bus.

Loads the DBC, synthesises physically-plausible signal values that move like a
car on track, encodes them into real CAN frames with cantools, and sends them
on a SocketCAN interface (vcan0 by default). baja_agent.py then reads, decodes
and decimates them EXACTLY as it would read the real car -- so this exercises
the whole on-car code path with no hardware and no server dependency.

Why this instead of `cangen`: cangen sends random IDs and random bytes, which
mostly do not match the DBC and decode to nonsense. This sends valid frames for
every message in the DBC, with values that look like a lap, so the dashboards
downstream show something believable and decimation has real high-rate data to
thin out.

  bench (needs `sudo modprobe vcan` + vcan0 up first):
      python3 can_forge.py --channel vcan0

  dry run, no SocketCAN needed -- print decoded frames to the terminal:
      python3 can_forge.py --bus virtual --print --duration 5

  slower, quieter, for a gentle soak:
      python3 can_forge.py --channel vcan0 --rate-scale 0.25

!! NEVER point --channel at can0 in the vehicle. The telemetry module is
   listen-only by design; this tool WRITES to the bus. vcan only. !!
"""

from __future__ import annotations

import argparse
import math
import os
import random
import sys
import time

import can
import cantools

# Per-message forge rate ON THE BUS, in Hz. Deliberately HIGHER than the
# agent's publish caps in agent.yaml, so that when you run the agent you can
# watch decimation actually thin the stream (e.g. IMU_ACCEL forged at 100 Hz,
# published at 25).
#
# A message missing from this table is not an error -- it forges at
# DEFAULT_RATE_HZ. That is what keeps the tool working when the DBC changes.
BUS_RATES_HZ = {
    "WHEEL_SPEED": 100,
    "IMU_ACCEL": 100,
    "IMU_GYRO": 100,
    "ENGINE_STATUS": 50,
    "BRAKE_PRESSURE": 50,
    "BATTERY": 2,
    "DIAGNOSTICS": 1,
}
DEFAULT_RATE_HZ = 10


def clamp(v, lo, hi):
    if lo is not None and v < lo:
        return lo
    if hi is not None and v > hi:
        return hi
    return v


def scene(t: float) -> dict:
    """Shared latent state of a fake lap at time t seconds.

    One coherent story drives every message, so wheel speed, rpm, brake
    pressure and longitudinal g all move together the way they would on a
    real car -- much more useful for eyeballing a dashboard than independent
    sine waves per signal.

    `throttle` and `steer` are no longer signals on the bus (there is no TPS
    and no steering angle sensor on the car), but they are kept here as
    LATENT state because they are what makes the channels that DO exist move
    together: throttle drives rpm and longitudinal g, steering drives lateral
    g and yaw rate. Delete them and the IMU stops agreeing with the brakes.
    """
    phase = math.sin(t / 9.0)                      # the accel/brake cycle
    speed = max(0.0, 30 + 22 * phase + 4 * math.sin(t / 2.3))   # km/h
    throttle = clamp(55 + 45 * math.sin(t / 9.0 + 0.3), 0, 100)
    braking = max(0.0, -math.sin(t / 9.0 + 0.3)) * 90           # bar-ish
    steer = 180 * math.sin(t / 6.0) + 30 * math.sin(t / 1.7)    # deg
    steer_rate = 30 * math.cos(t / 6.0) + 17.6 * math.cos(t / 1.7)   # deg/s
    lat_g = clamp(steer / 720.0 * 1.4 * (speed / 40.0), -1.6, 1.6)
    long_g = clamp(0.25 * math.cos(t / 9.0) * (1 if throttle > 50 else -1)
                   - braking / 300.0, -1.5, 1.2)
    # Rotation rates, vehicle axes. Yaw follows the steering; roll follows the
    # RATE of steering (the chassis leans as load transfers, not while it is
    # already leaning); pitch follows the rate of longitudinal g (dive under
    # braking, squat on power). Terrain adds a fast common-mode shake.
    shake = math.sin(t * 11.0)
    yaw_rate = steer / 4.0
    roll_rate = steer_rate * 0.6 + 12.0 * shake
    pitch_rate = -55.0 * (math.sin(t / 9.0 + 0.3)) * 0.15 + 9.0 * shake
    return dict(speed=speed, throttle=throttle, braking=braking,
                steer=steer, lat_g=lat_g, long_g=long_g,
                yaw_rate=yaw_rate, roll_rate=roll_rate, pitch_rate=pitch_rate)


def signals_for(name: str, t: float, s: dict, uptime: float) -> dict:
    """Physical signal values for one message. Unknown messages fall back to
    mid-range in full_signals() below, so a changed DBC still forges cleanly."""
    g = random.gauss
    if name == "ENGINE_STATUS":
        return dict(
            rpm=1500 + s["speed"] * 70 + s["throttle"] * 8 + g(0, 40),
            # Burns a tank in ~2 h from 85%, and never reaches 0 -- a fuel
            # channel pinned at 0 for the back half of a soak test teaches
            # nobody anything about the gauge.
            fuel_pct=max(4.0, 85.0 - t / 90.0),
        )
    if name == "WHEEL_SPEED":
        # One instrumented wheel. Slightly noisier than the latent speed, the
        # way a hall sensor on a Baja wheel actually reads.
        return dict(speed_kmh=max(0.0, s["speed"] + g(0, 0.4)))
    if name == "IMU_ACCEL":
        return dict(accel_x=s["long_g"] + g(0, 0.03),
                    accel_y=s["lat_g"] + g(0, 0.03),
                    accel_z=1.0 + g(0, 0.05))
    if name == "IMU_GYRO":
        # Noisier than the accelerometers, as a MEMS gyro is.
        return dict(gyro_x=s["roll_rate"] + g(0, 2.0),
                    gyro_y=s["pitch_rate"] + g(0, 2.0),
                    gyro_z=s["yaw_rate"] + g(0, 1.5))
    if name == "BRAKE_PRESSURE":
        return dict(front_bar=s["braking"] + g(0, 1),
                    rear_bar=s["braking"] * 0.8 + g(0, 1))
    if name == "BATTERY":
        return dict(voltage_v=13.2 + 0.3 * math.sin(t / 3.0) + g(0, 0.05))
    if name == "DIAGNOSTICS":
        # mostly clean; blip a fault bit occasionally so the panel isn't dead
        return dict(fault_flags=(1 if int(t) % 37 == 0 else 0),
                    ecu_uptime_s=int(uptime))
    return {}


def full_signals(msg, provided: dict) -> dict:
    """Fill every signal the message defines, clamped to its DBC range, so
    cantools.encode never raises for an out-of-range value."""
    out = {}
    for sig in msg.signals:
        if sig.name in provided:
            v = provided[sig.name]
        elif sig.minimum is not None and sig.maximum is not None:
            v = (sig.minimum + sig.maximum) / 2.0
        else:
            v = 0
        out[sig.name] = clamp(v, sig.minimum, sig.maximum)
    return out


def main() -> int:
    p = argparse.ArgumentParser(description="Forge realistic CAN frames from a DBC.")
    p.add_argument("--dbc", default=os.path.join(os.path.dirname(__file__), "..", "baja_bench.dbc"),
                   help="path to the DBC (default: ../baja_bench.dbc, the v0.2 signal set the bench speaks)")
    p.add_argument("--channel", default="vcan0", help="SocketCAN channel (default vcan0)")
    p.add_argument("--bus", choices=["socketcan", "virtual"], default="socketcan",
                   help="'virtual' = in-process bus, needs no vcan (for dry runs)")
    p.add_argument("--duration", type=float, default=0.0,
                   help="seconds to run, 0 = until Ctrl-C")
    p.add_argument("--rate-scale", type=float, default=1.0,
                   help="multiply every message rate (0.25 = quarter speed)")
    p.add_argument("--only", default="", help="comma-separated message names to send")
    p.add_argument("--print", action="store_true", dest="do_print",
                   help="decode and print each frame as it's sent")
    args = p.parse_args()

    db = cantools.database.load_file(args.dbc)

    if args.channel == "can0":
        print("REFUSING to forge onto can0 -- that is the car's bus and the "
              "module is listen-only. Use vcan0.", file=sys.stderr)
        return 2

    wanted = {n.strip() for n in args.only.split(",") if n.strip()}
    now = time.monotonic()
    schedule = []   # [message, period_s, next_due]
    for m in db.messages:
        if wanted and m.name not in wanted:
            continue
        rate = BUS_RATES_HZ.get(m.name, DEFAULT_RATE_HZ) * max(args.rate_scale, 0.001)
        schedule.append([m, 1.0 / rate, now])

    if not schedule:
        print("no messages selected", file=sys.stderr)
        return 2

    if args.bus == "virtual":
        bus = can.Bus(interface="virtual", channel="forge")
    else:
        bus = can.Bus(interface="socketcan", channel=args.channel)

    print(f"forging {len(schedule)} message types onto {args.channel} "
          f"({args.bus}); rate-scale {args.rate_scale}. Ctrl-C to stop.")

    t0 = time.monotonic()
    sent = 0
    last_report = t0
    try:
        while True:
            now = time.monotonic()
            t = now - t0
            if args.duration and t >= args.duration:
                break
            s = scene(t)
            for entry in schedule:
                msg, period, due = entry
                if now < due:
                    continue
                data = full_signals(msg, signals_for(msg.name, t, s, t))
                try:
                    payload = msg.encode(data, scaling=True, padding=True)
                except cantools.database.EncodeError as exc:
                    print(f"  encode {msg.name}: {exc}", file=sys.stderr)
                    entry[2] = now + period
                    continue
                bus.send(can.Message(arbitration_id=msg.frame_id,
                                     is_extended_id=False, data=payload))
                sent += 1
                if args.do_print:
                    dec = db.decode_message(msg.frame_id, payload)
                    pretty = " ".join(f"{k}={float(v):.2f}" for k, v in dec.items())
                    print(f"  {msg.name:<17} {pretty}")
                # advance without drift; if we fell badly behind, resync
                entry[2] = due + period
                if entry[2] < now - period:
                    entry[2] = now + period
            if now - last_report >= 5.0:
                print(f"  ... {sent} frames sent ({sent / max(t, 1e-9):.0f}/s)")
                last_report = now
            time.sleep(0.001)
    except KeyboardInterrupt:
        pass
    finally:
        bus.shutdown()
    print(f"\ndone: {sent} frames forged over {time.monotonic() - t0:.1f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
