#!/bin/bash
# install.sh - deploy the telemetry agent onto a Raspberry Pi Zero 2 W or 3B+.
# Run from the car/ directory:  sudo bash install.sh   (bash, not ./install.sh, if the
# files came from Windows: a CR on the shebang line makes ./install.sh fail)
#
#   sudo ./install.sh            # car module: enable can0, agent, modem, watchdog
#   sudo ./install.sh --bench    # also enable vcan0 (bench forging survives a reboot)
#   sudo ./install.sh --no-enable  # install files only, enable nothing
#   sudo ./install.sh --video        # also RECORD the camera from boot (local .ts, no data)
#   sudo ./install.sh --video-live   # ...and send it to Grafana from boot (~360 MB/h of 4G)
#
# Video is installed every time but enabled only when asked (Part 14): turning
# telemetry on must never quietly start spending the data plan. Change it later
# with  sudo /opt/baja/video.sh boot live|record|off
#
# After this runs and the config is filled in, **the Pi comes up ready on its
# own**: no SSH, no `systemctl start`, no PWRKEY pulse by hand. Verify a boot
# with `sudo /opt/baja/boot_check.sh`.
#
# Runs on both boards. The Zero 2 W (512 MB) is the one proven end to end on the
# bench, 2026-10-11 -- see docs/MANUAL.md Part 20. Differences are noted inline and
# in Part 3.

set -euo pipefail

# Without this, `set -e` makes the script vanish mid-run: the last thing you see
# is whatever step was printing, and it looks like that step succeeded. It did
# not. Say where it stopped.
trap 'echo; echo "!! install.sh FAILED at line $LINENO -- nothing after this point ran." >&2' ERR

cd "$(dirname "$0")"
[[ $EUID -eq 0 ]] || { echo "run with sudo" >&2; exit 1; }

BENCH=0
DO_ENABLE=1
VIDEO=off
while [[ $# -gt 0 ]]; do
  case "$1" in
    --bench)     BENCH=1; shift ;;
    --no-enable) DO_ENABLE=0; shift ;;
    --video)      VIDEO=record; shift ;;
    --video-live) VIDEO=live; shift ;;
    -h|--help)   sed -n '2,19p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 1 ;;
  esac
done

