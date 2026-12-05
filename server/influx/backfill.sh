#!/usr/bin/env bash
# backfill.sh - re-run the downsample over a wider window than the hourly task.
#
#     ./influx/backfill.sh --pc 7d     # re-aggregate the last 7 days
#     ./influx/backfill.sh --pc 2026-08-01T00:00:00Z
#     ./influx/backfill.sh --dev 7d    # against the bench rehearsal stack
#
# --pc targets the PC + Tailscale server (server/pc/) -- the one in use. With a
# part-time server this script matters MORE than it did in the cloud design: a
# car that spools a whole Saturday and backfills on Sunday evening drops points
# far outside any six-hour window, so the hourly task never aggregates them.
# Run it once after any long backfill.
#
# When you need this: the task looks back 6 h on every tick, which covers any
# link outage the car's spool replays within that window. A longer outage - a
# whole test day with no signal, replayed over pit Wi-Fi that evening - drops
# points into windows the task has already passed. Nothing is lost (they are in
# the raw bucket), they just never got aggregated. This fixes that.
#
# Safe to run any time and as often as you like: to() overwrites a point with
# the same measurement + tags + field + timestamp, so re-aggregating a period
# that was already aggregated changes nothing.

set -euo pipefail
cd "$(dirname "$0")/.."          # server/

# --pc is the default; the Oracle stack now lives in _old/ and cannot be
# brought up from here.
MODE=pc
case "${1:-}" in
  --pc)  MODE=pc;  shift ;;
  --dev) MODE=dev; shift ;;
esac

RANGE="${1:-7d}"
ORG=polibaja
TASK_FILE=influx/tasks/downsample-1s.flux

# Compose derives the project name from the invocation directory, so -p is
# pinned here for the same reason it is in provision.sh: without it `exec`
# addresses a project that has no containers in it.
if [[ $MODE == pc ]]; then
  COMPOSE=(docker compose -p pc -f pc/docker-compose.pc.yml)
  [[ -f pc/.env ]] || { echo "no server/pc/.env" >&2; exit 1; }
  # shellcheck disable=SC1091
  set -a; source pc/.env; set +a
fi
if [[ $MODE == dev ]]; then
  COMPOSE=(docker compose -p dev -f dev/docker-compose.dev.yml)
  INFLUX_TOKEN=baja-dev-token-change-me
fi
[[ -n "${INFLUX_TOKEN:-}" ]] || { echo "INFLUX_TOKEN is empty" >&2; exit 1; }

# A duration gets a leading '-' (relative to now); an RFC3339 timestamp does not.
if [[ "$RANGE" =~ ^[0-9]+[smhdw]$ ]]; then START="-$RANGE"; else START="$RANGE"; fi

echo ">> re-aggregating from $START"
echo "   (this can take a while over a long range; it is doing the task's work by hand)"

# Same script the task runs, minus the task options, with the range widened.
BODY=$(grep -v '^option task' "$TASK_FILE" | sed "s/range(start: -6h)/range(start: $START)/")

"${COMPOSE[@]}" exec -T -e "INFLUX_TOKEN=$INFLUX_TOKEN" -e "INFLUX_ORG=$ORG" \
  influxdb influx query --org "$ORG" "$BODY" >/dev/null

echo ">> done. Spot-checking the oldest end of the range:"
rows=$("${COMPOSE[@]}" exec -T -e "INFLUX_TOKEN=$INFLUX_TOKEN" -e "INFLUX_ORG=$ORG" \
  influxdb influx query --org "$ORG" \
  'from(bucket:"telemetry_1s") |> range(start: '"$START"') |> limit(n:5)' 2>/dev/null | grep -c . || true)
if [[ "$rows" -gt 1 ]]; then
  echo "   ok      telemetry_1s has data over that range"
else
  echo "   EMPTY   nothing aggregated - is there raw data in that window at all?"
fi
