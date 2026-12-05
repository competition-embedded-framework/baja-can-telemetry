#!/bin/bash
# modem-boot.sh — bring the 4G link up unattended at every boot.
#
# Installed by car/install.sh as /opt/baja/modem-boot.sh and run once at boot by
# baja-modem.service. Nothing here is interactive and nothing here needs SSH.
#
# WHY THIS EXISTS
# ---------------
# Everything else in the car survives a reboot on its own: can0.service brings
# the CAN interface up, baja-agent.service restarts the agent, and the
# NetworkManager `4g` connection has connection.autoconnect=yes so the link
# redials itself. One thing does not: **the modem is not powered on.**
#
# The PWR jumper on the SIM7600G-H HAT (B) is on **D6** for this project, so
# PWRKEY is under BCM 6 and link-watchdog.sh can power-cycle a wedged module.
# The cost of that choice is that the module does NOT power on by itself when
# the Pi boots — it waits for a PWRKEY pulse that, until now, a human typed
# over SSH. On a cold boot in the car there is nobody to type it, so the modem
# never enumerates, NetworkManager has no device to autoconnect, and the car
# runs the whole session spooling to disk with a perfectly healthy radio that
# was simply never switched on.
#
# So: if the module is not on USB, pulse PWRKEY. That is the load-bearing part.
# The rest is making the first boot after install.sh work too.
#
# The same is true of GNSS. ModemManager forgets --location-enable-gps-* on
# every reboot AND every time ModemManager itself restarts (install.sh, an apt
# upgrade, a crash). modem_setup.sh only runs on the FIRST boot, so without
# step 5 below every later boot records no position -- with zero errors,
# which looks exactly like "no sky". Step 5 re-enables it on every boot.
#
# WHAT IT DOES NOT DO
# -------------------
# It never fails the boot. Design rule 2 — local disk is the source of truth,
# the network is best-effort — means a car with no link is still a car that is
# recording. Every path here exits 0 and logs why; link-watchdog.timer takes
# over 120 s after boot and escalates from there.
#
# It also does not delay baja-agent.service. See baja-modem.service.

set -uo pipefail
# NOTE -- never `cmd | grep -q ...` under pipefail: grep -q quits at the first match, `cmd` then gets
# SIGPIPE, and the pipeline reports FAILURE on a race (4 % of runs measured on the Zero 2 W, with a
# few lines of output). Here that would mean a false "module not on USB" at boot. Use
# `grep ... >/dev/null`, which reads all its input.

VID=1e0e
QMI_PID=9001
CON_NAME="${CON_NAME:-4g}"
PWRKEY_GPIO="${PWRKEY_GPIO:-6}"     # BCM numbering; physical pin 31. Jumper D6.
GPIOCHIP="${GPIOCHIP:-gpiochip0}"
SETUP="${SETUP:-/opt/baja/modem_setup.sh}"

# A warm reboot leaves the module powered and it re-enumerates in a few
# seconds. A cold boot never will, however long we wait. 25 s tells those two
# apart without pulsing PWRKEY on a modem that is already on -- which would
# switch it OFF, because the pulse toggles.
ENUM_WAIT_WARM=25
ENUM_WAIT_COLD=45

log() { logger -t baja-modem -s -- "$*"; }

enumerated() { lsusb 2>/dev/null | grep -i "${VID}:" >/dev/null; }

current_pid() { lsusb 2>/dev/null | grep -i "${VID}:" | head -1 | sed -E "s/.*${VID}:([0-9a-f]{4}).*/\1/"; }

wait_enum() {
  local n="$1" i
  for ((i = 0; i < n; i++)); do
    enumerated && return 0
    sleep 1
  done
  return 1
}

pulse_pwrkey() {
  if ! command -v gpioset >/dev/null; then
    log "gpioset not found -- sudo apt install -y gpiod. Cannot power the modem on."
    return 1
  fi
  gpioset -t0 "$GPIOCHIP" "${PWRKEY_GPIO}=1"
  sleep 1
  gpioset -t0 "$GPIOCHIP" "${PWRKEY_GPIO}=0"
}

# ---------------------------------------------------------------------
# 1. Power
# ---------------------------------------------------------------------
if wait_enum "$ENUM_WAIT_WARM"; then
  log "modem already on USB (${VID}:$(current_pid))"
else
  log "no SimTech device after ${ENUM_WAIT_WARM}s -- cold boot, pulsing PWRKEY on BCM ${PWRKEY_GPIO}"
  pulse_pwrkey || exit 0
  if wait_enum "$ENUM_WAIT_COLD"; then
    log "modem enumerated after PWRKEY (${VID}:$(current_pid))"
  else
    log "still not on USB ${ENUM_WAIT_COLD}s after PWRKEY -- check the PWR jumper is on D6, the"
    log "Micro-USB cable (it carries power AND data), and the 5 V feed. Continuing without a link."
    exit 0
  fi
fi