# --------------------------------------------------------------------------
# Preflight: is the whole car/ directory actually here?
#
# The repo reaches the Pi by clone OR by file transfer (WinSCP), and a transfer
# is per-file: it is entirely normal to end up with a new install.sh and none of
# the new scripts it installs. Without this check that surfaces 40 seconds later
# as `sed: can't read tools/autostart.sh` in the middle of the run, after apt has
# already gone to the network. Check first, name everything missing at once.
# --------------------------------------------------------------------------
REQUIRED=(
  baja_agent.py
  config/agent.yaml
  config/link-watchdog.sh
  config/modem-boot.sh
  tools/modem_setup.sh
  tools/gps_check.py
  tools/boot_check.sh
  tools/autostart.sh
  config/can0.service
  config/vcan0.service
  config/baja-agent.service
  config/baja-modem.service
  config/link-watchdog.service
  config/link-watchdog.timer
  config/baja-video.sh
  config/baja-video.env
  config/baja-tc.sh
  config/baja-video.service
  config/baja-video-uplink.service
  tools/video.sh
  config/clock-save.sh
  config/baja-clock-save.service
  config/baja-clock-save.timer
  config/baja-clock-save-shutdown.service
  config/rtc-hctosys.sh
  config/90-rtc-hctosys.rules
  tools/session_export.py
)
MISSING=()
for f in "${REQUIRED[@]}"; do [[ -f "$f" ]] || MISSING+=("$f"); done
if [[ ${#MISSING[@]} -gt 0 ]]; then
  echo "!! car/ is incomplete -- ${#MISSING[@]} file(s) missing:" >&2
  printf '     %s\n' "${MISSING[@]}" >&2
  echo >&2
  echo "   Copy the whole car/ directory across, not single files." >&2
  echo "   WinSCP: right-click car/ -> Synchronize -> Remote, mode Automatic." >&2
  exit 1
fi

MODEL=$(tr -d '\0' < /proc/device-tree/model 2>/dev/null || echo unknown)
echo ">> board: $MODEL"

# NOTE: gpsd is deliberately NOT in this list. Part 7.1: ModemManager owns the
# modem's NMEA port, and gpsd is a second daemon that wants the same port --
# whichever starts first wins, and that changes between boots. An installed
# gpsd is a latent second claimant even when nothing enables it. Position comes
# from `mmcli --location-get`; prove it with tools/gps_check.py.
echo ">> installing packages"
apt update
apt install -y \
  can-utils python3-can python3-pip python3-paho-mqtt python3-yaml \
  modemmanager network-manager minicom gpiod \
  ffmpeg rpicam-apps-lite \
  chrony \
  zram-tools git jq curl

# cantools is NOT in the Debian / Raspberry Pi OS archive - it only ships on
# PyPI, so `apt install python3-cantools` fails with "Unable to locate package".
# --break-system-packages is required from Bookworm onward (PEP 668); we want it
# in the system interpreter because baja-agent.service runs /usr/bin/python3.
# Raspberry Pi OS points pip at piwheels, so bitstruct's C extension arrives as
# a prebuilt ARM wheel instead of compiling on the Pi.
#
# On Trixie, apt's python3-can reports itself as version 0.0.0 with no RECORD
# file. cantools needs python-can >= 4.6, so pip decides to "upgrade" it, cannot
# uninstall the apt copy, and the whole install dies here (found on the Zero 2 W,
# 2026-10-11: `error: uninstall-no-record-file`). Installing python-can into
# /usr/local first, without touching the apt copy, makes the next line a no-op
# for it. Harmless where python3-can is already new enough.
echo ">> python-can >= 4.6 into /usr/local (apt's python3-can is 0.0.0 on Trixie)"
pip3 install --break-system-packages --ignore-installed --no-deps --root-user-action=ignore 'python-can>=4.6'
echo ">> cantools (PyPI - there is no apt package)"
pip3 install --break-system-packages --root-user-action=ignore cantools

echo ">> zram"
# The 3B+ has 1 GB, so this is insurance rather than a necessity -- 25% is
# enough. On a 512 MB Zero 2 W it is load-bearing; use 50% there.
if [[ "$MODEL" == *"Zero 2"* ]]; then
  printf 'ALGO=zstd\nPERCENT=50\n' > /etc/default/zramswap
else
  printf 'ALGO=zstd\nPERCENT=25\n' > /etc/default/zramswap
fi
# NEVER fatal. zram is free insurance against a memory leak on a 1 GB board,
# not something the telemetry chain depends on, and `zramswap.service` fails on
# some Trixie images for reasons entirely unrelated to this project. It used to
# take the whole install down with it under `set -e` -- and because the failure
# printed a plausible systemd message, it read like the end of the script
# rather than the middle.
if ! systemctl enable --now zramswap 2>/dev/null; then
  echo "   warn: zramswap did not start. Harmless here -- continuing."
  echo "         diagnose later with: journalctl -xeu zramswap.service -n 30"
fi

echo ">> time sync (no RTC on this board -- chrony over 4G is the clock)"
systemctl enable --now chrony 2>/dev/null || systemctl enable --now chronyd 2>/dev/null || true

echo ">> ModemManager + NetworkManager (the 4g connection redials itself only if these run)"
systemctl enable --now ModemManager 2>/dev/null || true
systemctl enable --now NetworkManager 2>/dev/null || true

echo ">> directories"
mkdir -p /opt/baja /data/{spool,rec,logs,sessions}   # sessions: the on-card copy, Part 11.7
chown -R root:root /opt/baja

# Copying this repo from Windows loses the executable bit and adds CRLF, and a
# CR at the end of a shebang makes the kernel report "no such file or
# directory" for an interpreter that plainly exists. Install through sed so
# neither can happen, instead of documenting a `chmod +x` people forget.
put_script() { sed 's/\r$//' "$1" > "$2"; chmod 0755 "$2"; }

echo ">> agent + scripts"
put_script baja_agent.py            /opt/baja/baja_agent.py
put_script config/link-watchdog.sh  /opt/baja/link-watchdog.sh
put_script config/modem-boot.sh     /opt/baja/modem-boot.sh
put_script tools/modem_setup.sh     /opt/baja/modem_setup.sh
put_script tools/gps_check.py       /opt/baja/gps_check.py
put_script tools/boot_check.sh      /opt/baja/boot_check.sh
put_script tools/autostart.sh       /opt/baja/autostart.sh
put_script config/baja-video.sh     /opt/baja/baja-video.sh
put_script config/baja-tc.sh        /opt/baja/baja-tc.sh
put_script tools/video.sh           /opt/baja/video.sh
put_script config/clock-save.sh     /opt/baja/clock-save.sh
# DS3231 at boot (Part 7.7.3). Harmless with no RTC: the rule only fires when /dev/rtc0 appears.
put_script config/rtc-hctosys.sh    /usr/local/sbin/rtc-hctosys
sed 's/\r$//' config/90-rtc-hctosys.rules > /etc/udev/rules.d/90-rtc-hctosys.rules
put_script tools/session_export.py  /opt/baja/session_export.py
# Written as `if`, not `[[ -f ... ]] && install ...`: an AND-list whose test
# fails returns 1, and under `set -e` that ends the script. A missing DBC is
# not a reason to stop installing.
if [[ -f baja.dbc ]]; then
  install -m 0644 baja.dbc /opt/baja/baja.dbc
else
  echo "   no baja.dbc here -- copy the real one to /opt/baja/baja.dbc later"
fi

echo ">> config (existing files are NOT overwritten)"
[[ -f /etc/baja-agent.yaml ]] || install -m 0600 config/agent.yaml     /etc/baja-agent.yaml
# Through sed like the scripts: systemd's EnvironmentFile keeps a CR as part of
# the value, and SRT_HOST=baja-server<CR> fails to resolve with no hint why.
if [[ ! -f /etc/baja-video.env ]]; then
  sed 's/\r$//' config/baja-video.env > /etc/baja-video.env && chmod 0644 /etc/baja-video.env
fi

echo ">> systemd units"
install -m 0644 config/can0.service          /etc/systemd/system/
install -m 0644 config/baja-agent.service    /etc/systemd/system/
install -m 0644 config/baja-modem.service    /etc/systemd/system/
install -m 0644 config/link-watchdog.service /etc/systemd/system/
install -m 0644 config/link-watchdog.timer   /etc/systemd/system/
install -m 0644 config/vcan0.service         /etc/systemd/system/
install -m 0644 config/baja-video.service        /etc/systemd/system/
install -m 0644 config/baja-video-uplink.service /etc/systemd/system/
install -m 0644 config/baja-clock-save.service          /etc/systemd/system/
install -m 0644 config/baja-clock-save.timer            /etc/systemd/system/
install -m 0644 config/baja-clock-save-shutdown.service /etc/systemd/system/
systemctl daemon-reload

echo ">> hardware watchdog"
if ! grep -q '^RuntimeWatchdogSec' /etc/systemd/system.conf; then
  printf 'RuntimeWatchdogSec=15\nRebootWatchdogSec=2min\n' >> /etc/systemd/system.conf
fi

# --------------------------------------------------------------------------
# Autostart.
#
# `enable`, not `enable --now`: on a fresh install /etc/baja-agent.yaml still
# has the template broker password, and starting the agent against it just
# fills the journal with `Not authorized`. Enabling registers them for the
# next boot, which is the point -- the Pi in the car is expected to be turned
# on by a battery switch and nothing else.
# --------------------------------------------------------------------------
if [[ $DO_ENABLE -eq 1 ]]; then
  echo ">> enabling units for boot"
  systemctl enable can0.service baja-agent.service baja-modem.service link-watchdog.timer
  # Without the DS3231 (Part 7.7.3) nothing holds the clock across a power cut;
  # this keeps the boot clock within the car's off-time of the truth, and stays
  # harmless underneath when the RTC is fitted. `--now`: it needs no secret.
  systemctl enable --now baja-clock-save.timer baja-clock-save-shutdown.service
  if [[ $BENCH -eq 1 ]]; then
    systemctl enable vcan0.service
    echo "   vcan0 enabled (bench)"
  else
    echo "   vcan0 installed but not enabled -- rerun with --bench, or: systemctl enable --now vcan0"
  fi
  case "$VIDEO" in
    record) systemctl enable baja-video.service
            echo "   video: RECORDING at boot, uplink off (sudo /opt/baja/video.sh live to send it)" ;;
    live)   systemctl enable baja-video.service baja-video-uplink.service
            echo "   video: recording AND uplink at boot (~360 MB/hour of 4G)" ;;
    *)      echo "   video installed, not enabled -- --video / --video-live, or: sudo /opt/baja/video.sh boot live" ;;
  esac
