#!/bin/bash
# modem_setup.sh — one-shot bring-up for the SIM7600G-H 4G HAT (B).
#
#   sudo ./modem_setup.sh                      # uses the defaults below
#   sudo ./modem_setup.sh --apn OTHER --apn-user U --apn-pass P
#   sudo ./modem_setup.sh --check-only         # diagnose, change nothing
#
# --check-only deliberately does NOT create the NetworkManager connection, so
# "wwan0 has no IPv4" and the ping failure are EXPECTED in that mode. They are
# not independent faults; there is simply no data context yet.
#
# Several Brazilian carriers require a username and password on the APN as well
# as the name, which is easy to miss because phones fill them in silently. Omit
# them and the modem REGISTERS on the network and then passes no traffic --
# indistinguishable from a wrong APN until you look.
#
# What it does, in order:
#   1. verifies the module enumerated on USB
#   2. switches it into the QMI composition (PID 9001) if it isn't already
#   3. enables GNSS auto-start
#   4. creates the NetworkManager `4g` connection
#   5. enables signal-quality polling
#   6. prints a pass/fail gate
#
# Route metrics are left at NetworkManager's defaults on purpose: Wi-Fi (600)
# beats WWAN (700), so bench work does not spend the SIM allowance. In the car,
# turn Wi-Fi autoconnect off instead. See docs/MANUAL.md Part 6.4.

set -uo pipefail
# NOTE -- never `cmd | grep -q ...` under pipefail: grep -q quits at the first match, `cmd` then gets
# SIGPIPE, and the pipeline reports FAILURE on a race (4 % of runs measured on the Zero 2 W, with a
# few lines of output). Here that would mean a false "module not on USB" at boot. Use
# `grep ... >/dev/null`, which reads all its input.

# Defaults for the SIM the team currently has: a Vivo prepaid data SIM.
# Vivo wants vivo/vivo with PAP or CHAP. Override all three on the command line
# if the SIM changes -- and if you move to an M2M/IoT plan, expect a DIFFERENT
# APN, because an M2M SIM on the consumer APN registers and then refuses to
# route.
APN="zap.vivo.com.br"
APN_USER="vivo"
APN_PASS="vivo"
CHECK_ONLY=0
CON_NAME="${CON_NAME:-4g}"
VID=1e0e
QMI_PID=9001

while [[ $# -gt 0 ]]; do
  case "$1" in
    --apn)        APN="$2"; shift 2 ;;
    --apn-user)   APN_USER="$2"; shift 2 ;;
    --apn-pass)   APN_PASS="$2"; shift 2 ;;
    --no-apn-auth) APN_USER=""; APN_PASS=""; shift ;;
    --check-only) CHECK_ONLY=1; shift ;;
    -h|--help)    sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 1 ;;
  esac
done

[[ $EUID -eq 0 ]] || { echo "run with sudo" >&2; exit 1; }

say()  { printf '\n\033[1m>> %s\033[0m\n' "$*"; }
ok()   { printf '   \033[32mok\033[0m   %s\n' "$*"; }
bad()  { printf '   \033[31mFAIL\033[0m %s\n' "$*"; }
warn() { printf '   \033[33mwarn\033[0m %s\n' "$*"; }

# ---------------------------------------------------------------------
# 1. Enumeration
# ---------------------------------------------------------------------
say "checking USB enumeration"
if ! lsusb | grep -i "${VID}:" >/dev/null; then
  bad "no SimTech device on USB (looking for ${VID}:xxxx)"
  echo "     - is the HAT powered? the Micro-USB carries DATA, not enough power"
  echo "     - is the cable charge-only?"
  echo "     - did the module power on? check the PWR LED / PWRKEY jumper"
  exit 1
fi
CUR_PID=$(lsusb | grep -i "${VID}:" | head -1 | sed -E "s/.*${VID}:([0-9a-f]{4}).*/\1/")
ok "found ${VID}:${CUR_PID}"

