#!/usr/bin/env python3
"""frames_selfcheck.py -- prove the STM32 bench-node firmware against the DBC,
with no STM32, no CAN hardware and no Pi. Runs on the PC in ~5 s.

What it checks, and why each one exists:

  1. IDs     every BF_ID_* in baja_frames.h is a message in car/baja_bench.dbc, and
             every DBC message is sent by exactly one node.
  2. rates   the node schedules in baja_node.c match BUS_RATES_HZ in
             tools/can_forge.py, so the agent's decimation sees the same input.
  3. frames  baja_frames.c, compiled for the PC with the noise off, produces
             bytes that cantools decodes to what can_forge.py would have
             forged at the same instant (within 2 LSB), with the DBC's DLC.
  4. nodes   baja_node.c itself, against a stub HAL: A and B send at the right
             rates, never more than one frame per millisecond, DIAGNOSTICS
             leaves at k*1000+17 ms carrying uptime k, and B -- booted 1.234 s
             later -- locks its lap clock to A's through its own CAN filter.

Needs gcc and: pip install cantools python-can
Usage (repo root or anywhere):  python3 car/firmware/host/frames_selfcheck.py
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
FW = os.path.dirname(HERE)
CAR = os.path.dirname(FW)
INC = os.path.join(FW, "Core", "Inc")
SRC = os.path.join(FW, "Core", "Src")
DBC = os.path.join(CAR, "baja_bench.dbc")

sys.path.insert(0, os.path.join(CAR, "tools"))
import cantools  # noqa: E402
import can_forge  # noqa: E402

can_forge.random.gauss = lambda mu, sigma: mu      # the forge, noiseless

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {what}")
    if not ok:
        FAILS.append(what)


def gcc(out: str, sources: list[str], extra: list[str]) -> None:
    cmd = ["gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", *extra,
           "-I", INC, *sources, "-o", out, "-lm"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr)
        raise SystemExit(f"FAIL: compile {os.path.basename(out)}")


def expected(db, msg_id: int, t: float, uptime: int) -> dict:
    msg = db.get_message_by_frame_id(msg_id)
    s = can_forge.scene(t)
    return can_forge.full_signals(msg, can_forge.signals_for(msg.name, t, s, uptime))


def compare(db, msg_id: int, data: bytes, t: float, uptime: int) -> str | None:
    msg = db.get_message_by_frame_id(msg_id)
    if len(data) != msg.length:
        return f"{msg.name}: DLC {len(data)} != DBC {msg.length}"
    got = db.decode_message(msg_id, data, decode_choices=False)
    exp = expected(db, msg_id, t, uptime)
    for sig in msg.signals:
        tol = 2 * abs(sig.scale) + 1e-9
        if abs(float(got[sig.name]) - float(exp[sig.name])) > tol:
            return (f"{msg.name}.{sig.name} at t={t:.3f}: got {got[sig.name]}, "
                    f"forge {exp[sig.name]:.4f}")
    return None


def main() -> int:
    db = cantools.database.load_file(DBC)
    by_id = {m.frame_id: m for m in db.messages}

    # ---------------------------------------------------------------- 1. IDs
    print("1. frame IDs vs baja_bench.dbc")
    hdr = open(os.path.join(INC, "baja_frames.h"), encoding="utf-8").read()
    bf_ids = {name: int(v, 16) for name, v in
              re.findall(r"#define\s+BF_ID_(\w+)\s+0x([0-9A-Fa-f]+)u", hdr)}
    for name, fid in sorted(bf_ids.items(), key=lambda kv: kv[1]):
        m = by_id.get(fid)
        check(m is not None and m.name == name, f"BF_ID_{name} = 0x{fid:03X} is {m.name if m else 'NOT IN THE DBC'}")
    missing = [m.name for m in db.messages if m.frame_id not in bf_ids.values()]
    check(not missing, f"every DBC message has a BF_ID ({', '.join(missing) or 'none missing'})")

    # -------------------------------------------------------------- 2. rates
    print("2. node schedules vs can_forge BUS_RATES_HZ")
    node_c = open(os.path.join(SRC, "baja_node.c"), encoding="utf-8").read()
    tables = {}
    for node in ("a", "b"):
        body = re.search(r"slots_%s\[\]\s*=\s*\{(.*?)\};" % node, node_c, re.S).group(1)
        tables[node] = [(n, int(p)) for n, p in re.findall(r"\{\s*BF_ID_(\w+),\s*(\d+),", body)]
    sent = Counter(n for rows in tables.values() for n, _ in rows)
    for m in db.messages:
        check(sent[m.name] == 1, f"{m.name} scheduled on exactly one node (found {sent[m.name]})")
    for node, rows in tables.items():
        for name, period in rows:
            want = can_forge.BUS_RATES_HZ.get(name, can_forge.DEFAULT_RATE_HZ)
            check(abs(1000.0 / period - want) < 1e-9, f"node {node.upper()} {name}: {1000 // period} Hz, forge {want} Hz")

    with tempfile.TemporaryDirectory() as tmp:
        # ------------------------------------------------------ 3. frames
        print("3. baja_frames.c bytes vs cantools + can_forge (noise off)")
        exe = os.path.join(tmp, "frames_host")
        gcc(exe, [os.path.join(HERE, "frames_host.c"), os.path.join(SRC, "baja_frames.c")],
            ["-DBAJA_NO_NOISE"])
        out = subprocess.run([exe], capture_output=True, text=True, check=True).stdout.split("\n")
        n, errs = 0, []
        for line in filter(None, out):
            f = line.split()
            t, fid, dlc = float(f[0]), int(f[1]), int(f[2])
            data = bytes(int(b, 16) for b in f[3:3 + dlc])
            e = compare(db, fid, data, t, int(t))
            n += 1
            if e:
                errs.append(e)
        check(not errs, f"{n} frames over a 594 s lap decode to the forge's values" +
              (f" -- first: {errs[0]} ({len(errs)} bad)" if errs else ""))
        # the noisy build must compile too -- it is the one that is flashed
        gcc(os.path.join(tmp, "frames_noisy"),
            [os.path.join(HERE, "frames_host.c"), os.path.join(SRC, "baja_frames.c")], [])
        check(True, "noisy build (the one flashed) compiles with -Wall -Wextra -Werror")

        # ------------------------------------------------------- 4. nodes
        print("4. baja_node.c scheduler + B's clock sync, on a stub HAL")
        sim = os.path.join(tmp, "node_sim")
        gcc(sim, [os.path.join(HERE, "node_sim.c"), os.path.join(SRC, "baja_node.c"),
                  os.path.join(SRC, "baja_frames.c")],
            ["-DBAJA_NO_NOISE", "-I", os.path.join(HERE, "stub")])
        dur, offset = 20000, 1234
        a_log = os.path.join(tmp, "a.log")
        with open(a_log, "w") as fp:
            subprocess.run([sim, "A", str(dur)], stdout=fp, stderr=subprocess.DEVNULL, check=True)
        b_out = subprocess.run([sim, "B", str(dur - offset), str(offset), a_log],
                               capture_output=True, text=True, check=True).stdout

        def parse(text):
            rows = []
            for line in text.split("\n"):
                p = line.split()
                if len(p) >= 4 and p[0] == "TX":
                    rows.append((int(p[1]), int(p[2]), bytes(int(b, 16) for b in p[4:4 + int(p[3])])))
            return rows

        a_rows, b_rows = parse(open(a_log).read()), parse(b_out)
        for label, rows, names in (("A", a_rows, [n for n, _ in tables["a"]]),
                                   ("B", b_rows, [n for n, _ in tables["b"]])):
            ids_seen = {by_id[i].name for _, i, _ in rows}
            check(ids_seen == set(names), f"node {label} sends only {', '.join(sorted(names))}")
            lo, hi = 5000, 15000
            win = Counter(by_id[i].name for tk, i, _ in rows if lo <= tk < hi)
            for name in names:
                want = can_forge.BUS_RATES_HZ[name] * (hi - lo) / 1000
                check(abs(win[name] - want) <= 1, f"node {label} {name}: {win[name]} frames in 10 s (want {want:.0f})")
            per_ms = Counter(tk for tk, _, _ in rows)
            check(max(per_ms.values()) <= 1, f"node {label}: at most 1 frame per ms (max {max(per_ms.values())}; bxCAN has 3 mailboxes)")

        diag = [(tk, d) for tk, i, d in a_rows if by_id[i].name == "DIAGNOSTICS"]
        phase_ok = all(tk % 1000 == 17 for tk, _ in diag)
        up_ok = all(int.from_bytes(d[4:8], "little") == tk // 1000 for tk, d in diag)
        check(phase_ok and up_ok, f"DIAGNOSTICS at k*1000+17 ms carrying uptime k ({len(diag)} frames)")

        errs = [e for tk, i, d in a_rows if tk >= 2000
                for e in [compare(db, i, d, tk / 1000.0, tk // 1000)] if e]
        check(not errs, f"node A frames match the forge on A's clock" + (f" -- {errs[0]}" if errs else ""))

        # The first DIAGNOSTICS B can see is the first one sent after B's
        # controller started, i.e. after B's own first transmission.
        b_start = min(tk for tk, _, _ in b_rows)
        first_sync = min((tk - offset for tk, _ in diag if tk - offset >= b_start), default=None)
        after = [(tk, i, d) for tk, i, d in b_rows if first_sync is not None and tk > first_sync + 1]
        errs = [e for tk, i, d in after
                for e in [compare(db, i, d, (tk + offset) / 1000.0, 0)] if e]
        check(bool(after) and not errs,
              f"node B, booted {offset} ms after A, matches the forge on A's clock after its first sync "
              f"({len(after)} frames)" + (f" -- {errs[0]}" if errs else ""))

    print()
    if FAILS:
        print(f"FAILED: {len(FAILS)} check(s)")
        return 1
    print("ALL CHECKS PASSED -- the firmware packs baja_bench.dbc (v0.2) and forges can_forge's lap")
    return 0


if __name__ == "__main__":
    sys.exit(main())
