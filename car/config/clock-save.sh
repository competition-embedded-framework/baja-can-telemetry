#!/bin/bash
# clock-save.sh -- keep the boot clock close to the truth on a Pi with no RTC.
#
# At boot, systemd sets the clock to the mtime of /var/lib/systemd/timesync/clock if
# that is later than what the Pi woke up with. The file is normally refreshed by
# systemd-timesyncd, but this project uses chrony instead, so nothing ever updated it:
# the Pi woke at the time of its FIRST boot, every boot, and the error only grew
# (2 h 20 min after a few hours on the bench; weeks in a car that lives in a workshop).
#
# This writes the current time into that file. Run every minute by
# baja-clock-save.timer and once at a clean shutdown by baja-clock-save-shutdown.service,
# it makes the clock wake up at the last minute the Pi was alive: the remaining error
# is the time it spent switched off, not the time since it was installed.
#
# It is a mitigation, not a clock. Only a DS3231 RTC (docs/MANUAL.md Part 7.7) removes
# the error entirely. It never moves the file backwards, so a clock that chrony has
# not corrected yet (or a bad step) cannot lower the floor.
f=/var/lib/systemd/timesync/clock
mkdir -p "$(dirname "$f")"
now=$(date +%s)
cur=$(stat -c %Y "$f" 2>/dev/null || echo 0)
if [ "$now" -ge "$cur" ]; then touch -d "@$now" "$f"; fi
exit 0
