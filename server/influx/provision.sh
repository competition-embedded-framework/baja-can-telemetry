#!/usr/bin/env bash
# provision.sh - build the database the car's data lands in.
#
# Run on the Oracle instance after `docker compose up -d`, from server/:
#
#     ./influx/provision.sh
#
# Against the PC + Tailscale server (server/pc/) -- the one actually in use:
#
#     ./influx/provision.sh --pc
#
# Or against the local four-container rehearsal stack (server/dev/), which needs
# no .env and no TLS:
#
#     ./influx/provision.sh --dev
#
# Same buckets, same Flux, same task in both. That is the point: every way this
# script can fail surfaces on the bench instead of over SSH to Oracle.
#
# Idempotent: run it again after editing the task, or after rebuilding the
# instance from scratch. It creates nothing twice.
#
# What it makes:
#   bucket  telemetry      30 d   raw - every sample the car ships
#   bucket  telemetry_1s   never  1 Hz mean/min/max, kept for the life of the team
#   task    baja-downsample-1s    fills the second from the first, hourly
#   token   baja-readonly         read both buckets - safe to hand a subteam
#   token   baja-grafana          read both buckets - for the Grafana datasource
#
# The 30 d / forever split is the whole design in one line. Raw data answers
# "what happened in that corner" and you need it for weeks, not years. 1 Hz
# aggregates answer "is the CVT running hotter than last season" and you need
# those forever. Keeping raw forever buys almost nothing and costs you every
# query that spans a season.

set -euo pipefail
cd "$(dirname "$0")/.."          # server/

ORG=polibaja
RAW_BUCKET=telemetry
LONG_BUCKET=telemetry_1s
RAW_RETENTION=30d
TASK_NAME=baja-downsample-1s
TASK_FILE=influx/tasks/downsample-1s.flux

# --pc is the default: the Oracle stack it used to target now lives in _old/
# and cannot be brought up from here at all.
MODE=pc
case "${1:-}" in
  --dev) MODE=dev; shift ;;
  --pc)  MODE=pc;  shift ;;
  -h|--help) sed -n '2,40p' "$0"; exit 0 ;;
  "") ;;
  *) echo "unknown argument: $1 (expected --pc, --dev, or nothing)" >&2; exit 1 ;;
esac

if [[ $MODE == pc ]]; then
  # The PC + Tailscale server. This is the one in use.
  COMPOSE=(docker compose -p pc -f pc/docker-compose.pc.yml)
  [[ -f pc/.env ]] || { echo "no server/pc/.env - copy pc/.env.example and fill it in first" >&2; exit 1; }
  # shellcheck disable=SC1091
  set -a; source pc/.env; set +a
  [[ -n "${INFLUX_TOKEN:-}" ]] || { echo "INFLUX_TOKEN is empty in pc/.env" >&2; exit 1; }
  echo ">> PC server mode"
fi
if [[ $MODE == dev ]]; then
  # The dev stack's admin token is hardcoded in dev/docker-compose.dev.yml on
  # purpose - it is a plaintext bench broker on a LAN, and having no .env is
  # what makes the rehearsal one command. If you change it there, change it
  # here; the two must match or every influx call below returns 401.
  # -p dev is not cosmetic (and the same applies to -p pc above). Compose
  # derives the project name from the directory it is invoked in, so
  # `docker compose -f dev/...` from server/ would address project "server"
  # while `up -d` run from server/dev/ created project "dev" - and `exec` would
  # report "no such service: influxdb" with four healthy containers sitting
  # right there. Pin the name on both sides.
  COMPOSE=(docker compose -p dev -f dev/docker-compose.dev.yml)
  INFLUX_TOKEN=baja-dev-token-change-me
  echo ">> DEV MODE - provisioning the local rehearsal stack, NOT production"
fi
[[ -f "$TASK_FILE" ]] || { echo "missing $TASK_FILE" >&2; exit 1; }

# Every influx call goes through the container with the admin token in the
# ENVIRONMENT, not on the command line - otherwise it lands in `ps` output and
# in the shell history of whoever runs this.
inf() {
  "${COMPOSE[@]}" exec -T -e "INFLUX_TOKEN=$INFLUX_TOKEN" -e "INFLUX_ORG=$ORG" \
    influxdb influx "$@"
}

echo ">> waiting for influxdb"
for i in $(seq 1 30); do
  inf ping >/dev/null 2>&1 && break
  [[ $i -eq 30 ]] && { echo "influxdb never answered - check '${COMPOSE[*]} logs influxdb'" >&2; exit 1; }
  sleep 2
done

# JSON + python3 rather than awk on column positions: the CLI's table layout has
# changed between releases, and a silently-wrong bucket id here would point the
# read tokens at nothing at all.
find_id() {   # reads a --json listing on stdin, prints the id whose name matches $1
  python3 -c "
import json,sys
want = sys.argv[1]
try:
    rows = json.load(sys.stdin)
except Exception:
    rows = []
if isinstance(rows, dict): rows = [rows]
print(next((r['id'] for r in rows if r.get('name') == want), ''))
" "$1"
}

