// downsample-1s.flux - raw telemetry -> 1 Hz mean/min/max, kept forever.
//
// Created by ../provision.sh; edit here and re-run that script to update it.
//
// WHY THE LOOKBACK IS SIX HOURS AND NOT `task.every`
// --------------------------------------------------
// The obvious task reads `range(start: -task.every)` - the window it just
// missed. That is wrong for this project. Design rule 2 says local disk is the
// source of truth and the network is best-effort: when 4G drops, the agent
// spools to disk and replays later AT THE ORIGINAL TIMESTAMPS. Those points
// land in a window that already passed, so a task looking only at the last
// five minutes silently never aggregates them.
//
// So: run hourly, but re-read the last six hours every time. `to()` overwrites
// a point with the same measurement + tags + field + timestamp, which makes
// re-processing idempotent rather than duplicative. Each point is written ~6
// times over its life; at ~690 points/s that is nothing.
//
// A link outage longer than six hours needs ../backfill.sh with a wider range.
//
// WHY THE TYPE FILTER
// -------------------
// DBC enum signals are published as strings, and mean() on a string column
// fails the whole task - not just that series. Filtering by value type keeps
// one enum in the DBC from silently stopping all downsampling.

import "types"

option task = {name: "baja-downsample-1s", every: 1h, offset: 5m}

src =
    from(bucket: "telemetry")
        |> range(start: -6h)
        // health is agent diagnostics, not vehicle data - it stays raw only
        |> filter(fn: (r) => r._measurement != "health")
        // seq is a gap-detection counter; its mean is meaningless
        |> filter(fn: (r) => r._field != "seq")
        |> filter(fn: (r) =>
            types.isType(v: r._value, type: "float") or types.isType(v: r._value, type: "int"))
        |> toFloat()

// The aggregate goes in the FIELD NAME (rpm_mean), not in a tag. _field is
// already part of the group key, so to() writes it correctly with no regrouping
// dance - and `rpm_mean` reads better in Grafana than `rpm` filtered by agg.
avg =
    src
        |> aggregateWindow(every: 1s, fn: mean, createEmpty: false)
        |> map(fn: (r) => ({r with _field: r._field + "_mean"}))

lo =
    src
        |> aggregateWindow(every: 1s, fn: min, createEmpty: false)
        |> map(fn: (r) => ({r with _field: r._field + "_min"}))

hi =
    src
        |> aggregateWindow(every: 1s, fn: max, createEmpty: false)
        |> map(fn: (r) => ({r with _field: r._field + "_max"}))

union(tables: [avg, lo, hi])
    |> to(bucket: "telemetry_1s", org: "polibaja")
