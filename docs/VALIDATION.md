# Validation report — CAN telemetry module (bench, December 2026)

**English** · this report is in English, like the manual. A summary in Portuguese is in
[`README.pt-BR.md`](../README.pt-BR.md#validação).

This is the validation of the telemetry system in this repository: the car module (Raspberry Pi
Zero 2 W, CAN HAT, 4G modem, camera) and the pit station (Mosquitto, Telegraf, InfluxDB, Grafana,
MediaMTX). It is written for two readers:

- **someone deciding whether to trust this system** — what was measured, against which criterion,
  and what was *not* covered;
- **a team that wants to repeat the tests** on its own build — the bench, the test nodes, the
  instruments and the method behind every number.

The tests come from the requirement list of the undergraduate thesis that this system is the
reference application of (see [Related repository](../README.md#related-repository)). Test IDs
(`TST-xxx`) and requirement IDs (`REQ-xxx`) are kept so the results can be traced back to it. The
[`MANUAL.md`](MANUAL.md) Part 20 has the earlier bring-up numbers (RAM budget, CPU, unattended boots);
this report does not repeat them.

---

## Contents

1. [What was validated, and what was not](#1-what-was-validated-and-what-was-not)
2. [Results at a glance](#2-results-at-a-glance)
3. [The test bench](#3-the-test-bench)
4. [Methods used by more than one test](#4-methods-used-by-more-than-one-test)
5. [CAN bus](#5-can-bus)
6. [Power, boot and storage](#6-power-boot-and-storage)
7. [Link loss and data integrity](#7-link-loss-and-data-integrity)
8. [Pit station](#8-pit-station)
9. [Video](#9-video)
10. [Electrical robustness (ISO 16750-2)](#10-electrical-robustness-iso-16750-2)
11. [Findings that are not pass/fail](#11-findings-that-are-not-passfail)
12. [Repeating this on your own build](#12-repeating-this-on-your-own-build)

---

## 1. What was validated, and what was not

**Validated, on the bench, 1–5 December 2026:** 23 tests on the complete car module, powered from a
bench supply at 12 V, with two STM32 boards standing in for the car's ECUs on a real CAN bus, sending
over the real 4G modem (and over Wi-Fi where the test was about the software chain, not the radio) to
the pit server. Two of the tests ran for 4 h 30 min each, one of them outdoors over 4G.

**Not validated — read this before relying on the system:**

| Not covered | Why it matters |
|---|---|
| **The real car.** No test ran on the vehicle, its harness or its ECUs | Vibration, ignition noise and the real bus load are untested |
| Vibration, mechanical shock, IP6K9K (water and dust) | The SD card, the antenna connectors and the HAT stack are the likely weak points |
| Climatic chamber (high and low temperature) | Only ambient tests (section 6.4), max. ~70 °C CPU outdoors |
| ISO 16750-2 transients: load dump, starting profile, momentary drops | Only slow voltage ramps, steady 9–16 V, reverse polarity and CAN shorts were done |
| The final wiring harness and the power branch of the car | The bench used short leads and a lab supply |
| Long-term SD card wear | Days of operation, not a season |

The two test boards send the car's real message set (DBC v0.3) at fixed values, not real sensor
data. That is enough to measure loss, latency and integrity; it says nothing about the sensors.

---

## 2. Results at a glance

All 23 tests passed against their criteria. "Bench" means a lab supply at 12 V unless the test
says otherwise.

| Test | What | Criterion | Result | |
|---|---|---|---|---|
| [TST-303](#tst-303--the-module-does-not-disturb-the-bus) | CAN bus, module listen-only | No errors; module sends nothing | 600 s, 150 010 frames: TX 0, errors 0, 0 lost | ✅ |
| [TST-307](#tst-307--timestamp-jitter) | Timestamp jitter | ≤ 0.7 ms (half of max − min interval) | **0.175 ms** with agent and video running | ✅ |
| [TST-305](#tst-305--time-to-the-first-recorded-sample) | Time to first recorded sample | ≤ 60 s | **51.0 s** mean from kernel start (5 boots) — see the note | ✅ |
| [TST-306](#tst-306--current-at-12-v) | Current at 12 V, video uplink on | Mean ≤ 0.48 A | **0.403 A / 4.83 W** (0.255 A without video) | ✅ |
| [TST-502](#tst-502--inrush-and-the-1-a-input-fuse) | Inrush vs the 1 A input fuse | Below the fuse curve | **1.88 A for 3.6 ms** at start; < 1.5 A at modem attach | ✅ |
| [TST-310](#tst-310--temperature-in-the-enclosure) | 1 h in the closed enclosure | No throttling | max. 61.2 °C, `get_throttled` 0x0 throughout | ✅ |
| [TST-311](#tst-311--free-space-on-the-card) | Free space on the SD card | ≥ 5.1 GB | 54.66 GB (64 GB card) | ✅ |
| [TST-308](#tst-308--power-cut-without-shutdown) | Power cut, no shutdown (×3) | ≤ 5 s lost, no corruption | **0.19 / 0.19 / ≤ 0.3 s**; all sessions verify OK | ✅ |
| [TST-309](#tst-309--clock-at-boot-with-no-network) | Clock at boot, no network | Error ≤ 0.6 s | +0.242 / +0.047 / −0.472 s (DS3231 RTC) | ✅ |
| [TST-608](#tst-608--5-minutes-without-a-link) | 5 min with no link | All data arrives, original timestamps | 30 514 points, **0 missing** | ✅ |
| [TST-405](#tst-405--45-hour-session) | 4 h 30 min session (×2) | No failure, no loss | **0 lost** of 2.4 M frames; card = server, point for point, through 24 real 4G drops | ✅ |
| [TST-609](#tst-609--continuous-on-board-video) | On-board video, whole session | Continuous recording | 271 × 60.0 s segments, **0 gaps** | ✅ |
| [TST-404](#tst-404--car-to-server-latency) | Car → server latency over 4G | P95 ≤ 1 s | **P95 0.66 s** with video, 0.49 s without | ✅ |
| [TST-403](#tst-403--sample-to-screen-latency) | Sample → Grafana screen | ≤ 5 s | **≤ 1.40 s** over 4G (n = 12) | ✅ |
| [TST-406](#tst-406--threshold-alerts) | Fuel and battery alerts | Fire at the threshold | Fire at ≤ 20 % and ≤ 10.0 V, not at 21 % / 10.1 V | ✅ |
| [TST-407](#tst-407--no-data-indicator) | "Time since last data" indicator | Shows the interruption | Red in 6.0–7.0 s for link, CAN and server failures | ✅ |
| [TST-601](#tst-601--can-you-recognise-an-object) | Object recognisable on video | ≥ 13 px for 0.5 m at 15 m (Johnson) | **≈ 32 px** | ✅ |
| [TST-602](#tst-602--frame-rate) | Video frame rate | ≥ 15 fps | 20.00 on board, **19.63** received over 4G | ✅ |
| [TST-603](#tst-603--video-delay) | Video delay to the pit | ≤ 15 s | 4G: WebRTC **~1.9 s**, HLS **~2.1 s** | ✅ |
| [TST-604](#tst-604--supply-from-9-v-to-16-v) | Supply 9 V, 12 V, 16 V, 10 min each | Class A | No reset, no throttling, 0 frames lost at all three | ✅ |
| [TST-605](#tst-605--slow-voltage-decrease-and-increase) | Slow voltage decrease and increase | Class C (recovers by itself) | Off at 8.70–8.84 V, back by itself at 9.20–9.48 V | ✅ |
| [TST-606](#tst-606--reverse-polarity) | Reverse polarity, −14 V for 60 s | Class A afterwards | **3 µA** reverse; full recovery at 12 V | ✅ |
| [TST-607](#tst-607--can_h-and-can_l-shorted-to-ground) | CAN_H / CAN_L shorted to ground, 60 s | No damage; recovers by itself | Module always error-active; bus back ≤ 0.5 s after release | ✅ |

Two things the results depend on — `fsync_s: 1` and the relay voltage supervisor — may be missing
from an older install; see [3.1](#31-device-under-test).

---

## 3. The test bench

```
                     ┌──────────── bench supply 0–30 V / 10 A ────────────┐
                     │                                                    │
               TY720 (A) in series                               TY720 (V) at the module input
                     │                                                    │
              1 A F fuse → relay voltage supervisor → 12→5 V converter → Pi Zero 2 W
                                                                           ├─ CAN HAT (MCP2515, listen-only)
     STM32 board A ─┐                                                      ├─ SIM7600G-H 4G modem
                    ├──── CAN bus, 500 kbit/s, terminated ─────────────────┤
     STM32 board B ─┘                                                      ├─ IMX219 camera
     (ST-Link on B, read-only, to see its error counters)                  └─ DS3231 RTC

        4G (or Wi-Fi) ──► Tailscale ──► pit PC: Mosquitto → Telegraf → InfluxDB → Grafana; MediaMTX
```

### 3.1 Device under test

| Item | As tested |
|---|---|
| Computer | Raspberry Pi Zero 2 W, Raspberry Pi OS Lite 64-bit (Trixie), kernel `6.18.50+rpt-rpi-v8` |
| CAN | RS485 CAN HAT (MCP2515, 12 MHz crystal, SIT65HVD230 transceiver), `can0` at 500 kbit/s, **listen-only** |
| Modem | SIM7600G-H, LTE, Brazilian carrier (VIVO) |
| Camera | IMX219, 854 × 480 at 20 fps, H.264 at 800 kbit/s, `.ts` segments of 60 s on the card, SRT uplink |
| Clock | DS3231 on software I²C (GPIO 23/24) with `rtc-hctosys` — [MANUAL 7.7.3](MANUAL.md) |
| Power | 1 A fast (F) glass fuse 5×20 mm → **relay voltage supervisor** (YX-X801 module; cuts at 8.45 V, closes at 9.5 V, unloaded) → 12→5 V converter — [MANUAL 3.2](MANUAL.md) |
| Enclosure | PETG, closed, no extra heatsink (TST-310, TST-405 Wi-Fi run) |
| SD card | 64 GB; `/data` on the root partition |
| Software | The agent, DBC v0.3, systemd units and dashboard of this repository |

**Two settings the results depend on**, and that an older install may not have:

1. **`archive: fsync_s: 1`** in `/etc/baja-agent.yaml`. This is now the repository default as well;
   an `agent.yaml` from before December 2026 has `fsync_s: 5`, which lets a power cut cost up to 5 s
   of the on-card archive.
2. **The relay voltage supervisor** in front of the 5 V converter is part of the tested module. Without
   it, a slow ramp of the supply (a weak battery) can leave the Pi stuck half-booted. It was fitted on
   4 December: TST-605 and TST-606 ran with it and are only valid with it; the earlier tests ran
   without it. It draws ~36 mA with the relay closed, which the current figures of TST-306 and TST-604
   do not include.

### 3.2 The test nodes

Two STM32F103 "Blue Pill" boards on the bus, with a dedicated test firmware — source, build and
flashing in [`car/firmware/test_node/`](../car/firmware/test_node/README.md) (same binary on both;
a jumper on PA0 selects the role). Every frame carries a **per-ID 32-bit counter**, so a missing
counter value is a lost frame, wherever it was lost.

| Board | ID | Rate | Bytes 0–3 | Bytes 4–7 |
|---|---|---|---|---|
| A | `0x005` | 100 Hz, from a hardware timer interrupt | counter (u32 LE) | DWT cycle counter at the interrupt (72 MHz) |
| B | `0` ENGINE_STATUS | 50 Hz | rpm, float32 = 3000 | counter (u32 LE) |
| B | `1` WHEEL_SPEED | 50 Hz | km/h = 40 | counter |
| B | `2` BRAKE_PRESSURE | 20 Hz | bar = 20 | counter |
| B | `3` BRAKE_PRESSURE_REAR | 20 Hz | bar = 16 | counter |
| B | `4` FUEL_LEVEL | 10 Hz | % = 75 | counter |

Total 250 frames/s (~6.5 % of a 500 kbit/s bus). Board B uses the DBC v0.3 layout, so the agent
decodes it like the car; `0x005` is not in the DBC and the agent ignores it. Board B sends from a
1 ms timer with a fixed schedule (never two frames in the same millisecond), counts a frame even when
no mailbox is free (so loss at the source shows up as a gap), and restarts its CAN controller by
software 500 ms after a bus-off.

The values of board B can be changed at run time (a step on the rpm for latency tests, any value for
alert tests) through its serial port or by writing its RAM through the ST-Link without stopping it.

### 3.3 Instruments

| Instrument | Used for |
|---|---|
| 2 × Yokogawa TY720 digital multimeters, **calibrated** (RBC-accredited certificates, DC A and DC V) | Current in series (A terminal) and voltage at the module input, logged at 1 sample/s |
| FNIRSI 1014D oscilloscope, floating (phone charger / power bank, no USB to the PC) + 0.1001 Ω shunt (4-wire measured) | Inrush and modem attach peaks (TST-502) |
| ST-Link V2, hot-plug (no reset, no halt) | Error counters (TEC/REC, bus-off) of board B; RAM writes for steps |
| Bench supply Kuaiqu SPS-C3010S, 0–30 V / 10 A | Module supply, voltage tests, reverse polarity |
| Tape measure, printed target | TST-601 |

Clocks: the Pi and the pit PC were checked against NTP (SNTP query from the PC, the Pi's chrony)
before every timing test, and the offset was applied.

---

## 4. Methods used by more than one test

**Frame loss, from the counters.** `candump -L can0` on the Pi for the whole test; afterwards, per
ID, `expected = last − first + 1` and `lost = expected − distinct counters received`. A counter that
arrives twice is a *duplicate*, counted apart: CAN nodes retransmit a frame that saw an error after a
receiver had already accepted it, so a few duplicates with no loss are normal.

**"Card = server", point for point.** The agent writes every point it sends into the session archive
on the SD card ([MANUAL 11.7](MANUAL.md)), each with a sequence number `seq`. After the test, the
archive is copied to the PC and every `(measurement, seq, timestamp)` of the window is looked up in
InfluxDB. Result: points missing on the server, points with a different timestamp, extra points.
`seq` must have no gaps on the card.

**Module health in the background.** A small logger on the Pi writes a CSV line every few seconds:
CPU temperature, `vcgencmd get_throttled`, boot ID, free memory, `can0` state and counters, modem
state, free space, spool size. It is started with `setsid nohup … </dev/null &` so it survives the SSH
session dropping when the network goes. The agent's own `health` messages (every ~10 s, in InfluxDB)
are the second source.

**A test header for every run.** Date and time, agent checksum, `uname -r`, supply, instruments,
condition (agent / video / uplink) and **which interface the route to the server uses**
(`ip route get <server>`). A "4G test" that actually went out on Wi-Fi is the easiest mistake to make
on this bench; when Wi-Fi had to stay off, a watchdog script kept `wlan0` down.

**Power cuts** are made at the supply, without `shutdown`. Afterwards, every interrupted session must
pass `python3 /opt/baja/session_export.py verify <session>`.

---

## 5. CAN bus

### TST-303 — The module does not disturb the bus
*REQ-069.* **Criterion:** no errors; the module transmits nothing.

**Procedure.** Both boards on the bus, agent and video running. Snapshot of
`ip -details -statistics link show can0` before and after; `candump -L can0` for 600 s; loss from the
counters. Board B's error counters read through the ST-Link afterwards.

**Result — pass.** 600 s, 150 010 frames: TX 0 packets; RX/TX errors, bus errors, error-warning,
error-passive, bus-off all 0; controller ERROR-ACTIVE throughout; 0 lost on every ID (rates 100.00 /
50 / 50 / 20 / 20 / 10 Hz). Board B: TEC 0, REC 0. Seven duplicates (retransmissions), no loss.

*Note.* An MCP2515 in listen-only mode sends no error frames and may not count bus errors; "0 errors"
is what the module sees. The nodes' counters (TEC/REC 0) are the other side of the check.

*Also checked (feasibility only, not part of the design):* with `can0` temporarily in normal mode, the
same hardware sent 6 000 frames at 10 Hz for 10 min with 0 TX errors, 0 frames lost on the nodes and
TEC/REC 0. The module stays **listen-only** in the car (design rule 1).

### TST-307 — Timestamp jitter
*REQ-013.1.* **Criterion:** half of (max − min) of the interval between arrivals of a 10 ms message
≤ 0.7 ms, with agent and video running.

**Procedure.** `candump -L can0,005:7FF` for 60 s, once with agent and video stopped, once with
both running (`video.sh live`, load average 0.8). Intervals between consecutive *distinct* counters
(the first reception of a retransmitted frame is kept).

**Result — pass.**

| Condition | Frames | Std. dev. | Max − min | **Half** | Lost |
|---|---|---|---|---|---|
| Agent and video stopped | 6 000 | 0.045 ms | 0.961 ms | 0.481 ms | 0 |
| Agent + video | 5 999 | 0.029 ms | 0.350 ms | **0.175 ms** | 0 |

The source has no jitter: board A's DWT shows exactly 720 000 cycles (10.00000 ms) between every
interrupt. The result includes arbitration delay — board B's IDs have higher priority and can hold
`0x005` back by up to ~0.27 ms. Fitting the timestamps to the counter gives a clock drift of −15 ppm
between the board's crystal and the Pi. Conclusion: the Pi's receive timestamp is good enough; no
timestamp needs to be added at the node.

### TST-607 — CAN_H and CAN_L shorted to ground
*REQ-049, ISO 16750-2 4.10.2.* **Criterion:** no permanent damage; recovers by itself.

**Procedure.** Both boards sending. With a jumper to the supply negative, CAN_H to ground for 60 s,
release; then CAN_L to ground for 60 s. At 12 V and again at 16.0 V. `can0` snapshot before, during
and after; agent journal; board B's counters through the ST-Link.

**Result — pass.** The module stayed ERROR-ACTIVE in every step, with 0 bus errors, 0 bus-off and
TX 0, and the agent never restarted (`NRestarts` 0). CAN_L to ground had no visible effect. CAN_H to
ground stops the bus (the ID disappears for the length of the short: 66.4 s and 65.8 s); after
release the bus was back within 0.5 s, at the test node's first controller restart. No damage.

*For the real car:* recovery after CAN_H–GND depends on the **nodes** recovering from bus-off. Check
it on the car's ECUs; the test nodes here do it in software after 500 ms.

---

## 6. Power, boot and storage

### TST-306 — Current at 12 V
*REQ-033.4.* **Criterion:** mean current ≤ 0.48 A with the video uplink on.

**Procedure.** One TY720 in series on +12 V through the **A** terminal (not mA: its higher burden
lowers the module voltage and the regulated load then draws *more* current), the other on the module
input, both logging at 1 s. Supply adjusted to 12.00 V at the module input. Uplink over 4G with Wi-Fi
held off. Two 10 min windows marked on the Pi's (NTP) clock: video uplink on (`video.sh live`), then
off (`video.sh off`). Statistics with 5 s trimmed from each edge.

**Result — pass.**

| Window | Mean current | Voltage | Mean power | P95 | Max (1 s samples) |
|---|---|---|---|---|---|
| Video uplink on | **0.403 A** | 12.003 V | **4.83 W** | 0.451 A | 0.518 A |
| Video uplink off | 0.255 A | 12.027 V | 3.07 W | 0.285 A | 0.313 A |

Almost all of the difference (+0.147 A) is the modem transmitting video. A 1 s logger cannot see the
modem's millisecond transmit bursts; peaks are TST-502.

### TST-502 — Inrush and the 1 A input fuse
*REQ-033.4, REQ-033.6.* **Criterion:** start-up and network-attach peaks below the curve of the 1 A
fuse at the module input.

**Procedure.** 0.1001 Ω shunt in the negative lead, FNIRSI 1014D floating (powered from a power bank,
no USB), probe ×1, DC. CAN harness disconnected from the module so the CAN ground cannot bypass the
shunt. Single-shot trigger on switch-on; then trigger armed at 1.5 A from 3 s after switch-on until the
modem had connected.

**Result — pass.** Start-up: **1.88 A peak, 3.6 ms pulse**. Against IEC 60127-2 sheet 1 (F fuse),
that is below 2.1 A (the lowest multiple at which the standard requires the fuse to open, within
30 min) and far from 2.75 A, where a fast fuse may open in 10 ms. Modem registration and connection:
nothing above 1.5 A. Steady state 0.2–0.3 A without video, 0.403 A with (TST-306) — 40 % of rating.
A time-lag (T) fuse would leave even more margin.

### TST-305 — Time to the first recorded sample
*REQ-071.* **Criterion:** first sample written to the card ≤ 60 s after power-on.

**Procedure.** `sync`, cut the supply, wait ~10 s, restore it; repeat 5 times. After each boot, read
from the journal (monotonic clock) and the session's `manifest.json`: agent up, CAN open, MQTT
connected, first sample written.

**Result — pass, counted from kernel start:**

| Boot | Agent up | CAN open | MQTT connected | **First sample** |
|---|---|---|---|---|
| 1 | 51.6 s | 51.7 s | 55.1 s | **51.7 s** |
| 2 | 50.6 s | 50.8 s | 54.9 s | **50.8 s** |
| 3 | 51.0 s | 51.1 s | 54.3 s | **51.1 s** |
| 4 | 50.7 s | 50.8 s | 54.6 s | **50.8 s** |
| 5 | 50.2 s | 50.8 s | 53.4 s | **50.8 s** |

> **Read this before quoting the number.** These times start at the kernel. The Pi's boot firmware
> takes another **~9 s** before the kernel (measured once, ±1 s), so from the moment power is applied
> the first sample arrives at **~60 s** — at the limit of the criterion. The criterion was judged from
> kernel start.

*Why it takes this long, and how to shorten it.* `systemd-analyze` shows the agent waiting for
`network.target`, which is ready only after NetworkManager (23.6 s) and cloud-init (4.1 s); the agent
itself then needs ~5–6 s to import Python on the Zero 2 W. Neither CAN nor writing to the card needs
the network — the agent already buffers when there is no link. Removing `network.target` from the
unit's `After=` and disabling cloud-init should bring the first sample to roughly 26 s after kernel
start. **That estimate was not measured.**

### TST-310 — Temperature in the enclosure
*REQ-028.* **Criterion:** no throttling (`get_throttled` = 0x0) after 1 h in the closed enclosure with
everything running.

**Procedure.** Closed PETG enclosure, no extra heatsink; agent, video recording and uplink running.
Logger every 5 min plus the agent's `health` every ~10 s (357 readings).

**Result — pass.** 54.8–**61.2 °C** in the first hour, `get_throttled` 0x0 in every reading. Over the
whole 4 h 30 min of TST-405 the maximum was 67.7 °C, with ~5 °C bumps while the spool was written and
replayed after link cuts. Outdoors in daylight over 4G (module out of the enclosure) the maximum was
69.8 °C. Soft throttling starts at 80 °C.

*Limits.* Air temperature was not recorded (the run was overnight, indoors). In the enclosure run the
uplink went over Wi-Fi, so the modem was not transmitting.

### TST-311 — Free space on the card
*REQ-086.1.* **Criterion:** ≥ 5.1 GB free at the start of a session.

**Result — pass.** 54.66 GB free on a 64 GB card. What fills the card is on-board video (~0.4 GB/h
at 800 kbit/s, measured over 4 h 30 min in TST-405); a telemetry session is a few MB.

### TST-309 — Clock at boot with no network
*REQ-050.* **Criterion:** clock error ≤ 0.6 s at boot, before any network time.

**Procedure.** DS3231 on software I²C, `rtc-hctosys` installed ([MANUAL 7.7.3](MANUAL.md)). Power off,
wait, power on **without internet**. After NTP comes back, the true time of the instant the RTC set the
clock is rebuilt from the monotonic clock:
`true(event) = now − (monotonic_now − monotonic_event)`, and the journal is checked to confirm that
the RTC set the clock *before* chrony synchronised.

**Result — pass.**

| Off for | Error | Set by | NTP sync |
|---|---|---|---|
| 2.5 min | +0.242 s | RTC, 15.1 s after boot | 52.0 s |
| 30 min | +0.047 s | RTC, 15.3 s | 52.6 s |
| 3 h 18 min, unplugged (RTC on its coin cell) | −0.472 s | RTC, 15.8 s | 40.5 s |

The error is dominated by the *phase* left by the last write of the RTC (chrony's 11-minute RTC
sync), not by the time off: the DS3231 drift (±2 ppm) accounts for at most ±24 ms in 3 h. Margin to
the criterion in the worst run: 0.13 s.

---

## 7. Link loss and data integrity

### TST-308 — Power cut without shutdown
*REQ-012.* **Criterion:** at most 5 s of data lost per cut, and nothing already written corrupted.

**Procedure.** `fsync_s: 1` (see [3.1](#31-device-under-test)). Board B sending, agent and video
running. Three cuts at the supply. The PC recorded every MQTT message for the whole test, with
arrival times corrected by SNTP. Loss = data that reached the server but is not on the card.

**Result — pass.**

| Cut | Last point on the card vs last point on the server | Loss |
|---|---|---|
| 1 | card ahead of the server by 0.24 s (the uplink was behind) | ≤ ~0.3 s (bound) |
| 2 | server 0.19 s ahead of the card | **0.19 s** |
| 3 | server 0.19 s ahead of the card | **0.19 s** |

All three interrupted sessions pass `session_export.py verify` (`RESULT OK`, with the expected
`clean_shutdown false` warning).

*Limit of the method.* The card stores the decimated stream, not the CAN counters, so the loss is
measured against the server rather than against board B's counter.

### TST-608 — 5 minutes without a link
*REQ-088.* **Criterion:** everything generated while the link was down reaches the database after
reconnection, with its original timestamp.

**Procedure.** Link cut for 5 min 8 s by `tailscale down` on the pit PC — from the car's side the
packets simply vanish, like a dead radio, with no notice to the Pi. Then card = server comparison.

**Result — pass.**

| Event | Time |
|---|---|
| Link cut | 22:59:48 |
| Agent notices (MQTT keepalive) and starts spooling to disk | +31 s |
| Peak spool | 1 123 files / 5 MB |
| MQTT reconnects | 23:05:16 |
| Spool empty | 23:07:54 (~2.5 min of replay) |
| Points on the card / **missing on the server** | 30 514 / **0**, 0 with a different timestamp |

The 31 s between the cut and its detection are covered by the MQTT client's own queue (live telemetry
is published at **QoS 1** and only counts as sent when the broker acknowledges it); everything after
that goes through the disk spool.

*Limit.* If the Pi reboots while batches are still in the MQTT client's memory queue, those points are
on the card but are not resent automatically — recover them with `session_export.py`.

### TST-405 — 4.5-hour session
*REQ-011, REQ-026.* **Criterion:** 4 h 30 min with no failure and no loss.

Run twice, together with TST-609 (video):

| | Run 1 — controlled | Run 2 — close to real |
|---|---|---|
| Link | Wi-Fi | **4G**, Wi-Fi held off |
| Module | closed enclosure | outdoors, daylight, out of the enclosure |
| Link failures | 2 planned 15-min cuts + 2 unplanned short ones | 2 planned 15-min cuts + **24 spontaneous 4G drops** (7 s to 5 min) |
| CAN frames | 2 445 088, **0 lost** | 2 445 086, **0 lost** |
| Points card / server | 942 201 / 942 201 | 943 171 / 943 171 |
| Missing / different timestamp / extra | 0 / 0 / 0 | 0 / 0 / 0 |
| Agent drops and errors (`queue_dropped`, `archive_dropped`, `archive_errors`) | 0 | 0 |
| Pi reboots | 0 | 0 |
| CPU temperature | 54.8–67.7 °C | 55.8–69.8 °C |
| `get_throttled` | 0x0 always | 0x0 always |
| Min. free memory | 155 MB | 152 MB |

**Result — pass.** In run 2 the carrier dropped the link on its own about every 11 minutes (the modem
loses registration and comes back in 2–3 s with a new IP; MQTT reconnects after it notices). Short
drops are absorbed by the MQTT client's QoS 1 queue, the ~5-minute ones by the disk spool (up to
~1 000 files, empty again within ~7 minutes). Not one point was missing on the server in any of the
24 drop windows (73 186 points generated inside them).

On the card, per message: ENGINE_STATUS and WHEEL_SPEED at 16.67 Hz, the two brake pressures at
~12 Hz, FUEL_LEVEL at 0.93 Hz, with no gap — the agent writes to the card regardless of the link.
(These rates are below the configured `rates:`; see [11](#11-findings-that-are-not-passfail).)

---

## 8. Pit station

### TST-404 — Car-to-server latency
*REQ-018.1.* **Criterion:** from send on the car to arrival at the server, P95 ≤ 1 s, over 4G.

**Procedure.** On the PC, subscribe to `baja/car1/telemetry` with the read-only `pit` account and
record the arrival time of every message, corrected by the PC's SNTP offset. Each message is a batch
(up to 200 ms or 500 points); latency = arrival − timestamp of the newest line in the batch (an upper
bound by a few ms). 10 min with the video uplink on, 10 min with it off.

**Result — pass.** With video: P50 0.12 s, **P95 0.66 s**, P99 0.94 s. Without video: P50 0.14 s,
**P95 0.49 s**. Video shares the radio link and stretches the tail.

### TST-403 — Sample-to-screen latency
*REQ-017, REQ-018.* **Criterion:** ≤ 5 s from the sample to the Grafana screen.

**Procedure.** Steps in the rpm of board B, made by writing its RAM through the ST-Link in hot-plug
mode (no reset, no halt) — a jumper on a pin bounces too much. Mark = `_time` of the first
ENGINE_STATUS.rpm point with the new value (Pi on NTP). Database: a script queries InfluxDB every
~0.1 s and records the first query that returns the new point. Screen: a script in the browser reads
the "Last" value of the rpm panel every 20 ms and records when it changes. Dashboard refresh: 1 s.

**Result — pass.** Over 4G: database 0.13–0.70 s, **screen 0.49–1.40 s** (n = 12). A second 4G
round gave screen ≤ 1.50 s (n = 14); over Wi-Fi, database ≤ 0.74 s.

### TST-406 — Threshold alerts
*REQ-027, REQ-097.* **Criterion:** the alert fires at the threshold.

**Procedure.** Fuel: board B's FUEL_LEVEL set to 21, 20, 15 and 5 %, then back up. Battery: the DBC
v0.3 has no voltage message, so points were written straight into InfluxDB — this checks the station's
alert, not the CAN path. Alert rules: [`server/grafana/provisioning/alerting/baja-alertas.yml`](../server/grafana/provisioning/alerting/baja-alertas.yml).

**Result — pass.** Fuel reserve fires at 20, 15 and 5 % and not at 21 %; battery low fires at 10.00 V
and not at 10.10 V; both clear when the value goes back. Time from the command to the alert on screen:
9.4–13.5 s, set by Grafana's 10 s evaluation interval.

### TST-407 — "No data" indicator
*REQ-022.* **Criterion:** the station shows that data stopped arriving.

**Procedure.** Three kinds of failure: link (planned `tailscale down` cuts, unplanned drops, and all
24 real 4G drops of TST-405), CAN (bus pair pulled for 37.8 s; board B powered off for 28.9 s), server
(broker stopped for 60 s). A script read the indicator panel every 1 s.

**Result — pass.**

| Failure | Indicator red after | Also |
|---|---|---|
| Link | 6.0–6.7 s | LWT `offline` in ≤ 0.7 s on planned cuts; red on every one of the 24 4G drops |
| CAN harness pulled | 6.4 s | |
| Board B off | 7.0 s | |
| Broker stopped | 6.5 s | no data lost |

*Limit.* The indicator uses the age of the most-delayed message. It cannot tell that a message which
keeps arriving carries a frozen value.

---

## 9. Video

### TST-601 — Can you recognise an object?
*REQ-084.* **Criterion:** a 0.5 m object at 15 m covers ≥ 13 pixels (Johnson criterion, recognition).

**Procedure (equivalent geometry).** Pixels on target depend only on the angle it subtends, so a
200 mm target at 6.0 m equals 0.5 m at 15 m. The space available gave 5.5 m, so the count was scaled by
5.5/6.0. Target: a black 200 × 280 mm frame with a thick X, printed 1:1 on A4, outdoors. Frame taken
from the **on-board recording** (the same picture that goes to the pit) with
`ffmpeg -sseof -2 -frames:v 1`; edges found from brightness profiles on 11 rows and 7 columns.

**Result — pass.** A 0.5 m object at 15 m would cover **≈ 32 px** (30–33), about 2.5 × the criterion.

### TST-602 — Frame rate
*REQ-085.* **Criterion:** ≥ 15 frames/s.

**Procedure.** 10 min. On board: frame timestamps of the 60 s `.ts` segments with `ffprobe`. At the
server: MediaMTX's recording of the same period (fMP4), frames counted from the `moof/tfdt/trun`
boxes.

**Result — pass.** **20.00 fps** on board (as configured), **19.63 fps** received over 4G. The 1.5 %
difference is radio loss: 101 pauses over 100 ms (max. 450 ms); in 6 of 601 seconds the received rate
was below 15.

### TST-603 — Video delay
*REQ-079.* **Criterion:** ≤ 15 s from the camera to the pit screen.

**Procedure.** A local web page on the PC shows the PC clock (offset from NTP measured and applied) and,
side by side, the `car1` stream over WebRTC and over HLS from MediaMTX. The car's camera films a
network-synced phone clock. Five screenshots per run; delay = true time − time shown in each video.
The phone shows whole seconds only, so each reading is a 1 s band.

**Result — pass.**

| Link | WebRTC | HLS |
|---|---|---|
| 4G | **~1.9 s** (worst ≤ 2.8 s) | **~2.1 s** (worst ≤ 3.0 s) |
| Wi-Fi | ~0.8 s (worst ≤ 2.2 s) | ~2.4 s (worst ≤ 3.2 s) |

### TST-609 — Continuous on-board video
*REQ-080.* **Criterion:** the on-board recording covers the whole session even when the link is down
(~1.6 GB in 4 h 30 min).

**Procedure.** During both TST-405 runs, duration and start of every `.ts` segment with `ffprobe`,
size with `stat`.

**Result — pass.** Wi-Fi run: 270 segments × 60.0 s, 0 gaps, 1.76 GB. 4G run: 271 × 60.0 s, 0 gaps,
1.47 GB, through all 24 real drops.

---

## 10. Electrical robustness (ISO 16750-2)

Functional status classes as in ISO 16750-1: **A** — everything works during and after the test;
**C** — a function stops during the test and comes back by itself afterwards.

### TST-604 — Supply from 9 V to 16 V
*REQ-032, ISO 16750-2 4.2.* **Criterion:** class A at 9, 12 and 16 V, 10 min each, with video and
uplink over 4G.

**Procedure.** Supply set on the voltage TY720 at the module input (use the logged value, not the
number on the supply). Current and voltage logged at 1 s; background logger and `candump` on the Pi;
loss from the counters.

**Result — pass.**

| Point | Actual voltage | Current / power | Resets | Throttling | Frames lost |
|---|---|---|---|---|---|
| 9 V | **8.95 V** (606 s) | 0.353 A / 3.16 W | 0 | 0x0 | **0** of 151 502 |
| 12 V | 12.003 V (TST-306 window) | 0.403 A / 4.83 W | 0 | 0x0 | `seq` continuous, 0 gaps (no `candump` in that window) |
| 16 V | **15.97 V** (606 s) | 0.224 A / 3.58 W | 0 | 0x0 | **0** of 151 256 |

Powers at the three points are not directly comparable: they were measured in different boots, and
the modem's transmit power follows the radio signal.

### TST-605 — Slow voltage decrease and increase
*REQ-100, ISO 16750-2 4.5.* **Criterion:** class C — the module may stop, but must come back by
itself.

**Procedure.** With the relay supervisor fitted (see [3.1](#31-device-under-test)). Supply lowered in
0.5 V steps (~30 s each) to 0 V and raised back to 12 V; a second run held ~30 s per point around the
threshold. Both TY720s logging; background logger on the Pi. Afterwards: `verify` on every session and
the fsck output of every boot.

**Result — pass.**

| | Run 1 | Run 2 |
|---|---|---|
| Cut-off (input voltage, loaded) | 8.84 → 8.70 V | 8.75 → 8.70 V |
| Below cut-off | module draws nothing; supervisor alone ≤ 4.5 mA | same |
| At 9.0 V on the way up | stays off | stays off |
| Back on by itself | 9.20 → 9.48 V, normal boot, data at the pit ~50 s later | 9.30 → 9.48 V, same |

Sessions verify OK; fsck found only the dirty bit on the FAT boot partition, no ext4 errors. Loaded
thresholds sit 0.2–0.3 V above the unloaded setting (8.45 / 9.5 V): drop in the leads and the ammeter.

**Why the supervisor is there.** It turns a slowly rising supply into a clean step. A Pi fed by a
regulator that starts conducting at a few volts can begin booting below the voltage it needs and hang
with the LED on until power is cycled — the case a weak battery at the start of a run produces.

### TST-606 — Reverse polarity
*REQ-048, ISO 16750-2 4.7.* **Criterion:** class A after the test.

**Procedure.** CAN harness **disconnected** (the test boards must not see the reversed supply).
−14 V for 60 s with the supply current limit at 0.1 A, current on the TY720 in mA. Then correct
polarity, harness back, 12 V, and a full check: `systemctl is-active baja-agent baja-video baja-modem
can0`, `ip -details link show can0`, `mmcli -m any`, newest session in `/data/sessions`,
`vcgencmd get_throttled`.

**Result — pass.** Reverse current **3 µA** (the supervisor's relay stays open, so the converter never
sees the reversed voltage); supply in constant voltage, nothing warmed up. Back at 12 V the module came
up completely by itself: services, CAN with all six IDs, modem, recording and uplink.

---

## 11. Findings that are not pass/fail

Things the tests turned up that a team using this system should know.

| Finding | What to do about it |
|---|---|
| **4G drops are normal.** Outdoors on one carrier, the link dropped by itself every ~11 min on average (7 s to 5 min) | Nothing is lost (TST-405), but the pit screen will go red now and then. Expect it |
| **Data budget:** ~0.35 GB/h sent with the video uplink on (1.61 GB in 4 h 35 min); telemetry alone ~54 kbit/s | Size the SIM plan for the race days; `video.sh record` keeps video on board only |
| **The Pi rebooted when the LTE antennas were put back** (2 out of 2). Cause not measured (ESD at the connector, or the modem's attach current) | Do not handle the antenna connectors with the car powered; secure them against vibration |
| **The agent publishes below the configured rates** (20 Hz configured → 16.7 Hz and ~12 Hz on the card), because decimation is by minimum interval | Ask for a bit more than you need in `rates:`, or check the archive |
| **Heavy analysis on the Pi can crash it.** A script that loaded a 112 MB `candump` into memory ran the Zero 2 W out of RAM; the hardware watchdog rebooted it and data was flowing again within a minute | Copy logs to the PC and analyse there |
| **Duplicated CAN frames** (a few per million, never a loss): node retransmissions after a bus error, in short bursts. Source not identified | Count duplicates apart from losses; watch them on the car |
| Time to first sample is ~60 s from power-on (TST-305) | The first minute of a run is not recorded. See TST-305 for the fix |

---

## 12. Repeating this on your own build

**The minimum bench.** Two microcontroller boards on the bus that put a per-ID counter in every frame
(section 3.2 — any MCU with a CAN controller will do), a bench supply you can set to 9, 12 and 16 V and
reverse, one logging multimeter in series and one across the input, and the pit server of this
repository. An oscilloscope with a low-value shunt for the inrush test. Calibrated meters make the
current and voltage numbers citable; the rest of the tests need none.

**Suggested order** (each step uses what the previous one proved):

1. TST-311, TST-303, TST-307 — software only, nothing to wire.
2. TST-305 — only switching the supply.
3. Meters in place: TST-306, TST-502, TST-604.
4. TST-308 and TST-309 (needs the RTC).
5. Link tests: TST-404, TST-403, TST-608, TST-602, TST-603.
6. Long run overnight: TST-405 + TST-609 + TST-310 together.
7. Station checks: TST-406, TST-407.
8. Destructive-risk tests last, after a backup of the SD card: TST-607, TST-605, **TST-606 last of all**.

**Rules that saved this campaign:**

- Record which interface carries the uplink in every test (`ip route get <server>`).
- Start background loggers with `setsid nohup … </dev/null &`; plain `nohup` dies when Wi-Fi drops.
- Mark time windows only after `timedatectl show -p NTPSynchronized` says `yes` — the clock can jump
  minutes right after boot on a Pi without an RTC.
- Take voltages from the meter's log, not from the number dialled on the supply (9 V dialled was
  8.95 V at the module).
- Changing the range of an ammeter in series opens the circuit and reboots the module.
- Never use `pkill -f` with a pattern that also appears in your own SSH command line; use a PID file.
- Analyse on the PC, not on the Pi.

**Adapting the criteria.** The criteria above are this team's requirements for a Baja SAE car — a
60 s boot, a 0.48 A budget, a 5 s screen latency. Write down your own before testing, so a result
cannot quietly redefine its own pass mark.
