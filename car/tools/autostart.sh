#!/bin/bash
# autostart.sh — turn the car module's autostart on or off, in one place.
#
#   sudo /opt/baja/autostart.sh              what will happen at the next boot
#   sudo /opt/baja/autostart.sh off          stop starting at boot (leaves what is running alone)
#   sudo /opt/baja/autostart.sh on           start at boot again
#   sudo /opt/baja/autostart.sh stop         stop it right now (boot behaviour unchanged)
#   sudo /opt/baja/autostart.sh start        start it right now
#   sudo /opt/baja/autostart.sh off --now    both: off at boot AND stopped now
#
# There are two independent questions and people mix them up constantly:
#
#            | at the next boot        | right now
#   ---------+-------------------------+------------------
#   turn on  | autostart.sh on         | autostart.sh start
#   turn off | autostart.sh off        | autostart.sh stop
#
# `systemctl disable` answers the first and does nothing to a running service;
# `systemctl stop` answers the second and is undone by the next reboot. Getting
# the wrong one is how "I turned it off" turns into a Pi that starts publishing
# again in the pit lane, and how "I turned it on" turns into a car that records
# nothing all session.
#
# WHEN YOU WANT THIS OFF
#   - flashing or rewiring the CAN transceiver with the ignition on
#   - a bench session where you run the agent by hand against agent.local.yaml
#     and do not want the packaged one fighting you for /data/spool
#   - debugging the modem without link-watchdog power-cycling it underneath you
#   - handing the Pi to someone who is not doing telemetry today
#
# Turning it off is safe and reversible. Forgetting to turn it back on is the
# expensive half, so `status` says so loudly and boot_check.sh fails on it.

set -uo pipefail

# The car module. link-watchdog.timer is included because a car that boots with
# no link recovery is not a car that came up.
CORE=(can0.service baja-agent.service baja-modem.service link-watchdog.timer)
VCAN=vcan0.service

NOW=0
WITH_VCAN=0
CMD=""

for arg in "$@"; do
  case "$arg" in
    on|off|start|stop|status) CMD="$arg" ;;
    --now)        NOW=1 ;;
    --vcan)       WITH_VCAN=1 ;;
    -h|--help)    sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown argument: $arg" >&2; echo "try: $0 --help" >&2; exit 1 ;;
  esac
done
CMD="${CMD:-status}"

[[ "$CMD" == status || $EUID -eq 0 ]] || { echo "run with sudo" >&2; exit 1; }

installed() { systemctl cat "$1" >/dev/null 2>&1; }

# vcan0 is a bench convenience, not part of the car. Include it when the bench
# Pi already has it enabled or running, so `off` really does mean off there --
# or on demand with --vcan.
UNITS=()
for u in "${CORE[@]}"; do installed "$u" && UNITS+=("$u"); done
if installed "$VCAN"; then
  if [[ $WITH_VCAN -eq 1 ]] \
     || [[ "$(systemctl is-enabled "$VCAN" 2>/dev/null)" == enabled ]] \
     || systemctl is-active --quiet "$VCAN"; then
    UNITS+=("$VCAN")
  fi
fi

if [[ ${#UNITS[@]} -eq 0 ]]; then
  echo "No Baja units are installed on this Pi. Run car/install.sh first." >&2
  exit 1
fi

green() { printf '\033[32m%s\033[0m' "$1"; }
red()   { printf '\033[31m%s\033[0m' "$1"; }
bold()  { printf '\033[1m%s\033[0m'  "$1"; }

show_status() {
  local enabled_n=0 active_n=0 u en ac
  for u in "${UNITS[@]}"; do
    [[ "$(systemctl is-enabled "$u" 2>/dev/null)" == enabled ]] && enabled_n=$((enabled_n + 1))
    systemctl is-active --quiet "$u" && active_n=$((active_n + 1))
  done

  echo
  if   [[ $enabled_n -eq ${#UNITS[@]} ]]; then
    printf 'Autostart:  %s  — this Pi starts telemetry by itself at the next boot.\n' "$(green ON)"
  elif [[ $enabled_n -eq 0 ]]; then
    printf 'Autostart:  %s — nothing starts at the next boot. The car would record NOTHING.\n' "$(red OFF)"
  else
    printf 'Autostart:  %s — %d of %d units enabled. This is almost never what you want.\n' \
           "$(red PARTIAL)" "$enabled_n" "${#UNITS[@]}"
  fi

  if   [[ $active_n -eq ${#UNITS[@]} ]]; then
    printf 'Right now:  %s\n' "$(green RUNNING)"
  elif [[ $active_n -eq 0 ]]; then
    printf 'Right now:  %s\n' "$(red STOPPED)"
  else
    printf 'Right now:  %s (%d of %d)\n' "$(red PARTIAL)" "$active_n" "${#UNITS[@]}"
  fi

  echo
  printf '  %-24s %-10s %s\n' UNIT "AT BOOT" "NOW"
  for u in "${UNITS[@]}"; do
    en=$(systemctl is-enabled "$u" 2>/dev/null || echo unknown)
    ac=$(systemctl is-active  "$u" 2>/dev/null || echo inactive)
    printf '  %-24s %-10s %s\n' "$u" "$en" "$ac"
  done
  echo
  echo "  on / off   change what happens at the NEXT BOOT"
  echo "  start/stop change what is happening RIGHT NOW"
  echo "  add --now to do both:  sudo $0 off --now"
  echo
}

case "$CMD" in
  status)
    show_status
    ;;
  on)
    systemctl enable "${UNITS[@]}"
    [[ $NOW -eq 1 ]] && systemctl start "${UNITS[@]}"
    echo
    bold "Autostart ON."; echo " This Pi will bring telemetry up by itself at the next boot."
    [[ $NOW -eq 0 ]] && echo "Nothing was started just now — add --now, or reboot, or: sudo $0 start"
    echo "Verify a real boot with:  sudo reboot  then  sudo /opt/baja/boot_check.sh"
    show_status
    ;;
  off)
    systemctl disable "${UNITS[@]}"
    [[ $NOW -eq 1 ]] && systemctl stop "${UNITS[@]}"
    echo
    bold "Autostart OFF."; echo " Nothing will start at the next boot."
    [[ $NOW -eq 0 ]] && echo "Whatever is running now is still running — add --now, or: sudo $0 stop"
    echo
    red "  Turn it back on before the car goes out:  sudo $0 on"; echo
    echo "  A Pi left like this looks perfectly healthy and records nothing."
    show_status
    ;;
  start)
    systemctl start "${UNITS[@]}"
    echo; bold "Started."; echo " Boot behaviour is unchanged — check the table below."
    show_status
    ;;
  stop)
    systemctl stop "${UNITS[@]}"
    echo; bold "Stopped."; echo " Boot behaviour is unchanged: if autostart is ON it comes back on the next boot."
    show_status
    ;;
esac
