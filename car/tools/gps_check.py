#!/usr/bin/env python3
"""
gps_check.py - does GNSS actually work on this Pi?

    sudo python3 tools/gps_check.py              # wait up to 120 s for a fix
    sudo python3 tools/gps_check.py --seconds 300
    sudo python3 tools/gps_check.py --watch      # keep printing, Ctrl-C to stop
    sudo python3 tools/gps_check.py --raw        # dump the NMEA it is reading

Same shape as modem_setup.sh: it checks the things that can be wrong in the
order they can be wrong, and ends with a gate. It changes nothing except
enabling ModemManager's location gathering, which is idempotent.

WHY sudo: ModemManager's location API is polkit-protected. Without root,
`--location-get` fails with an authorisation error that reads nothing like a
permission problem.

WHY THIS EXISTS: "no points on the map" has at least six causes spread over
three machines - no antenna, no sky, ModemManager location not enabled, the
agent's gps block disabled, Telegraf, the Grafana query. This settles the
first four on the Pi, in one command, before anyone opens a browser.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time

# The NMEA parser lives in the agent, so this tool and the agent can never
# disagree about what a sentence means. Works from the repo (car/tools/) and
# from the installed copy (/opt/baja).
for _cand in (
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "/opt/baja",
):
    if os.path.isfile(os.path.join(_cand, "baja_agent.py")):
        sys.path.insert(0, _cand)
        break

try:
    from baja_agent import ModemManagerGnss, parse_nmea, plausible  # noqa: E402
except ImportError as exc:  # pragma: no cover
    print(f"cannot import baja_agent.py ({exc})")
    print("run this from the car/ directory, or after install.sh has run")
    sys.exit(2)

G, R, Y, B, Z = "\033[32m", "\033[31m", "\033[33m", "\033[1m", "\033[0m"


def say(m: str) -> None:
    print(f"\n{B}>> {m}{Z}")


def ok(m: str) -> None:
    print(f"   {G}ok{Z}   {m}")


def bad(m: str) -> None:
    print(f"   {R}FAIL{Z} {m}")


def warn(m: str) -> None:
    print(f"   {Y}warn{Z} {m}")


def mmcli(*args: str, timeout: float = 10.0) -> tuple[int, str, str]:
    try:
        p = subprocess.run(
            ["mmcli", *args], capture_output=True, text=True, timeout=timeout
        )
        return p.returncode, p.stdout, p.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", str(exc)


def main() -> int:
    ap = argparse.ArgumentParser(description="GNSS check for the SIM7600 HAT")
    ap.add_argument("--seconds", type=int, default=120,
                    help="how long to wait for a first fix (default 120)")
    ap.add_argument("--modem", default="any", help="ModemManager modem index")
    ap.add_argument("--watch", action="store_true",
                    help="keep printing fixes until Ctrl-C")
    ap.add_argument("--raw", action="store_true",
                    help="also print the NMEA sentences being parsed")
    args = ap.parse_args()

    # ---------------------------------------------------------------- 1
    say("ModemManager")
    if not shutil.which("mmcli"):
        bad("mmcli is not installed")
        print("     sudo apt install -y modemmanager")
        return 1
    ok("mmcli present")

    if os.geteuid() != 0:
        warn("not running as root -- --location-get is polkit-protected and")
        print("     will probably fail with an authorisation error. Use sudo.")

    rc, out, _ = mmcli("-L")
    if rc != 0 or "Modem" not in out:
        bad("ModemManager sees no modem")
        print("     the HAT may not have powered on -- with the PWR jumper on D6")
        print("     the module needs a PWRKEY pulse, which baja-modem.service does")
        print("     at boot. Check:  journalctl -t baja-modem -b")
        print("     and:             lsusb | grep 1e0e")
        return 1
    ok("modem present")

    # ---------------------------------------------------------------- 2
    say("location sources")
    rc, out, err = mmcli("-m", args.modem, "--location-status")
    if rc != 0:
        bad(f"--location-status failed: {err.strip().splitlines()[-1] if err.strip() else rc}")
        return 1
    enabled_line = ""
    for ln in out.splitlines():
        if "enabled" in ln.lower():
            enabled_line += ln
    if "gps-nmea" in enabled_line:
        ok("gps-nmea is enabled")
    else:
        warn("gps-nmea is NOT enabled -- enabling it now")
        rc, _, err = mmcli("-m", args.modem,
                           "--location-enable-gps-nmea", "--location-enable-gps-raw")
        if rc != 0:
            bad(f"could not enable location: {err.strip()}")
            print("     this is what tools/modem_setup.sh does; try running that first")
            return 1
        ok("enabled (this does not persist a reboot -- modem_setup.sh sets it each time)")

    # ---------------------------------------------------------------- 3
    say(f"waiting up to {args.seconds}s for a fix")
    print("   A COLD START TAKES 30-90 s OUTDOORS WITH CLEAR SKY.")
    print("   INDOORS IT WILL NEVER FIX. If you are at a desk, this is expected:")
    print("   take the antenna to a window or outside before concluding anything")
    print("   is broken. Check the GNSS antenna is on the GNSS connector, not the")
    print("   LTE one -- they are the same IPEX plug and swap silently.")
    print()

    src = ModemManagerGnss(args.modem)
    deadline = time.monotonic() + args.seconds
    first = None
    last_report = 0.0

    while True:
        try:
            fields = src.read()
        except Exception as exc:  # noqa: BLE001
            bad(f"read failed: {exc}")
            print("     'couldn't find modem' -> the module dropped off USB")
            print("     authorisation / not permitted -> rerun with sudo")
            return 1

        if args.raw:
            rc2, out2, _ = mmcli("-J", "-m", args.modem, "--location-get")
            try:
                blk = ModemManagerGnss._gps_block(json.loads(out2))
                for s in (blk.get("nmea") or [])[:6]:
                    print("     " + str(s))
            except Exception:  # noqa: BLE001
                pass

        got_fix = fields is not None and not fields.get("_nofix")

        if got_fix:
            if first is None:
                first = fields
                ok(f"FIX after {args.seconds - int(deadline - time.monotonic())}s")
            lat, lon = fields["lat"], fields["lon"]
            print(f"     {lat:.7f}, {lon:.7f}   "
                  f"sats={fields.get('sats','?')} hdop={fields.get('hdop','?')} "
                  f"alt={fields.get('alt_m','?')} "
                  f"speed={fields.get('speed_kmh',0):.1f} km/h")
            if not args.watch:
                break
        else:
            now = time.monotonic()
            if now - last_report >= 5.0:
                last_report = now
                d = fields or {}
                print(f"     searching... sats={d.get('sats', 0)} "
                      f"hdop={d.get('hdop', '-')}  "
                      f"({int(deadline - now)}s left)")

        if not args.watch and time.monotonic() > deadline:
            break
        time.sleep(1.0)

    # ---------------------------------------------------------------- 4
    say("gate")
    if first is None:
        bad(f"no fix in {args.seconds}s")
        print()
        print("   symptom -> first thing to check")
        print("   sats stays 0        antenna. Is it plugged into GNSS, not LTE?")
        print("                       Is it outdoors? A window is a poor second best.")
        print("   sats 3-5, no fix    give it longer -- a cold almanac takes minutes.")
        print("                       Rerun with --seconds 300.")
        print("   read failed         see docs/MANUAL.md Part 7.6.")
        return 1

    if not plausible(first["lat"], first["lon"]):
        bad(f"implausible position {first['lat']}, {first['lon']}")
        return 1

    ok(f"position {first['lat']:.7f}, {first['lon']:.7f}")
    hdop = first.get("hdop")
    if hdop is None:
        warn("no HDOP reported")
    elif hdop <= 2.0:
        ok(f"HDOP {hdop} (good)")
    elif hdop <= 5.0:
        warn(f"HDOP {hdop} -- usable, but the track will look noisy")
    else:
        warn(f"HDOP {hdop} -- poor. More sky, or wait for more satellites.")

    print()
    print(f"{G}GATE PASSED{Z} -- GNSS works. Next: set gps.enabled true in")
    print("/etc/baja-agent.yaml (it is the default) and restart the agent:")
    print("    sudo systemctl restart baja-agent")
    print("    journalctl -u baja-agent -b | grep -i gnss")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\ninterrupted")
        sys.exit(130)
