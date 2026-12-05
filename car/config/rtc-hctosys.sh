#!/bin/sh
# rtc-hctosys.sh -- set the system clock from the DS3231 RTC at boot, to the millisecond.
# Installed as /usr/local/sbin/rtc-hctosys and run by 90-rtc-hctosys.rules when /dev/rtc0 appears.
#
# Why it exists (docs/MANUAL.md Part 7.7.3): the kernel copies the RTC into the system clock in
# whole seconds, truncating (an error of 0 to -1 s), and on the first bench boot it did not copy it at
# all (most likely the RTC had no valid time yet). This waits for the RTC's second to
# turn over (polling every 5 ms, at most 1.2 s) and sets the clock at that instant: ~5 ms error.
#
# Harmless without an RTC: the udev rule never fires, and if rtc0 is not readable this exits.
# Writing the RTC back is chrony's job (`rtcsync`), not this script's.
f=/sys/class/rtc/rtc0/since_epoch
[ -r "$f" ] || exit 0
s0=$(cat $f); i=0
while [ "$(cat $f)" = "$s0" ] && [ $i -lt 240 ]; do sleep 0.005; i=$((i+1)); done
s1=$(cat $f)
before=$(date -u +%s.%N)
date -u -s "@$s1" >/dev/null
logger -t rtc-hctosys "system clock set from RTC: $(date -u -d @$s1 +%FT%TZ) (before: $before; waited ${i}x5ms)"
