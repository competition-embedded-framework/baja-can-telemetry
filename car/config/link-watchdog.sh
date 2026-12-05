#!/bin/bash
# link-watchdog.sh - the LTE link WILL wedge in the field. Plan for it.
#
# Escalation ladder:
#   1-4 consecutive failures  -> log only
#   5  failures               -> bounce the NetworkManager connection
#   10 failures               -> pulse PWRKEY to power-cycle the modem
#   15 failures               -> reboot the Pi
#
# State is kept in /run so it resets on boot.

set -uo pipefail

PROBE_HOSTS=("1.1.1.1" "8.8.8.8")
NM_CONN="${NM_CONN:-4g}"
PWRKEY_GPIO="${PWRKEY_GPIO:-6}"      # BCM numbering; physical pin 31
STATE=/run/baja-link-fails
GPIOCHIP="${GPIOCHIP:-gpiochip0}"

fails=0
[[ -f "$STATE" ]] && fails=$(<"$STATE")

online=1
for h in "${PROBE_HOSTS[@]}"; do
  if ping -c 2 -W 3 -q "$h" &>/dev/null; then online=0; break; fi
done

if [[ $online -eq 0 ]]; then
  if (( fails > 0 )); then
    logger -t baja-link "link recovered after $fails failures"
  fi
  echo 0 > "$STATE"
  exit 0
fi

fails=$(( fails + 1 ))
echo "$fails" > "$STATE"
logger -t baja-link "probe failed ($fails consecutive)"

pulse_pwrkey() {
  # SIM7600 PWRKEY: hold low ~1 s to toggle power state.
  # Requires the PWR jumper on the HAT to be set to D6.
  if command -v gpioset &>/dev/null; then
    gpioset -t0 "$GPIOCHIP" "${PWRKEY_GPIO}=1"
    sleep 1
    gpioset -t0 "$GPIOCHIP" "${PWRKEY_GPIO}=0"
  else
    logger -t baja-link "gpioset not found; install gpiod"
  fi
}

case $fails in
  5)
    logger -t baja-link "bouncing NM connection $NM_CONN"
    nmcli c down "$NM_CONN" || true
    sleep 3
    nmcli c up "$NM_CONN" || true
    ;;
  10)
    logger -t baja-link "power-cycling modem via PWRKEY"
    pulse_pwrkey     # off
    sleep 8
    pulse_pwrkey     # on
    sleep 20
    nmcli c up "$NM_CONN" || true
    ;;
  15)
    logger -t baja-link "link dead after 15 probes - rebooting"
    # Telemetry is spooled to disk, so a reboot loses nothing.
    sync
    systemctl reboot
    ;;
esac

exit 0
