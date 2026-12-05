#!/usr/bin/env python3
"""
agent_selfcheck.py - run the agent's CAN reader against a synthetic bus.

No vcan, no root, no broker, no hardware: it swaps `can.Bus` for a stub that
replays one encoded frame per DBC message, then checks that the reader thread
survives and that frames come out decoded.

Why this exists: on Python 3.13 (Raspberry Pi OS Trixie) the reader thread died
instantly with `TypeError: '_thread._ThreadHandle' object is not callable`,
because 3.13 added an instance attribute `_handle` to threading.Thread that
shadowed the reader's `_handle()` method. The agent still logged "agent up" and
"MQTT connected", so from the outside it looked like it was working. A check
that actually asserts frames come out the other end catches that class of bug in
two seconds.

  cd car && python3 tools/agent_selfcheck.py
"""

from __future__ import annotations

import os
import queue
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CAR = os.path.dirname(HERE)
sys.path.insert(0, CAR)

import can  # noqa: E402
import cantools  # noqa: E402

import baja_agent as agent  # noqa: E402

DBC = os.path.join(CAR, "baja.dbc")


def build_frames(db):
    """One valid frame per message, every signal at mid-range."""
    out = []
    for m in db.messages:
        values = {
            s.name: ((s.minimum + s.maximum) / 2 if s.minimum is not None else 0)
            for s in m.signals
        }
        out.append((m.frame_id, m.encode(values, scaling=True, padding=True)))
    return out


def main() -> int:
    db = cantools.database.load_file(DBC)
    frames = build_frames(db)
    # Malformed frames mixed into the stream: a module sending a short DLC, and
    # an empty one. cantools raises DecodeError for these, which is NOT a
    # ValueError -- uncaught it killed the reader thread (found 2026-10-12 with
    # the v0.3 rear-module DBC). The check below is that the thread survives.
    frames += [(fid, data[:4]) for fid, data in frames[:1]]
    frames += [(fid, b"") for fid, _ in frames[:1]]
    print(f"DBC: {len(db.messages)} messages, {len(frames)} frames forged")

    class FakeBus:
        def __init__(self, *a, **kw):
            self.i = 0

        def recv(self, timeout=None):
            fid, data = frames[self.i % len(frames)]
            self.i += 1
            time.sleep(0.002)
            return can.Message(
                arbitration_id=fid, data=data, is_extended_id=False,
                timestamp=time.time(),
            )

        def shutdown(self):
            pass

    agent.can.Bus = FakeBus

    errors: list[str] = []
    threading.excepthook = lambda a: errors.append(
        f"{a.thread.name}: {a.exc_type.__name__}: {a.exc_value}"
    )

    q: queue.Queue = queue.Queue(maxsize=5000)
    stop = threading.Event()
    reader = agent.Reader(
        {"interface": "vcan0", "dbc": DBC, "default_rate_hz": 50}, q, stop
    )
    reader.start()
    time.sleep(2.0)
    stop.set()
    reader.join(timeout=3)

    print(f"python {sys.version.split()[0]}")
    print(f"thread errors: {errors or 'none'}")
    print(f"samples decoded: {q.qsize()}")

    if errors:
        print("\nFAIL - the reader thread raised. The agent would log 'agent up' "
              "and then silently publish nothing.")
        return 1
    if q.qsize() == 0:
        print("\nFAIL - reader survived but decoded nothing. Check the DBC.")
        return 1

    s = q.get()
    pretty = ", ".join(
        f"{k}={v:.1f}" if isinstance(v, float) else f"{k}={v}"
        for k, v in list(s.fields.items())[:4]
    )
    print(f"first sample: {s.measurement} {pretty}")
    print("\nok - reader thread healthy and decoding")
    return 0


if __name__ == "__main__":
    sys.exit(main())
