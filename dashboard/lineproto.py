#!/usr/bin/env python3
"""
lineproto.py - parse the InfluxDB line protocol that baja_agent.py publishes.

The agent's MQTT payload IS line protocol (see CLAUDE.md). That was chosen so
Telegraf needed zero glue code; it costs us a parser here instead, which is
~120 lines and has no dependencies. The trade is worth it: the agent, the
Streamlit dashboard and any future Telegraf/InfluxDB stack all consume the
exact same bytes, so nothing on the car has to change if we add a server later.

One payload = one MQTT message = many lines (the agent batches at 5 Hz).
One line looks like:

    ENGINE_STATUS,car=car1 rpm=4143,fuel_pct=69.5,seq=812i 1787512920727941410
    \_________/ \_______/ \____________________________/ \________________/
     measurement   tags                fields               nanosecond epoch

Escaping rules we must honour, because the agent applies them (see esc_tag /
esc_meas in baja_agent.py): commas, equals signs and spaces inside a
measurement or tag are backslash-escaped, and string field values are
double-quoted with \" and \\ escapes inside.
"""

from __future__ import annotations

from typing import Any, NamedTuple

__all__ = ["Point", "parse_line", "parse_payload"]


class Point(NamedTuple):
    measurement: str
    tags: dict[str, str]
    fields: dict[str, Any]
    ts_ns: int


def _unescape(s: str) -> str:
    out: list[str] = []
    esc = False
    for ch in s:
        if esc:
            out.append(ch)
            esc = False
        elif ch == "\\":
            esc = True
        else:
            out.append(ch)
    if esc:  # trailing lone backslash - keep it rather than silently eating it
        out.append("\\")
    return "".join(out)


def _split(s: str, sep: str) -> list[str]:
    """Split on `sep`, ignoring separators that are backslash-escaped or
    inside a double-quoted string field value."""
    parts: list[str] = []
    cur: list[str] = []
    esc = False
    in_quotes = False
    for ch in s:
        if esc:
            cur.append(ch)
            esc = False
            continue
        if ch == "\\":
            cur.append(ch)
            esc = True
            continue
        if ch == '"':
            in_quotes = not in_quotes
            cur.append(ch)
            continue
        if ch == sep and not in_quotes:
            parts.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
    parts.append("".join(cur))
    return parts


def _value(raw: str) -> Any:
    """Line protocol field value -> Python value."""
    if not raw:
        return None
    if raw[0] == '"':
        return _unescape(raw[1:-1] if raw.endswith('"') and len(raw) > 1 else raw[1:])
    if raw in ("t", "T", "true", "True", "TRUE"):
        return True
    if raw in ("f", "F", "false", "False", "FALSE"):
        return False
    if raw[-1] in "iu":  # integer / unsigned integer
        try:
            return int(raw[:-1])
        except ValueError:
            return raw
    try:
        return float(raw)
    except ValueError:
        return raw  # unparseable - hand it back as text rather than dropping it


def parse_line(line: str) -> Point | None:
    """Parse one record. Returns None for blank lines and anything malformed;
    the caller counts those rather than crashing on a half-written batch."""
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    tokens = _split(line, " ")
    if len(tokens) < 2:
        return None
    key, fieldstr = tokens[0], tokens[1]
    ts_ns = 0
    if len(tokens) >= 3 and tokens[2]:
        try:
            ts_ns = int(tokens[2])
        except ValueError:
            return None

    keyparts = _split(key, ",")
    measurement = _unescape(keyparts[0])
    if not measurement:
        return None
    tags: dict[str, str] = {}
    for kv in keyparts[1:]:
        k, sep, v = kv.partition("=")
        if sep:
            tags[_unescape(k)] = _unescape(v)

    fields: dict[str, Any] = {}
    for kv in _split(fieldstr, ","):
        k, sep, v = kv.partition("=")
        if sep:
            fields[_unescape(k)] = _value(v)
    if not fields:
        return None

    return Point(measurement, tags, fields, ts_ns)


def parse_payload(payload: bytes | str) -> tuple[list[Point], int]:
    """Parse a whole MQTT payload (a batch of lines).

    Returns (points, bad_line_count). Payloads that aren't line protocol at
    all - notably the retained `online` / `offline` strings the agent sets as
    its MQTT last will - yield ([], n) and are the caller's problem to ignore.
    """
    if isinstance(payload, bytes):
        try:
            payload = payload.decode("utf-8")
        except UnicodeDecodeError:
            return [], 1
    points: list[Point] = []
    bad = 0
    for raw in payload.splitlines():
        if not raw.strip():
            continue
        pt = parse_line(raw)
        if pt is None:
            bad += 1
        else:
            points.append(pt)
    return points, bad
