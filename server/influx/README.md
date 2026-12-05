# server/influx/ — the database, as code

Everything here builds and maintains the InfluxDB side of the server. The reasoning, the schema,
the sizing numbers and the retention argument are in **Part 10 of
[`../../docs/MANUAL.md`](../../docs/MANUAL.md)**; this is just the machinery.

| File | What it does |
|---|---|
| `provision.sh` | Creates both buckets, validates and registers the downsampling task, mints two scoped read-only tokens. Idempotent — re-run it any time. |
| `tasks/downsample-1s.flux` | Raw → 1 Hz mean/min/max. Edit here, then re-run `provision.sh` to push the change. |
| `backfill.sh` | Re-aggregates a wider window after a link outage longer than the task's 6 h lookback. |

```bash
cd server
./influx/provision.sh          # after docker compose up -d  (--pc is the default)
./influx/backfill.sh 7d        # only when a long outage backfilled late
```

Two things that are easy to get wrong and expensive to discover later:

- **Never tag a measured value.** `car` and `session` are tags because they are small closed sets.
  A tag holding an rpm reading creates a series per distinct rpm and takes the database down.
- **The task's lookback is 6 hours, not one.** The car backfills spooled data at its *original*
  timestamps, so a task that only reads the window it just missed silently never aggregates
  anything that arrived late. `to()` overwrites rather than duplicates, which is what makes the
  overlap free.
