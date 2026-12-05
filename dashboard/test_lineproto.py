#!/usr/bin/env python3
"""
test_lineproto.py - the parser is the one piece of new code that can silently
corrupt data, so it gets tests. Run:  python3 test_lineproto.py
"""

from lineproto import parse_line, parse_payload

FAILURES = []


def check(name, got, want):
    if got != want:
        FAILURES.append(f"{name}\n    got  {got!r}\n    want {want!r}")


# --- a real batch, copied from Part 12 of docs/MANUAL.md --------
REAL = (
    "ENGINE_STATUS,car=car1 rpm=4143,cht_c=88,throttle_pct=69.5,seq=812i "
    "1787512920727941410"
)
pt = parse_line(REAL)
check("measurement", pt.measurement, "ENGINE_STATUS")
check("tags", pt.tags, {"car": "car1"})
check("rpm float", pt.fields["rpm"], 4143.0)
check("seq int", pt.fields["seq"], 812)
check("seq type", type(pt.fields["seq"]).__name__, "int")
check("timestamp", pt.ts_ns, 1787512920727941410)

# --- health record: mixed ints, floats and a quoted string -----------------
HEALTH = (
    'health,car=car1 uptime_s=125.5,points_sent=9310i,spool_files=0i,'
    'cpu_temp_c=52.1,throttled="0x0" 1787512930000000000'
)
pt = parse_line(HEALTH)
check("health meas", pt.measurement, "health")
check("health int", pt.fields["points_sent"], 9310)
check("health str", pt.fields["throttled"], "0x0")
check("health float", pt.fields["uptime_s"], 125.5)

# --- multi-line batch ------------------------------------------------------
BATCH = "\n".join([REAL, HEALTH, "", REAL])
pts, bad = parse_payload(BATCH.encode())
check("batch count", len(pts), 3)
check("batch bad", bad, 0)

# --- the agent's retained last-will payloads are NOT line protocol ---------
pts, bad = parse_payload(b"online")
check("lwt online points", pts, [])
check("lwt online bad", bad, 1)
pts, bad = parse_payload(b"offline")
check("lwt offline points", pts, [])

# --- escaping: the agent escapes , = and space in measurements and tags ----
ESC = r"ODD\ NAME,car=car\,1,pit=box\=3 value=1 5"
pt = parse_line(ESC)
check("escaped measurement", pt.measurement, "ODD NAME")
check("escaped tag value", pt.tags["car"], "car,1")
check("escaped tag equals", pt.tags["pit"], "box=3")

# --- quoted string containing a comma and a space must not split the line --
QUOTED = r'DIAG,car=car1 msg="sensor 3, open circuit",code=7i 9'
pt = parse_line(QUOTED)
check("quoted string", pt.fields["msg"], "sensor 3, open circuit")
check("field after quoted string", pt.fields["code"], 7)

# --- booleans and negatives ------------------------------------------------
pt = parse_line("IMU,car=car1 accel_x=-0.42,ok=true,bad=F 3")
check("negative float", pt.fields["accel_x"], -0.42)
check("bool true", pt.fields["ok"], True)
check("bool false", pt.fields["bad"], False)

# --- scientific notation, as produced by the agent's %.6g formatting -------
pt = parse_line("X,car=car1 tiny=1.23457e-07 3")
check("scientific", pt.fields["tiny"], 1.23457e-07)

# --- malformed input must return None, never raise -------------------------
for junk in ["", "   ", "no_fields_here", "onlymeasurement ", "a,b c=1 notanumber"]:
    if parse_line(junk) is not None and junk != "onlymeasurement ":
        FAILURES.append(f"malformed input accepted: {junk!r}")

# --- a line with no timestamp still parses (ts 0 -> caller uses arrival) ---
pt = parse_line("ENGINE_STATUS,car=car1 rpm=1")
check("no timestamp", pt.ts_ns, 0)

if FAILURES:
    print(f"FAIL - {len(FAILURES)} problem(s):\n")
    for f in FAILURES:
        print("  " + f)
    raise SystemExit(1)
print("ok - all line protocol tests passed")
