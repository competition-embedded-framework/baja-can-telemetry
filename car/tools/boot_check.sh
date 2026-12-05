#!/bin/bash
# boot_check.sh — after a reboot, one command that answers "did everything
# come up?" so you do not have to remember five.
#
#   sudo /opt/baja/boot_check.sh          # on the Pi
#
# Exits non-zero if anything a car Pi needs is down, so it is usable from a
# script or an SSH one-liner:
#   ssh pi@baja-pi3 sudo /opt/baja/boot_check.sh

set -uo pipefail
# NOTE -- never `cmd | grep -q ...` under pipefail: grep -q quits at the first match, `cmd` then gets
# SIGPIPE, and the pipeline reports FAILURE on a race. Measured on the Zero 2 W: 4 % of runs (14 of 300)
# gave a false "not found" -- "no camera detected", "UNSHAPED", "can0 is down" on a healthy Pi.
# `grep ... >/dev/null` reads all its input, so `cmd` always finishes cleanly.

CON_NAME="${CON_NAME:-4g}"
FAILED=0
ok()   { printf '   \033[32mok\033[0m   %s\n' "$*"; }
bad()  { printf '   \033[31mFAIL\033[0m %s\n' "$*"; FAILED=1; }
warn() { printf '   \033[33mwarn\033[0m %s\n' "$*"; }
say()  { printf '\n\033[1m>> %s\033[0m\n' "$*"; }

# Autostart turned off deliberately is a different message from four separate
# faults, and printing it as four FAILs sends people debugging systemd.
ENABLED_N=0; UNIT_N=0
for u in can0.service baja-agent.service baja-modem.service link-watchdog.timer; do
  systemctl cat "$u" >/dev/null 2>&1 || continue
  UNIT_N=$((UNIT_N + 1))
  [[ "$(systemctl is-enabled "$u" 2>/dev/null)" == enabled ]] && ENABLED_N=$((ENABLED_N + 1))
done
if [[ $UNIT_N -gt 0 && $ENABLED_N -eq 0 ]]; then
  printf '\n\033[31mAUTOSTART IS OFF\033[0m -- no unit is enabled, so the next boot starts nothing.\n'
  printf 'If that was deliberate, fine. If the car goes out like this it records nothing:\n'
  printf '    sudo /opt/baja/autostart.sh on\n\n'
  exit 1
fi

say "systemd units"
for u in can0.service baja-agent.service baja-modem.service link-watchdog.timer; do
  if ! systemctl cat "$u" >/dev/null 2>&1; then
    bad "$u is not installed -- run car/install.sh"; continue
  fi
  # can0.service BindsTo the interface device, so on a bench Pi with no MCP2515
  # it correctly sits inactive forever. That is not a fault to report.
  if [[ "$u" == can0.service ]] && ! ip link show can0 >/dev/null 2>&1; then
    warn "can0.service idle -- no can0 device on this board (bench Pi)"; continue
  fi
  enabled=$(systemctl is-enabled "$u" 2>/dev/null || echo unknown)
  active=$(systemctl is-active "$u" 2>/dev/null || echo inactive)
  # oneshot units with RemainAfterExit report 'active'; a timer reports 'active'
  # while waiting. Anything else on this list means it did not come up.
  if [[ "$enabled" == enabled && ( "$active" == active || "$active" == activating ) ]]; then
    ok "$u ($enabled, $active)"
  elif [[ "$enabled" != enabled ]]; then
    bad "$u is $enabled -- it will NOT start on the next boot: sudo /opt/baja/autostart.sh on"
  else
    bad "$u is $active -- journalctl -u $u -n 30"
  fi
done

say "CAN"
if ip -details link show can0 >/dev/null 2>&1; then
  ip -details link show can0 | grep 'state UP' >/dev/null && ok "can0 up" || bad "can0 exists but is down"
  # Older iproute2 prints "listen-only on"; iproute2 6.x (Trixie) prints the flag
  # as "can <LISTEN-ONLY> state ..." instead. Match both, or a correct can0 FAILs.
  ip -details link show can0 | grep -E 'listen-only on|<[^>]*LISTEN-ONLY' >/dev/null \
    && ok "can0 listen-only (design rule 1)" \
    || bad "can0 is NOT listen-only -- it can disturb the car's bus. Stop and fix can0.service."
else
  warn "no can0 interface -- bench Pi, or the MCP2515 overlay is not in /boot/firmware/config.txt"
fi

say "4G link"
if lsusb 2>/dev/null | grep -i '1e0e:' >/dev/null; then
  ok "modem on USB"
  IFACE=$(nmcli -g GENERAL.IP-IFACE c show "$CON_NAME" 2>/dev/null); IFACE=${IFACE:-wwan0}
  ADDR=$(ip -4 -br a show "$IFACE" 2>/dev/null | awk '{print $3}')
  [[ -n "$ADDR" ]] && ok "$IFACE $ADDR" || bad "$IFACE has no IPv4 -- journalctl -t baja-modem -b"
else
  bad "modem not on USB -- journalctl -t baja-modem -b (PWRKEY pulse, jumper D6, 5 V feed)"
fi

say "server reachable"
if command -v tailscale >/dev/null; then
  tailscale status >/dev/null 2>&1 && ok "tailscaled up" || bad "tailscale is down -- sudo tailscale up"
  # Windows blocks ICMP, so ICMP to baja-server proves nothing either way.
  # The broker port is the honest test.
  if command -v nc >/dev/null; then
    nc -vz -w 5 baja-server 1883 >/dev/null 2>&1 \
      && ok "baja-server:1883 reachable" \
      || warn "baja-server:1883 not reachable -- expected if the server PC is off (design rule 2)"
  fi
