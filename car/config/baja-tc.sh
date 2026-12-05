#!/bin/bash
# baja-tc.sh -- telemetry before video on the 4G uplink (design rule 4).
# Run by baja-video-uplink.service (ExecStartPre / ExecStopPost). Part 14.
#
#   baja-tc.sh              apply, using TC_IF / UPLINK / *_FLOOR from the env
#   baja-tc.sh --clear      remove it again
#   tc -s class show dev tailscale0      is it working? (drops per class)
#
# WHY tailscale0 AND NOT wwan0
# The original (_old/car/config/baja-tc.sh) shaped the modem interface and
# matched MQTT on port 8883. That is wrong twice over:
#   1. The broker is on 1883 now, no TLS (Part 8) -- so 8883 matched nothing.
#      (Found on the bench prototype.)
#   2. Even with 1883 it would match nothing. Everything to baja-server goes
#      through Tailscale, and by the time it reaches wwan0 it is WireGuard: one
#      encrypted UDP flow to port 41641 (or DERP on 443), MQTT and video inside
#      it, indistinguishable. Ports are only visible BEFORE encryption, on
#      tailscale0.
# So the shaper lives on tailscale0, with a total ceiling a little below what
# the 4G uplink really carries: the queue then forms HERE, where HTB can put
# MQTT first, instead of in the modem's buffer, where nothing can.
#
#   1:10  telemetry  MQTT to :1883              prio 0, floor TELEMETRY_FLOOR
#   1:20  other      ssh, DNS, anything else     prio 1  (default)
#   1:30  video      SRT to :8890               prio 2, floor VIDEO_FLOOR
# Every class may borrow up to UPLINK; the lower prio number borrows first.
#
# IPv4 AND IPv6 filters: MagicDNS answers baja-server with both a 100.x and an
# fd7a:... address, and the agent may well connect over IPv6.

set -uo pipefail

TC_IF="${TC_IF:-tailscale0}"
UPLINK="${UPLINK:-1500kbit}"
TELEMETRY_FLOOR="${TELEMETRY_FLOOR:-300kbit}"
VIDEO_FLOOR="${VIDEO_FLOOR:-100kbit}"
MQTT_PORT="${MQTT_PORT:-1883}"
SRT_PORT="${SRT_PORT:-8890}"

if ! ip link show "$TC_IF" >/dev/null 2>&1; then
  echo "baja-tc: no $TC_IF -- is tailscaled up? Video runs UNSHAPED (telemetry may queue behind it)."
  exit 0
fi

tc qdisc del dev "$TC_IF" root 2>/dev/null || true
if [[ "${1:-}" == --clear ]]; then
  echo "baja-tc: shaping removed from $TC_IF"
  exit 0
fi

set -e
# quantum 1514: at these rates HTB's default quantum (rate/r2q) drops below one
# packet and the kernel logs a warning per class.
tc qdisc add dev "$TC_IF" root handle 1: htb default 20
tc class add dev "$TC_IF" parent 1:  classid 1:1  htb rate "$UPLINK" ceil "$UPLINK" quantum 1514
tc class add dev "$TC_IF" parent 1:1 classid 1:10 htb rate "$TELEMETRY_FLOOR" ceil "$UPLINK" prio 0 quantum 1514
tc class add dev "$TC_IF" parent 1:1 classid 1:20 htb rate 100kbit             ceil "$UPLINK" prio 1 quantum 1514
tc class add dev "$TC_IF" parent 1:1 classid 1:30 htb rate "$VIDEO_FLOOR"     ceil "$UPLINK" prio 2 quantum 1514
# fq_codel inside each class keeps the queue short: late video is worthless,
# and a long queue is latency added to every telemetry batch behind it.
tc qdisc add dev "$TC_IF" parent 1:10 handle 10: fq_codel
tc qdisc add dev "$TC_IF" parent 1:20 handle 20: fq_codel
tc qdisc add dev "$TC_IF" parent 1:30 handle 30: fq_codel

# MQTT (TCP dport 1883) -> telemetry
tc filter add dev "$TC_IF" parent 1: protocol ip   prio 1 u32 \
   match ip protocol 6 0xff match ip dport "$MQTT_PORT" 0xffff flowid 1:10
tc filter add dev "$TC_IF" parent 1: protocol ipv6 prio 2 u32 \
   match ip6 protocol 6 0xff match ip6 dport "$MQTT_PORT" 0xffff flowid 1:10
# SRT (UDP dport 8890) -> video
tc filter add dev "$TC_IF" parent 1: protocol ip   prio 3 u32 \
   match ip protocol 17 0xff match ip dport "$SRT_PORT" 0xffff flowid 1:30
tc filter add dev "$TC_IF" parent 1: protocol ipv6 prio 4 u32 \
   match ip6 protocol 17 0xff match ip6 dport "$SRT_PORT" 0xffff flowid 1:30

echo "baja-tc: $TC_IF ceil=$UPLINK  telemetry(:$MQTT_PORT)>=$TELEMETRY_FLOOR first, video(:$SRT_PORT)>=$VIDEO_FLOOR last"
