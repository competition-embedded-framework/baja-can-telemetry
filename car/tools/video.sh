#!/bin/bash
# video.sh -- the camera, in one place. docs/MANUAL.md Part 14.
#
#   sudo /opt/baja/video.sh                 status: camera, recording, uplink, shaping
#   sudo /opt/baja/video.sh live            record + send to Grafana, right now
#   sudo /opt/baja/video.sh record          record only (uplink off -- costs no data)
#   sudo /opt/baja/video.sh off             stop both, right now
#   sudo /opt/baja/video.sh boot live|record|off   what the NEXT BOOT does
#
# Same 2x2 as autostart.sh -- "now" and "at the next boot" are separate
# questions -- but video is kept OUT of autostart.sh on purpose: turning
# telemetry on must never quietly start spending ~360 MB/hour of the data plan.
#
# From the pit laptop, over the tailnet:
#   ssh pi@baja-pi3 sudo /opt/baja/video.sh live

set -uo pipefail
# NOTE -- never `cmd | grep -q ...` under pipefail: grep -q quits at the first match, `cmd` then gets
# SIGPIPE, and the pipeline reports FAILURE on a race. Measured on the Zero 2 W: 4 % of runs (14 of 300)
# gave a false "not found" -- "no camera detected", "UNSHAPED", "can0 is down" on a healthy Pi.
# `grep ... >/dev/null` reads all its input, so `cmd` always finishes cleanly.

REC=baja-video.service
UP=baja-video-uplink.service
ENVF=/etc/baja-video.env

ok()   { printf '   \033[32mok\033[0m   %s\n' "$*"; }
bad()  { printf '   \033[31mFAIL\033[0m %s\n' "$*"; }
warn() { printf '   \033[33mwarn\033[0m %s\n' "$*"; }
say()  { printf '\n\033[1m>> %s\033[0m\n' "$*"; }

# Read one KEY=value from the env file without sourcing it (a bad line there
# must not execute as a command in a root shell).
envget() {
  local v
  v=$(sed -n "s/^$1=//p" "$ENVF" 2>/dev/null | tail -1)
  v="${v%\"}"; v="${v#\"}"
  printf '%s' "${v:-$2}"
}

CMD="${1:-status}"
[[ "$CMD" == status || $EUID -eq 0 ]] || { echo "run with sudo" >&2; exit 1; }
systemctl cat "$REC" >/dev/null 2>&1 || { echo "video is not installed -- rerun car/install.sh" >&2; exit 1; }

status() {
  local rec_dir seg_s newest age n used host port stream tc_if
  rec_dir=$(envget REC_DIR /data/rec); seg_s=$(envget REC_SEGMENT_S 60)
  host=$(envget SRT_HOST baja-server); port=$(envget SRT_PORT 8890)
  stream=$(envget STREAM car1); tc_if=$(envget TC_IF tailscale0)

  say "units            AT BOOT    NOW"
  for u in "$REC" "$UP"; do
    printf '   %-28s %-10s %s\n' "$u" "$(systemctl is-enabled "$u" 2>/dev/null)" "$(systemctl is-active "$u" 2>/dev/null)"
  done

  say "camera"
  if systemctl is-active --quiet "$REC"; then
    ok "in use by $REC (not probing it -- the camera can only have one owner)"
  elif command -v rpicam-hello >/dev/null; then
    if rpicam-hello --list-cameras 2>&1 | grep '^[0-9] :' >/dev/null; then
      ok "$(rpicam-hello --list-cameras 2>&1 | grep -m1 '^[0-9] :' | sed 's/^ *//')"
    else
      bad "no camera detected -- ribbon seated both ends (on the 3B+ the contacts face the HDMI port), camera_auto_detect=1 in config.txt, reboot"
    fi
  fi

  say "local recording ($rec_dir)"
  newest=$(find "$rec_dir" -type f -name '*.ts' -printf '%T@ %p\n' 2>/dev/null | sort -n | tail -1)
  if [[ -n "$newest" ]]; then
    age=$(( $(date +%s) - ${newest%%.*} ))
    n=$(find "$rec_dir" -type f -name '*.ts' | wc -l)
    used=$(du -sm "$rec_dir" | cut -f1)
    if systemctl is-active --quiet "$REC" && (( age > 2 * seg_s + 30 )); then
      bad "newest segment is ${age}s old -- the camera pipeline is stuck: journalctl -u $REC -n 30"
    else
      ok "newest ${newest#* } (${age}s ago)"
    fi
    printf '        %s segments, %s MB, /data free %s MB\n' "$n" "$used" "$(df -Pm "$rec_dir" | awk 'NR==2{print $4}')"
  else
    warn "no segments yet"
  fi

  say "uplink -> srt://$host:$port  path $stream"
  if systemctl is-active --quiet "$UP"; then
    journalctl -u "$UP" -n 3 --no-pager -o cat 2>/dev/null | sed 's/^/        /'
    ok "running -- open Grafana > Baja - Live > Camera, or http://$host:8889/$stream/"
  else
    warn "uplink off (recording only, no data spent)"
  fi

  say "priority shaping on $tc_if"
  if tc qdisc show dev "$tc_if" 2>/dev/null | grep htb >/dev/null; then
    tc -s class show dev "$tc_if" 2>/dev/null | awk '
      /^class htb 1:(10|20|30) / {c=$3}
      /Sent/ && c {d=$7; gsub(/,/,"",d); printf "        %-5s %s %s bytes, dropped %s\n", c, (c=="1:10"?"telemetry":(c=="1:30"?"video    ":"other    ")), $2, d; c=""}'
    ok "HTB on $tc_if -- drops belong in 1:30 (video), never in 1:10"
  elif systemctl is-active --quiet "$UP"; then
    bad "uplink is running UNSHAPED -- telemetry can queue behind video. journalctl -u $UP | grep baja-tc"
  else
    ok "none (uplink off)"
  fi

  say "power"
  if command -v vcgencmd >/dev/null; then
    local t; t=$(vcgencmd get_throttled | cut -d= -f2)
    if [[ "$t" == 0x0 ]]; then ok "get_throttled=0x0"
    else warn "get_throttled=$t -- under-voltage has happened since boot. The camera adds ~250 mA to a rail that already browns out (Part 6)."; fi
  fi
  echo
}

case "$CMD" in
  status) status ;;
  live)   systemctl start "$REC" "$UP"; sleep 3; status ;;
  record) systemctl stop "$UP"; systemctl start "$REC"; sleep 3; status ;;
  off)    systemctl stop "$UP" "$REC"; status ;;
  boot)
    case "${2:-}" in
      live)   systemctl enable "$REC" "$UP" ;;
      record) systemctl enable "$REC"; systemctl disable "$UP" ;;
      off)    systemctl disable "$REC" "$UP" ;;
      *) echo "usage: $0 boot live|record|off" >&2; exit 2 ;;
    esac
    echo "Next boot: video $2. (Nothing was started or stopped just now.)"
    status ;;
  -h|--help) sed -n '2,16p' "$0" ;;
  *) echo "unknown command: $CMD -- try $0 --help" >&2; exit 2 ;;
esac