else
  echo ">> --no-enable: nothing registered for boot"
fi

trap - ERR
echo
echo ">> install.sh finished all steps"

cat <<'EOF'

Installed. Remaining manual steps -- these are the ones a script cannot do,
and after them the Pi needs no SSH to start:

  1. Append car/config/config.txt.snippet to the END of /boot/firmware/config.txt
     -- and check `oscillator=` against YOUR crystal (12 MHz on the Waveshare
     RS485 CAN HAT; the snippet lists the others). After the reboot,
     `ip -det link show can0` must show `clock 6000000` for 12 MHz.
  2. Copy your DBC to /opt/baja/baja.dbc
  3. Edit /etc/baja-agent.yaml (broker host, username, password)
  4. Reboot.

  The modem is NOT a manual step any more. baja-modem.service pulses PWRKEY on
  BCM 6 at boot (the HAT does not power on by itself with the jumper on D6) and
  then runs modem_setup.sh on the first boot to create the `4g` connection. If
  your SIM is not the team's Vivo prepaid, run it once by hand first:
       sudo /opt/baja/modem_setup.sh --apn <apn> --apn-user <u> --apn-pass <p>

  Then, after the reboot, one command instead of five:
       sudo /opt/baja/boot_check.sh

  To turn autostart off again (bench work, rewiring, handing the Pi to someone
  else) and back on -- one script, and it tells you which of the two questions
  you are answering:
       sudo /opt/baja/autostart.sh          # what happens at the next boot
       sudo /opt/baja/autostart.sh off      # ...and stop it happening
       sudo /opt/baja/autostart.sh on
  and if anything is down:
       journalctl -t baja-modem -b        # the link
       journalctl -u baja-agent -b -n 40  # the agent

  Video (Part 14): camera on the CSI port, then
       sudo /opt/baja/video.sh          # is the camera seen? what is running?
       sudo /opt/baja/video.sh live     # record + send to Grafana now
       sudo /opt/baja/video.sh boot live|record|off
  Tuning (bitrate, SRT latency, uplink ceiling): /etc/baja-video.env

  Bench: `sudo ./install.sh --bench` also brings vcan0 back after a reboot.
  Set `interface: vcan0` in /etc/baja-agent.yaml and forge with
    cangen vcan0 -g 10        (or car/tools/can_forge.py)

EOF