# ---------------------------------------------------------------------
# 2. USB composition
# ---------------------------------------------------------------------
# Find the AT port. It is normally ttyUSB2, but that shifts between
# compositions, so probe instead of assuming.
find_at_port() {
  local p
  for p in /dev/ttyUSB2 /dev/ttyUSB3 /dev/ttyUSB1 /dev/ttyUSB0; do
    [[ -e "$p" ]] || continue
    if timeout 3 bash -c "exec 9<>$p; stty -F $p 115200 raw -echo;
                          printf 'AT\r' >&9; head -c 64 <&9" 2>/dev/null | grep OK >/dev/null; then
      echo "$p"; return 0
    fi
  done
  return 1
}

at() {  # at <command> -> prints the response
  local port="$1" cmd="$2"
  exec 9<>"$port"
  stty -F "$port" 115200 raw -echo
  printf '%s\r' "$cmd" >&9
  timeout 5 head -c 256 <&9
  exec 9>&-
}

if [[ "$CUR_PID" != "$QMI_PID" ]]; then
  warn "module is in composition ${CUR_PID}, not QMI (${QMI_PID})"
  if [[ $CHECK_ONLY -eq 1 ]]; then
    echo "     rerun without --check-only to switch it"
  else
    say "switching to QMI composition (module will reboot, ~30 s)"
    systemctl stop ModemManager 2>/dev/null || true
    sleep 2
    AT_PORT=$(find_at_port) || { bad "no AT port responded"; exit 1; }
    ok "AT port is $AT_PORT"
    at "$AT_PORT" "AT+CUSBPIDSWITCH=${QMI_PID},1,1" >/dev/null
    sleep 30
    systemctl start ModemManager
    sleep 10
    lsusb | grep -i "${VID}:${QMI_PID}" >/dev/null \
      && ok "now in QMI composition" \
      || { bad "composition switch did not take -- see §2.2 of the guide"; exit 1; }
  fi
else
  ok "already in QMI composition"
fi

# ---------------------------------------------------------------------
# 3. SIM + GNSS
# ---------------------------------------------------------------------
say "checking SIM and enabling GNSS auto-start"

# Without this check the script sails past a missing ModemManager and every
# later probe silently returns nothing -- which surfaces at the gate as
# "modem state: unknown" and reads like a registration or antenna fault. It is
# not: mmcli simply is not installed. The bench package set does not include
# it, because the bench never needed a modem.
if ! command -v mmcli >/dev/null; then
  bad "ModemManager is not installed (no 'mmcli' on PATH)"
  echo "     sudo apt update && sudo apt install -y modemmanager"
  echo "     sudo systemctl enable --now ModemManager"
  echo "     then rerun this script"
  exit 1
fi

systemctl start ModemManager 2>/dev/null || true
sleep 3

if ! mmcli -L 2>/dev/null | grep Modem >/dev/null; then
  bad "ModemManager is running but sees no modem"
  echo "     the module enumerated on USB, so this is ModemManager not claiming it."
  echo "     check:  systemctl status ModemManager"
  echo "             journalctl -u ModemManager -n 40"
  echo "     a modem still in RNDIS (PID 9011) also does this -- see step 2 above."
  exit 1
fi

if mmcli -m any 2>/dev/null | grep -i 'sim.*locked' >/dev/null; then
  bad "SIM is PIN-locked. Unlock it or disable the PIN before continuing."
  exit 1
fi
ok "SIM readable"

if [[ $CHECK_ONLY -eq 0 ]]; then
  AT_PORT=$(find_at_port) && at "$AT_PORT" "AT+CGPSAUTO=1" >/dev/null \
    && ok "GNSS auto-start enabled" \
    || warn "could not set CGPSAUTO (ModemManager may hold the port; harmless)"
  # Does NOT survive a reboot or a ModemManager restart. modem-boot.sh repeats
  # this (and the refresh rate) on every boot; this copy is for the first boot
  # and for running the script by hand.
  mmcli -m any --location-enable-gps-nmea --location-enable-gps-raw >/dev/null 2>&1 \
    && ok "ModemManager location enabled" \
    || warn "could not enable ModemManager location"
  # MM's default is 30 s; the agent reads at 1 Hz and would repeat each point.
  mmcli -m any --location-set-gps-refresh-rate=1 >/dev/null 2>&1 \
    && ok "GNSS refresh rate 1 s" \
    || warn "could not set GNSS refresh rate (points may repeat for up to 30 s)"