else
  warn "tailscale not installed"
fi

say "clock (Part 7.7)"
# With the DS3231 (7.7.3) the clock is right from the first seconds of boot.
# Without it the Pi wakes with the time of its last save and chrony corrects it
# once the link is up (~50 s on 4G); samples captured before that are stamped
# early by the car's off-time. Warn only -- a car with no link is still a car
# that records its data (design rule 2).
if [[ -r /sys/class/rtc/rtc0/name ]]; then
  ok "RTC present: $(cat /sys/class/rtc/rtc0/name)"
  if journalctl -b -t rtc-hctosys -q --no-pager 2>/dev/null | grep RTC >/dev/null; then
    ok "boot clock set from the RTC (rtc-hctosys)"
  else
    warn "RTC present but rtc-hctosys did not run this boot -- is /etc/udev/rules.d/90-rtc-hctosys.rules installed? (sudo bash install.sh)"
  fi
else
  warn "no RTC -- the first ~60 s after a boot are stamped by the car's off-time (fit a DS3231, Part 7.7.3)"
fi
if [[ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null)" == yes ]]; then
  ok "clock synchronized"
else
  warn "clock not synchronized yet -- normal in the first ~60 s or with no link; samples are stamped by the Pi's own clock until it steps"
fi
if systemctl is-active --quiet baja-clock-save.timer; then
  ok "baja-clock-save.timer running (the boot clock wakes at the last saved minute)"
else
  warn "baja-clock-save.timer not running -- the boot clock will wake hours or days behind: sudo bash install.sh"
fi

say "gps source"
# A car running `fake` or `udp` draws a beautiful 150 m figure-eight around
# Poli-USP whether or not the GNSS antenna is connected, and NOTHING further
# down the chain can tell that from a real lap. It is the one telemetry fault
# that produces confident, plausible, completely invented data -- so it is
# worth one grep at every boot.
gps_src=$(sed -n 's/^[[:space:]]*source:[[:space:]]*\([a-z]*\).*/\1/p' /etc/baja-agent.yaml 2>/dev/null | head -1)
case "${gps_src:-}" in
  modemmanager|mm|mmcli) ok "gps source: $gps_src (real receiver)" ;;
  fake|sim|simulated|udp|socket|forge)
    bad "gps source: $gps_src -- THIS CAR IS PUBLISHING A SYNTHETIC TRACK. Set gps.source: modemmanager in /etc/baja-agent.yaml before running." ;;
  "") warn "could not read gps.source from /etc/baja-agent.yaml" ;;
  *)  warn "gps source: $gps_src (unrecognised)" ;;
esac

say "agent"
if systemctl is-active --quiet baja-agent; then
  since=$(systemctl show -p ActiveEnterTimestamp --value baja-agent)
  ok "baja-agent running since ${since:-?}"
  journalctl -u baja-agent -b -n 3 --no-pager -o cat | sed 's/^/     /'
  # Spool growing with the link up means it is publishing into a void.
  n=$(find /data/spool -type f 2>/dev/null | wc -l)
  [[ "$n" -gt 0 ]] && warn "$n spool files waiting -- backfills when the server is next reachable"
else
  bad "baja-agent not running -- journalctl -u baja-agent -n 30"
fi

# The on-card copy of everything published (Part 11.7). Warn only: a card that
# cannot be written must cost the backup, never the live stream -- so it is not
# a reason to call a boot bad. The open segment is plain text touched every
# batch, so a fresh mtime means the writer is alive.
if systemctl is-active --quiet baja-agent; then
  say "session archive (warn only)"
  fresh=$(find /data/sessions -type f -name 'seg-*.lp' -mmin -2 2>/dev/null | head -1)
  if [[ -n "$fresh" ]]; then
    ok "writing: $fresh"
  else
    warn "no segment written in the last 2 min under /data/sessions -- unless archive.enabled is false: journalctl -u baja-agent -b | grep -i archive"
  fi
fi

# Video never FAILs a boot: telemetry outranks video (design rule 4), and a car
# with a dead camera is still a car that records its data. Only checked when
# video is enabled at boot -- off is a normal, deliberate state (Part 14).
if [[ "$(systemctl is-enabled baja-video.service 2>/dev/null)" == enabled ]]; then
  say "video (warn only -- rule 4)"
  systemctl is-active --quiet baja-video.service \
    && ok "baja-video recording" \
    || warn "baja-video not running -- sudo /opt/baja/video.sh ; journalctl -u baja-video -n 30"
  newest=$(find /data/rec -type f -name '*.ts' -mmin -3 2>/dev/null | head -1)
  [[ -n "$newest" ]] && ok "fresh segment: $newest" || warn "no .ts segment written in the last 3 min"
  if [[ "$(systemctl is-enabled baja-video-uplink.service 2>/dev/null)" == enabled ]]; then
    systemctl is-active --quiet baja-video-uplink.service \
      && ok "uplink running (restarts by itself while the server is unreachable)" \
      || warn "uplink not running -- journalctl -u baja-video-uplink -n 30"
  fi
fi

echo
if [[ $FAILED -eq 0 ]]; then
  printf '\033[32mBOOT OK\033[0m -- nothing to do over SSH.\n'
else
  printf '\033[31mSOMETHING DID NOT COME UP\033[0m -- see the FAIL lines above.\n'
  exit 1
fi