# --- raw bucket ------------------------------------------------------------
# DOCKER_INFLUXDB_INIT_* creates this on FIRST boot only, so set retention
# explicitly here too. Then this script is also correct on an instance somebody
# already brought up by hand.
echo ">> raw bucket: $RAW_BUCKET ($RAW_RETENTION)"
RAW_ID=$(inf bucket list --json 2>/dev/null | find_id "$RAW_BUCKET")
if [[ -z "$RAW_ID" ]]; then
  inf bucket create --name "$RAW_BUCKET" --retention "$RAW_RETENTION" >/dev/null
  RAW_ID=$(inf bucket list --json | find_id "$RAW_BUCKET")
  echo "   created ($RAW_ID)"
else
  inf bucket update --id "$RAW_ID" --retention "$RAW_RETENTION" >/dev/null
  echo "   exists ($RAW_ID), retention set to $RAW_RETENTION"
fi

# --- long-term bucket ------------------------------------------------------
echo ">> long-term bucket: $LONG_BUCKET (no expiry)"
LONG_ID=$(inf bucket list --json 2>/dev/null | find_id "$LONG_BUCKET")
if [[ -z "$LONG_ID" ]]; then
  inf bucket create --name "$LONG_BUCKET" --retention 0 >/dev/null
  LONG_ID=$(inf bucket list --json | find_id "$LONG_BUCKET")
  echo "   created ($LONG_ID)"
else
  inf bucket update --id "$LONG_ID" --retention 0 >/dev/null
  echo "   exists ($LONG_ID)"
fi

# --- prove the Flux BEFORE registering it as a task ------------------------
# A task with a syntax error or a type error registers happily and then fails
# silently every hour, in a log nobody reads. Running the body as a plain query
# first turns that into an error you see now. It is not a dry run: the body
# ends in to(), so this also backfills the last six hours immediately.
echo ">> running the downsample body once (validates the Flux and backfills 6 h)"
if ! inf query --org "$ORG" "$(grep -v '^option task' "$TASK_FILE")" >/dev/null; then
  echo "   FAILED - fix $TASK_FILE before continuing; the task was NOT created" >&2
  exit 1
fi
echo "   ok"

# --- downsampling task -----------------------------------------------------
echo ">> task: $TASK_NAME"
TID=$(inf task list --json 2>/dev/null | find_id "$TASK_NAME")
if [[ -z "$TID" ]]; then
  inf task create - < "$TASK_FILE" >/dev/null
  TID=$(inf task list --json | find_id "$TASK_NAME")
  echo "   created ($TID)"
else
  inf task update --id "$TID" - < "$TASK_FILE" >/dev/null
  echo "   updated in place ($TID)"
fi

# --- scoped read tokens ----------------------------------------------------
# The admin token in .env can delete every bucket you own. It must never be
# pasted into a Grafana datasource or a subteam's notebook.
existing=$(inf auth list --json 2>/dev/null | python3 -c "
import json,sys
try: rows=json.load(sys.stdin)
except Exception: rows=[]
print(' '.join(r.get('description','') for r in rows))")
for desc in baja-readonly baja-grafana; do
  if [[ " $existing " == *" $desc "* ]]; then
    echo ">> token $desc exists (delete it in the Influx UI to rotate)"
  else
    tok=$(inf auth create --description "$desc" \
            --read-bucket "$RAW_ID" --read-bucket "$LONG_ID" --json \
          | python3 -c "import json,sys;print(json.load(sys.stdin)['token'])")
    echo ">> token $desc created:"
    echo "   $tok"
    echo "   ^ copy this now; Influx will not show it again."
  fi
done

# --- verify, here, rather than printing commands to re-type -------------------
# These used to be copy-pasteable hints. They are run inline instead because a
# Flux query is full of double quotes, and getting one intact through cmd.exe,
# PowerShell and bash is three different escaping rules -- PowerShell silently
# strips the inner quotes and you get `undefined identifier telemetry`, which
# reads like missing data and is not. The script already has a shell that works.
echo
echo ">> verifying"

raw_rows=$(inf query --org "$ORG" \
  'from(bucket:"'"$RAW_BUCKET"'") |> range(start:-5m) |> count()' 2>/dev/null | grep -c . || true)
if [[ "$raw_rows" -gt 1 ]]; then
  echo "   ok      raw data in $RAW_BUCKET over the last 5 min"
else
  echo "   EMPTY   no raw data in $RAW_BUCKET over the last 5 min"
  echo "           start the forger + agent, or car/tools/fake_publisher.py, then rerun"
fi

agg_rows=$(inf query --org "$ORG" \
  'from(bucket:"'"$LONG_BUCKET"'") |> range(start:-6h) |> limit(n:5)' 2>/dev/null | grep -c . || true)
if [[ "$agg_rows" -gt 1 ]]; then
  echo "   ok      aggregates present in $LONG_BUCKET"
else
  echo "   EMPTY   nothing in $LONG_BUCKET yet"
  echo "           expected if the raw bucket was empty when the downsample ran above"
fi

CC="${COMPOSE[*]}"
TOK_HINT="--token $INFLUX_TOKEN"
cat <<EOF

If the task later stops producing, it tells you why in its own log:

  $CC exec -T influxdb influx task log list $TOK_HINT --task-id $TID
EOF