fi

# ---------------------------------------------------------------------
# 4. NetworkManager connection
# ---------------------------------------------------------------------
if [[ $CHECK_ONLY -eq 0 ]]; then
  [[ -n "$APN" ]] || { bad "--apn is required (get it from the CARRIER, per plan type)"; exit 1; }
  [[ "$APN" != "YOUR_APN" ]] || { bad "'YOUR_APN' is the placeholder in the docs, not an APN."; exit 1; }
  say "creating NetworkManager connection '$CON_NAME' with apn=$APN"
  nmcli c delete "$CON_NAME" >/dev/null 2>&1 || true

  # Built as an array so credentials are passed only when they exist: a carrier
  # that wants no auth and receives an empty username can refuse the context,
  # which fails the same silent way as omitting a required one.
  NM_ARGS=(type gsm ifname '*' con-name "$CON_NAME"
           apn "$APN"
           connection.autoconnect yes
           connection.autoconnect-retries 0
           ipv6.method disabled)
  [[ -n "$APN_USER" ]] && NM_ARGS+=(gsm.username "$APN_USER")
  [[ -n "$APN_PASS" ]] && NM_ARGS+=(gsm.password "$APN_PASS")

  nmcli c add "${NM_ARGS[@]}" >/dev/null
  ok "connection created (apn=$APN, user=${APN_USER:-<none>})"
  nmcli c up "$CON_NAME" >/dev/null 2>&1 || warn "'nmcli c up $CON_NAME' failed on first try"

  say "enabling signal-quality polling (the agent publishes this)"
  mmcli -m any --signal-setup=5 >/dev/null 2>&1 && ok "polling every 5 s"
fi

# ---------------------------------------------------------------------
# 5. Gate
# ---------------------------------------------------------------------
say "gate — all of these must pass before moving on"
FAILED=0

# Read the state from mmcli's key-value output (-K), never by grepping the
# human-readable one. That has "state:", "power state:" AND "packet service
# state:" -- a grep for 'state:' reported "on" and later "attached" for a
# modem that was connected and passing traffic. `modem.generic.state` is
# exactly one key.
STATE=$(mmcli -m any -K 2>/dev/null | awk -F': *' '$1 ~ /^modem\.generic\.state *$/ {print $2; exit}')
case "$STATE" in
  connected|registered)
    ok "modem state: $STATE" ;;
  "")
    bad "modem state: unknown (could not read it from mmcli)"; FAILED=1 ;;
  *)
    bad "modem state: $STATE"
    echo "     searching = no network (antenna or coverage)"
    echo "     disabled  = sudo mmcli -m any --enable"
    FAILED=1 ;;
esac

IFACE=$(nmcli -g GENERAL.IP-IFACE c show "$CON_NAME" 2>/dev/null)
IFACE=${IFACE:-wwan0}
ip a show "$IFACE" 2>/dev/null | grep 'inet ' >/dev/null \
  && ok "$IFACE has an IPv4 address" || { bad "$IFACE has no IPv4"; FAILED=1; }

if ping -I "$IFACE" -c 5 -W 3 -q 1.1.1.1 >/dev/null 2>&1; then
  RTT=$(ping -I "$IFACE" -c 10 -W 3 -q 1.1.1.1 2>/dev/null | tail -1 | cut -d/ -f5)
  ok "ping over $IFACE, avg ${RTT:-?} ms"
else
  bad "cannot ping 1.1.1.1 over $IFACE -- most likely the WRONG APN for this plan"
  FAILED=1
fi

PUB=$(curl -s --max-time 10 --interface "$IFACE" https://ifconfig.me 2>/dev/null)
[[ -n "$PUB" ]] && ok "public (carrier-NAT) address: $PUB" || warn "could not read public IP"

mmcli -m any --signal-get 2>/dev/null | sed 's/^/     /'

echo
if [[ $FAILED -eq 0 ]]; then
  printf '\033[32mGATE PASSED\033[0m — next: run fake_publisher.py from this Pi over 4G.\n'
else
  printf '\033[31mGATE FAILED\033[0m — see docs/MANUAL.md Part 6.5 and Part 18.3.\n'
  exit 1
fi
