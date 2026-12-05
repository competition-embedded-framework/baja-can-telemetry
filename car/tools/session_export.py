#!/usr/bin/env python3
"""
session_export.py - list, check and export the on-card session archive.

The agent keeps a copy of everything it publishes, one directory per session
(docs/MANUAL.md Part 11.7):

    /data/sessions/<session>/manifest.json
    /data/sessions/<session>/seg-000001.lp.gz ...   (and one plain seg-N.lp being written)

Stdlib only, so it runs on the Pi (installed as /opt/baja/session_export.py) and
on the PC after the sessions have been copied across:

    python3 session_export.py list                       # every session, one line each
    python3 session_export.py verify <session>           # is it intact? exit 1 if not
    python3 session_export.py export <session> -o s.lp   # ONE file, ready for InfluxDB
    python3 session_export.py export <session> -o s.lp.gz

    --dir DIR  where the sessions are (default /data/sessions, or $BAJA_SESSIONS)

`<session>` is the directory name, or any unambiguous prefix of it, or `latest`.

What `export` writes is InfluxDB line protocol -- the payloads the agent
published, interleaved, with a short `#` comment header. Load it with:

    influx write --bucket telemetry --precision ns --file s.lp

(timestamps are the capture times, so it lands in the right place on the graph).
A torn last line (a power cut mid-write) and any malformed line are dropped and
counted, never passed on: InfluxDB rejects a whole write over one bad line.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

DEFAULT_DIR = os.environ.get("BAJA_SESSIONS", "/data/sessions")
SEG_RE = re.compile(r"^seg-(\d+)\.lp(\.gz)?$")


# --------------------------------------------------------------------------
# reading
# --------------------------------------------------------------------------


def find_sessions(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and (p / "manifest.json").exists()
                  or p.is_dir() and any(p.glob("seg-*")))


def resolve(root: Path, name: str) -> Path:
    sessions = find_sessions(root)
    if not sessions:
        sys.exit(f"no sessions under {root}")
    if name == "latest":
        return max(sessions, key=lambda p: (manifest(p).get("started_epoch_ns") or 0, p.name))
    exact = [p for p in sessions if p.name == name]
    if exact:
        return exact[0]
    pref = [p for p in sessions if p.name.startswith(name)]
    if len(pref) == 1:
        return pref[0]
    if not pref:
        sys.exit(f"no session named or starting with {name!r} in {root}")
    sys.exit("ambiguous: " + ", ".join(p.name for p in pref))


def manifest(d: Path) -> dict:
    try:
        return json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def segments(d: Path) -> list[Path]:
    """Segment files in order. If a segment exists both plain and gzipped, the
    gzip is the complete one (the plain file is only removed after it is sealed)."""
    by_no: dict[int, Path] = {}
    for f in sorted(d.iterdir()):
        m = SEG_RE.match(f.name)
        if not m:
            continue
        n = int(m.group(1))
        if n not in by_no or f.name.endswith(".gz"):
            by_no[n] = f
    return [by_no[n] for n in sorted(by_no)]


def read_segment(path: Path):
    """Yield (line_bytes, complete). `complete` is False only for a torn last line.
    Raises OSError / EOFError out of a damaged gzip -- callers report it."""
    opener = gzip.open if path.name.endswith(".gz") else open
    with opener(path, "rb") as fh:
        pending = b""
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            pending += chunk
            *lines, pending = pending.split(b"\n")
            for ln in lines:
                yield ln, True
        if pending:
            yield pending, False


_UNESC_SPACE = re.compile(rb"(?<!\\) ")


def parse_line(ln: bytes):
    """Cheap structural check of one line-protocol line.
    Returns (measurement, ts_ns) or None if it is malformed."""
    if not ln or ln[:1] == b"#":
        return None
    # The timestamp is whatever follows the LAST space; measurement+tags end at the
    # FIRST unescaped space. A string field may hold spaces, so it is the middle.
    rest, _, ts = ln.strip().rpartition(b" ")
    m = _UNESC_SPACE.search(rest)
    if not rest or m is None:
        return None
    head, fields = rest[: m.start()], rest[m.end():]
    if not head or b"=" not in fields or not ts.isdigit():
        return None
    meas = re.split(rb"(?<!\\),", head, maxsplit=1)[0]
    if not meas:
        return None
    return meas.decode("utf-8", "replace"), int(ts)


def scan(d: Path):
    """Walk a whole session. Returns a report dict; also used by export."""
    rep = {"segments": [], "lines": 0, "bad": 0, "bad_examples": [], "torn": 0, "damaged": [],
           "per_measurement": Counter(), "t_min": None, "t_max": None}
    for seg in segments(d):
        n_ok = n_bad = 0
        torn = False
        try:
            for ln, complete in read_segment(seg):
                if not complete:
                    torn = True
                    rep["torn"] += 1
                    continue
                if not ln:
                    continue
                if ln[:1] == b"#":
                    continue
                p = parse_line(ln)
                if p is None:
                    n_bad += 1
                    rep["bad"] += 1
                    if len(rep["bad_examples"]) < 3:
                        rep["bad_examples"].append(f"{seg.name}: {ln[:80]!r}")
                    continue
                n_ok += 1
                rep["per_measurement"][p[0]] += 1
                t = p[1]
                rep["t_min"] = t if rep["t_min"] is None else min(rep["t_min"], t)
                rep["t_max"] = t if rep["t_max"] is None else max(rep["t_max"], t)
        except (OSError, EOFError) as exc:
            rep["damaged"].append(f"{seg.name}: {exc}")
        rep["lines"] += n_ok
        rep["segments"].append({"name": seg.name, "lines": n_ok, "bad": n_bad, "torn": torn})
    return rep


# --------------------------------------------------------------------------
# formatting
# --------------------------------------------------------------------------


def iso(ns: int | None) -> str:
    if ns is None:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ns / 1e9)) + "Z"


def dur(a: int | None, b: int | None) -> str:
    if a is None or b is None:
        return "-"
    s = int((b - a) / 1e9)
    return f"{s // 3600}h{(s % 3600) // 60:02d}m{s % 60:02d}s" if s >= 3600 else f"{s // 60}m{s % 60:02d}s"


def size_of(d: Path) -> int:
    return sum(f.stat().st_size for f in d.iterdir() if f.is_file())


def mb(n: int) -> str:
    return f"{n / 1e6:.1f} MB"


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------


def segment_stats(path: Path):
    """(lines, first_ts, last_ts) read from a segment file, plain or gzip.

    Used for the segments the manifest has not accounted for: the one still being
    written, and the one a later boot sealed after a power cut (its manifest row
    has no line count, because the agent that wrote it never got to close it)."""
    n, first, last = 0, None, None
    try:
        for ln, complete in read_segment(path):
            if not complete or not ln or ln[:1] == b"#":
                continue  # torn tail / comment
            n += 1
            p = parse_line(ln)
            if p:
                first = p[1] if first is None else first
                last = p[1]
    except (OSError, EOFError):
        pass
    return n, first, last


def cmd_list(args) -> int:
    root = Path(args.dir)
    sessions = find_sessions(root)
    if not sessions:
        print(f"no sessions under {root}")
        return 0
    print(f"{'session':<28} {'started (UTC)':<21} {'duration':<10} {'lines':>9} {'size':>9} {'seg':>3}  clean  ntp@start")
    for d in sessions:
        m = manifest(d)
        rows = {r.get("name"): r for r in (m.get("segments") or [])}
        lines = 0
        t0 = t1 = None
        live = False
        for seg in segments(d):
            row = rows.get(seg.name)
            if row and row.get("closed") and row.get("lines") is not None:
                lines += row["lines"]  # sealed and counted by the agent that wrote it
                a, b = row.get("t_first_ns"), row.get("t_last_ns")
            else:  # open, or sealed by a later boot after a power cut: read the file
                if not seg.name.endswith(".gz"):
                    live = True
                n, a, b = segment_stats(seg)
                lines += n
            t0 = a if t0 is None else (t0 if a is None else min(t0, a))
            t1 = b if t1 is None else (t1 if b is None else max(t1, b))
        clean = {True: "yes", False: "NO"}.get(m.get("clean_shutdown"), "?") + ("*" if live and m.get("clean_shutdown") is False else "")
        ntp = {True: "yes", False: "NO", None: "?"}[m.get("ntp_synced_at_start")]
        print(f"{d.name:<28} {m.get('started_utc', '-').replace('T', ' ')[:20]:<21} {dur(t0, t1):<10} "
              f"{lines:>9} {mb(size_of(d)):>9} {len(segments(d)):>3}  {clean:<5}  {ntp}")
    print("\n(* = a segment is still open: being written now, or left by a power cut)")
    return 0


def cmd_verify(args) -> int:
    d = resolve(Path(args.dir), args.session)
    m = manifest(d)
    rep = scan(d)
    problems: list[str] = []
    warns: list[str] = []

    print(f"session   {d.name}")
    print(f"car       {m.get('car', '?')}   host {m.get('host', '?')}")
    print(f"started   {m.get('started_utc', '?')}   ended {m.get('ended_utc') or '(never recorded)'}")
    print(f"data      {iso(rep['t_min'])}  ->  {iso(rep['t_max'])}   ({dur(rep['t_min'], rep['t_max'])})")
    print(f"lines     {rep['lines']}   in {len(rep['segments'])} segment(s), {mb(size_of(d))} on disk")
    top = ", ".join(f"{k} {v}" for k, v in rep["per_measurement"].most_common(12))
    print(f"by name   {top or '-'}")

    nums = [int(SEG_RE.match(s['name']).group(1)) for s in rep["segments"]]
    if nums and nums != list(range(nums[0], nums[0] + len(nums))):
        problems.append(f"gap in segment numbering: {nums}")
    if rep["bad"]:
        problems.append(f"{rep['bad']} malformed line(s), e.g. " + "; ".join(rep["bad_examples"]))
    for dmg in rep["damaged"]:
        problems.append("damaged segment: " + dmg)
    if rep["torn"]:
        warns.append(f"{rep['torn']} torn last line (a power cut mid-write) -- dropped on export")
    if m.get("clean_shutdown") is False:
        warns.append("the agent did not stop cleanly (power cut or crash): the tail may be missing")
    if m.get("recovered_after_unclean_stop"):
        warns.append("a later boot sealed this session's open segment")
    if m.get("ntp_synced_at_start") is False:
        up = m.get("uptime_s_at_start")
        warns.append("the clock was NOT synchronised when the session began"
                     + (f" (Pi up {up:.0f} s): the first ~60 s of timestamps may be early by the car's off-time"
                        if isinstance(up, (int, float)) else ""))
    tot = m.get("totals") or {}
    if tot.get("dropped_batches"):
        problems.append(f"the agent dropped {tot['dropped_batches']} batch(es) before they reached the card")
    if tot.get("errors"):
        warns.append(f"the archive logged {tot['errors']} write error(s)")
    man_rows = {r.get("name"): r for r in (m.get("segments") or [])}
    for s in rep["segments"]:
        r = man_rows.get(s["name"])
        if r and r.get("closed") and r.get("lines") is not None and r["lines"] != s["lines"] + s["bad"]:
            problems.append(f"{s['name']}: manifest says {r['lines']} lines, file has {s['lines'] + s['bad']}")

    for w in warns:
        print("  warn   ", w)
    for p in problems:
        print("  PROBLEM", p)
    ok = not problems
    print("RESULT   " + ("OK" if ok else "NOT OK") + ("" if not warns else f"  ({len(warns)} warning(s))"))
    return 0 if ok else 1


def cmd_export(args) -> int:
    d = resolve(Path(args.dir), args.session)
    m = manifest(d)
    out = Path(args.output or f"{d.name}.lp")
    segs = segments(d)
    if not segs:
        sys.exit(f"{d.name}: no segments to export")
    opener = gzip.open if out.name.endswith(".gz") else open
    dropped = 0
    written = 0
    t_min = t_max = None
    damaged: list[str] = []
    # ONE pass. A session still being written keeps growing, so a count taken
    # before the copy would be wrong; the counts go in a closing comment instead.
    with opener(out, "wb") as fh:
        if not args.no_header:
            head = [
                f"# baja session export: {d.name}",
                f"# car={m.get('car', '?')} host={m.get('host', '?')} started={m.get('started_utc', '?')}"
                f" clean_shutdown={m.get('clean_shutdown')} ntp_synced_at_start={m.get('ntp_synced_at_start')}",
                f"# exported {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} from {len(segs)} segment(s)",
                f"# load: influx write --bucket telemetry --precision ns --file {out.name}",
            ]
            fh.write(("\n".join(head) + "\n").encode())
        for seg in segs:
            try:
                for ln, complete in read_segment(seg):
                    if not ln or ln[:1] == b"#":
                        continue
                    p = parse_line(ln) if complete else None
                    if p is None:
                        dropped += 1  # a torn last line, or a malformed one
                        continue
                    fh.write(ln + b"\n")
                    written += 1
                    t = p[1]
                    t_min = t if t_min is None else min(t_min, t)
                    t_max = t if t_max is None else max(t_max, t)
            except (OSError, EOFError) as exc:
                damaged.append(f"{seg.name}: {exc}")
                print(f"warning: {seg.name} is damaged after the lines already written ({exc})", file=sys.stderr)
        if not args.no_header:
            fh.write(f"# end: {written} lines, data {iso(t_min)} -> {iso(t_max)}, "
                     f"dropped {dropped} torn/malformed\n".encode())
    if not written:
        out.unlink(missing_ok=True)
        sys.exit(f"{d.name}: no valid lines to export")
    print(f"{out}  {written} lines, {mb(out.stat().st_size)}  (dropped {dropped} torn/malformed)")
    return 1 if damaged else 0


def main() -> int:
    ap = argparse.ArgumentParser(description="List, check and export the on-card session archive.")
    ap.add_argument("--dir", default=DEFAULT_DIR, help=f"sessions directory (default {DEFAULT_DIR})")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="one line per session").set_defaults(fn=cmd_list)
    v = sub.add_parser("verify", help="check a session is intact (exit 1 if not)")
    v.add_argument("session", help="session name, unambiguous prefix, or 'latest'")
    v.set_defaults(fn=cmd_verify)
    e = sub.add_parser("export", help="merge a session into one line-protocol file")
    e.add_argument("session", help="session name, unambiguous prefix, or 'latest'")
    e.add_argument("-o", "--output", help="output file (a .gz suffix compresses it)")
    e.add_argument("--no-header", action="store_true", help="omit the '#' comment header")
    e.set_defaults(fn=cmd_export)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
