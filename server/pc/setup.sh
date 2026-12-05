#!/usr/bin/env bash
# setup.sh - one-time setup for the PC server: MQTT accounts.
#
#   cd server/pc && cp .env.example .env && $EDITOR .env && ./setup.sh
#
# Run it from Git Bash on Windows. Idempotent: rerun it after adding a car.
#
# There are no certificates to generate here. The car reaches this machine over
# Tailscale, which already encrypts the transport -- see the header of
# docker-compose.pc.yml for why that is the whole story and what the passwords
# and ACL are still doing.

set -euo pipefail
cd "$(dirname "$0")"

[[ -f .env ]] || { echo "create .env from .env.example first" >&2; exit 1; }

# An unfilled .env is byte-identical to the template. This is worth its own
# error because the failure it prevents is silent and expensive: docker compose
# would read the blank values and initialise InfluxDB's volume with an empty
# admin token, and DOCKER_INFLUXDB_INIT_* only applies on a volume's FIRST boot
# -- so fixing .env afterwards does not fix the database.
if cmp -s .env .env.example; then
  echo "ERROR: server/pc/.env is still an unfilled copy of .env.example." >&2
  echo "  Fill in the secrets before running this. Generate them with:" >&2
  echo "    openssl rand -base64 24 | tr -d '/+='" >&2
  exit 1
fi
# shellcheck disable=SC1091
set -a; source .env; set +a

for v in MQTT_TELEGRAF_PASSWORD MQTT_CAR1_PASSWORD MQTT_PIT_PASSWORD; do
  [[ -n "${!v:-}" ]] || { echo "$v is empty in .env -- generate one with: openssl rand -base64 24" >&2; exit 1; }
done

# mosquitto_passwd comes from the image, so nothing has to be installed on
# Windows for this to work.
# Git Bash reports /c/Users/... but Docker Desktop wants C:/Users/... . `pwd -W`
# gives the Windows form and only exists on Git Bash, so fall back to $PWD
# everywhere else. MSYS_NO_PATHCONV stops Git Bash rewriting the CONTAINER
# path (/m) into a Windows one on the way past.
HOSTDIR="$(pwd -W 2>/dev/null || pwd)"
mqtt_user() {  # mqtt_user <name> <password>
  MSYS_NO_PATHCONV=1 docker run --rm -v "${HOSTDIR}:/m" eclipse-mosquitto:2 \
    mosquitto_passwd -b /m/passwd "$1" "$2"
}

# If `docker compose up` was run before this script, Docker will have created a
# DIRECTORY called passwd where the bind mount expected a file, and Mosquitto
# will fail to start with a confusing config error. Catch that here.
if [[ -d passwd ]]; then
  echo "ERROR: 'passwd' is a directory." >&2
  echo "  Docker created it because the stack was started before setup.sh ran." >&2
  echo "  Fix:  docker compose -f docker-compose.pc.yml down" >&2
  echo "        rmdir passwd  (or delete it in Explorer), then rerun ./setup.sh" >&2
  exit 1
fi

if [[ ! -f passwd ]]; then
  echo ">> creating MQTT accounts"
  : > passwd
else
  echo ">> passwd exists; updating the three standard accounts in place"
fi

mqtt_user telegraf "$MQTT_TELEGRAF_PASSWORD"
mqtt_user car1     "$MQTT_CAR1_PASSWORD"
mqtt_user pit      "$MQTT_PIT_PASSWORD"

echo ">> accounts in passwd:"
cut -d: -f1 passwd | sed 's/^/     /'

# --- Video: TAILSCALE_IP ---------------------------------------------------
# MediaMTX must advertise an address other tailnet machines can send WebRTC
# media to, and inside Docker it cannot discover it (mediamtx.pc.yml, "WHY
# BLACK VIDEO"). This PC's Tailscale IP never changes, so find it once here
# rather than hand the user a placeholder to paste. Only ever ADDS or FILLS the
# one line -- nothing else in .env is touched.
if [[ -z "${TAILSCALE_IP:-}" ]]; then
  TS_IP=$(tailscale ip -4 2>/dev/null | head -1 | tr -d '\r' || true)
  if [[ "$TS_IP" =~ ^100\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    if grep -q '^TAILSCALE_IP=' .env; then
      sed -i "s/^TAILSCALE_IP=.*/TAILSCALE_IP=$TS_IP/" .env
    else
      printf '\n# This PC'"'"'s Tailscale IPv4, for MediaMTX (added by setup.sh)\nTAILSCALE_IP=%s\n' "$TS_IP" >> .env
    fi
    echo ">> TAILSCALE_IP=$TS_IP written to .env (video: WebRTC media address)"
  else
    echo ">> WARN: TAILSCALE_IP is empty and \`tailscale ip -4\` gave nothing usable."
    echo "   The Camera panel will work only in a browser on THIS PC until you add"
    echo "   TAILSCALE_IP=<100.x.y.z> to .env (Tailscale tray icon -> This device)."
  fi
else
  echo ">> TAILSCALE_IP=$TAILSCALE_IP (video)"
fi

cat <<EOF

Done. Next:

  docker compose -f docker-compose.pc.yml up -d
  ../influx/provision.sh --pc

Then on the Pi, in /etc/baja-agent.yaml (or car/config/agent.local.yaml):

  mqtt:
    host: <this machine's Tailscale name, e.g. baja-server>
    port: 1883
    username: car1
    password: <MQTT_CAR1_PASSWORD>

Video (docs/MANUAL.md Part 14): the mediamtx service starts with the rest.
If the stack was already running, pick up the new service with the same
  docker compose -f docker-compose.pc.yml up -d
and the car's camera appears on the Grafana dashboard's Camera panel.

To add car2 later: add a block for it in ../mosquitto/acl, then
  docker run --rm -v "\$PWD:/m" eclipse-mosquitto:2 \\
    mosquitto_passwd -b /m/passwd car2 THEPASSWORD
  docker compose -f docker-compose.pc.yml restart mosquitto
EOF
