#!/bin/bash
# baja-video.sh -- the car's camera, as two independent processes.
# Run by systemd, not by hand (by hand: sudo /opt/baja/video.sh). Part 14.
#
#   baja-video.sh record   camera -> local .ts segments (+ loopback UDP feed)
#                          unit: baja-video.service
#   baja-video.sh uplink   loopback feed -> SRT -> MediaMTX on baja-server
#                          unit: baja-video-uplink.service
#
# WHY TWO PROCESSES
# The original design (_old/car/config/baja-video.service) ran ONE ffmpeg with
# two outputs, SRT and the local file. ffmpeg opens its outputs before it
# writes anything, and it exits when one of them fails -- so with no link, no
# Tailscale, or the server PC switched off, the car recorded NOTHING, and every
# link drop mid-session cut the local file too. That breaks design rule 2 in the
# one situation the rule exists for. Here the recorder never touches the
# network: it hands a copy of the stream to 127.0.0.1, where nothing listening
# costs nothing, and the uplink is a separate process that can die and restart
# as often as the radio likes.
#
# The H.264 encoder (VideoCore, in hardware) still runs exactly once; both
# ffmpeg processes only copy bytes (-c copy).

set -uo pipefail

# Defaults, so a line missing from /etc/baja-video.env is not fatal.
: "${WIDTH:=854}" "${HEIGHT:=480}" "${FPS:=20}" "${BITRATE:=800000}" "${INTRA:=40}"
: "${CAM_EXTRA:=}"
: "${SRT_HOST:=baja-server}" "${SRT_PORT:=8890}" "${STREAM:=car1}"
: "${SRT_LATENCY:=400000}" "${SRT_PAYLOAD:=1128}"
: "${REC_DIR:=/data/rec}" "${REC_SEGMENT_S:=60}"
: "${REC_MAX_MB:=8000}" "${REC_MIN_FREE_MB:=2000}"
: "${LOOP_PORT:=5600}"

# Deletes the oldest segments while the recordings are over REC_MAX_MB or /data
# is under REC_MIN_FREE_MB free. /data also holds the telemetry spool, so the
# second test is what keeps a full SD card from ever being telemetry's problem.
prune_loop() {
  local current="$1" used free oldest newest
  while sleep 30; do
    while :; do
      used=$(du -sm "$REC_DIR" 2>/dev/null | cut -f1)
      free=$(df -Pm "$REC_DIR" 2>/dev/null | awk 'NR==2 {print $4}')
      [[ -n "$used" && -n "$free" ]] || break
      (( used > REC_MAX_MB || free < REC_MIN_FREE_MB )) || break
      oldest=$(find "$REC_DIR" -type f -name '*.ts' -printf '%T@ %p\n' | sort -n | head -1 | cut -d' ' -f2-)
      newest=$(find "$current" -type f -name '*.ts' -printf '%T@ %p\n' | sort -n | tail -1 | cut -d' ' -f2-)
      [[ -n "$oldest" ]] || break
      if [[ "$oldest" == "$newest" ]]; then
        echo "WARN: /data is short of space (free ${free} MB) and only the segment being written is left -- NOT deleting it"
        break
      fi
      rm -f -- "$oldest" && echo "pruned $oldest (recordings ${used} MB, /data free ${free} MB)"
    done
    find "$REC_DIR" -mindepth 1 -maxdepth 1 -type d -empty ! -path "$current" -delete 2>/dev/null
  done
}

record() {
  mkdir -p "$REC_DIR" || { echo "cannot create $REC_DIR"; exit 1; }
  # One directory per start. The 3B+ has no RTC: until chrony syncs, the clock
  # can read the LAST session's time (fake-hwclock), so a date alone can equal
  # an existing directory and ffmpeg would overwrite its segments. The random
  # suffix is the same trick as the agent's `session: auto`.
  local sess
  sess="$REC_DIR/$(date +%Y%m%d-%H%M%S)-$(od -An -N2 -tx1 /dev/urandom | tr -d ' \n')"
  mkdir -p "$sess" || exit 1
  echo "recording ${WIDTH}x${HEIGHT}@${FPS} ${BITRATE} bit/s -> $sess/ (+ loopback udp 127.0.0.1:${LOOP_PORT})"

  prune_loop "$sess" &
  local prune_pid=$!
  trap 'kill "$prune_pid" 2>/dev/null' EXIT

  # --inline repeats SPS/PPS before every keyframe. Without it the stream
  # header exists ONCE, at the very start, and then:
  #   - every .ts segment after the first is undecodable on its own, and
  #   - an uplink that (re)joins the loopback mid-stream never gets a picture:
  #     MediaMTX accepts the connection and the browser shows black forever.
  # shellcheck disable=SC2086  # CAM_EXTRA is meant to split into words
  rpicam-vid -t 0 -n --codec h264 --inline \
      --width "$WIDTH" --height "$HEIGHT" --framerate "$FPS" \
      --bitrate "$BITRATE" --intra "$INTRA" \
      --profile baseline --level 4.2 --flush $CAM_EXTRA -o - \
  | ffmpeg -hide_banner -loglevel warning -nostdin \
      -fflags nobuffer -flags low_delay \
      -f h264 -framerate "$FPS" -i pipe:0 \
      -map 0:v -c copy -f segment -segment_time "$REC_SEGMENT_S" \
        -segment_format mpegts -strftime 1 -reset_timestamps 1 \
        "$sess/%Y%m%d-%H%M%S.ts" \
      -map 0:v -c copy -f mpegts "udp://127.0.0.1:${LOOP_PORT}?pkt_size=1316"
  local rc=$?
  echo "camera pipeline exited ($rc) -- systemd restarts it"
  exit "$rc"
}

uplink() {
  # streamid publish:<path> is MediaMTX's SRT syntax. No password: see AUTH in
  # server/pc/mediamtx.pc.yml. payload_size/mss: see SRT_PAYLOAD in the env.
  local url="srt://${SRT_HOST}:${SRT_PORT}?streamid=publish:${STREAM}&latency=${SRT_LATENCY}&payload_size=${SRT_PAYLOAD}&mss=1200"
  echo "uplink 127.0.0.1:${LOOP_PORT} -> srt://${SRT_HOST}:${SRT_PORT} path ${STREAM} (latency $((SRT_LATENCY / 1000)) ms)"
  # localaddr: listen on the loopback only, never on wwan0/tailscale0.
  # timeout (us): if the recorder stops feeding us for 10 s, exit, so systemd
  #   restarts us instead of holding a silent SRT session open.
  # overrun_nonfatal: a stall on the SRT side drops video, never crashes.
  exec ffmpeg -hide_banner -loglevel warning -nostdin \
      -fflags nobuffer -analyzeduration 3000000 \
      -f mpegts -i "udp://127.0.0.1:${LOOP_PORT}?localaddr=127.0.0.1&timeout=10000000&overrun_nonfatal=1&fifo_size=50000" \
      -map 0:v -c copy -f mpegts "$url"
}

case "${1:-}" in
  record) record ;;
  uplink) uplink ;;
  *) echo "usage: $0 record|uplink  (run by baja-video*.service -- by hand use /opt/baja/video.sh)" >&2; exit 2 ;;
esac