# ---------------------------------------------------------------------
# 2. ModemManager
# ---------------------------------------------------------------------
if ! command -v mmcli >/dev/null; then
  log "ModemManager is not installed (no mmcli) -- sudo apt install -y modemmanager. Giving up."
  exit 0
fi
systemctl is-active --quiet ModemManager || systemctl start ModemManager
for _ in $(seq 1 20); do
  mmcli -L 2>/dev/null | grep Modem >/dev/null && break
  sleep 2
done
if ! mmcli -L 2>/dev/null | grep Modem >/dev/null; then
  log "ModemManager sees no modem 40 s after enumeration -- journalctl -u ModemManager -n 40"
  exit 0
fi

# ---------------------------------------------------------------------
# 3. First boot after install: no `4g` connection, or wrong USB composition
# ---------------------------------------------------------------------
PID=$(current_pid)
NEED_SETUP=0
nmcli -t -f NAME c show 2>/dev/null | grep -x "$CON_NAME" >/dev/null || {
  log "no '$CON_NAME' NetworkManager connection -- first boot, running one-shot setup"
  NEED_SETUP=1
}
[[ "$PID" == "$QMI_PID" ]] || {
  log "module is in composition $PID, not QMI ($QMI_PID) -- running one-shot setup"
  NEED_SETUP=1
}

if [[ $NEED_SETUP -eq 1 ]]; then
  if [[ -x "$SETUP" ]]; then
    # modem_setup.sh carries the APN defaults for the team's SIM and exits
    # non-zero on a failed gate; that is not a reason to fail the boot.
    "$SETUP" 2>&1 | logger -t baja-modem || true
  else
    log "$SETUP is missing or not executable -- rerun car/install.sh"
    exit 0
  fi
fi

# ---------------------------------------------------------------------
# 4. Dial
# ---------------------------------------------------------------------
IFACE=$(nmcli -g GENERAL.IP-IFACE c show "$CON_NAME" 2>/dev/null)
IFACE=${IFACE:-wwan0}

for try in 1 2 3; do
  if ip a show "$IFACE" 2>/dev/null | grep 'inet ' >/dev/null; then break; fi
  [[ $try -gt 1 ]] && log "no IPv4 on $IFACE, retry $try"
  nmcli c up "$CON_NAME" >/dev/null 2>&1 || true
  sleep 10
done

# ---------------------------------------------------------------------
# 5. GNSS -- on EVERY boot, not just the first
# ---------------------------------------------------------------------
# After the dial on purpose: by then NetworkManager has enabled the modem, and
# location setup on a modem MM is still probing can fail. Retries for up to a
# minute and never fails the unit (design rule 2).
# The refresh rate matters as much as the enable: MM's default is 30 s, so a
# 1 Hz agent would publish the same point thirty times.
for _ in $(seq 1 12); do
  if mmcli -m any --location-enable-gps-nmea --location-enable-gps-raw >/dev/null 2>&1; then
    mmcli -m any --location-set-gps-refresh-rate=1 >/dev/null 2>&1 \
      || log "GNSS enabled but refresh rate not set -- points may repeat for up to 30 s"
    break
  fi
  sleep 5
done
# -K prints lists as `modem.location.enabled.value[N] : x` (plus a .length
# line), not as one comma-separated key. Accept both shapes, so this survives a
# ModemManager upgrade either way.
GNSS=$(mmcli -m any --location-status -K 2>/dev/null \
       | awk -F': *' '$1 ~ /^modem\.location\.enabled(\.value\[[0-9]+\])? *$/ \
                      { v = v (v == "" ? "" : ", ") $2 } END { print v }')
if [[ "$GNSS" == *gps-nmea* ]]; then
  log "GNSS enabled (${GNSS}), refresh 1 s"
else
  log "WARNING: GNSS NOT enabled (enabled: ${GNSS:-none}) -- this session will record NO position."
  log "  fix by hand: sudo mmcli -m any --location-enable-gps-nmea --location-enable-gps-raw"
fi

# ---------------------------------------------------------------------
# 6. Report -- this is what you read in the journal instead of SSHing in
# ---------------------------------------------------------------------
STATE=$(mmcli -m any -K 2>/dev/null | awk -F': *' '$1 ~ /^modem\.generic\.state *$/ {print $2; exit}')
ADDR=$(ip -4 -br a show "$IFACE" 2>/dev/null | awk '{print $3}')
if ping -I "$IFACE" -c 3 -W 3 -q 1.1.1.1 >/dev/null 2>&1; then
  RTT=$(ping -I "$IFACE" -c 5 -W 3 -q 1.1.1.1 2>/dev/null | tail -1 | cut -d/ -f5)
  log "link up -- modem ${STATE:-?}, $IFACE ${ADDR:-none}, ping 1.1.1.1 avg ${RTT:-?} ms"
else
  log "no traffic -- modem ${STATE:-?}, $IFACE ${ADDR:-none}. Registered but not routing is"
  log "almost always the APN username/password, not coverage. link-watchdog will retry."
fi

exit 0
