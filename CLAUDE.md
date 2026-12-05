# Project context — Poli Baja CAN Telemetry Module

Read this before touching anything in this repo. It exists so a new session doesn't have to
re-derive the design from 100 KB of guides.

**`docs/MANUAL.md` is the single instruction document** — build, run and debug, in bring-up order,
from an unopened Pi to live data. Every other file in `docs/` is superseded as instructions and
carries a banner saying so; they are kept for reasoning, BOM and sources. Where they disagree with
the manual, **the manual wins.**

The one exception is **`docs/INIT.md`**, which is current: a first-time-setup checklist for the PC
and the Pi, plus what a test day costs on each. It holds no instructions of its own — every step
names the Part of the manual that owns it. Keep it that way; if you find yourself explaining
something new in it, that explanation belongs in the manual with a pointer from here.

## What this is

Embedded telemetry for the Poli Baja car. CAN bus acquisition on a Raspberry Pi in the vehicle (a
**Zero 2 W** is the one going to the car; the 3B+ is the other supported board), 4G uplink, and a
dashboard the team can open from the paddock. It is a student-team project: cheap, reproducible, and
built to survive a rural track with no Wi-Fi and a link that drops.

**Current phase:** moving the proven bench to the car. The full software chain is validated end to
end against forged CAN frames, **and on 2026-10-11 the Pi Zero 2 W was brought up on the bench with
the real CAN HAT (two STM32 nodes on the bus), the real camera and the real 4G modem, and passed four
unattended power-cycle boots, one of them on 4G only** — manual Part 20 has the numbers. The server
moved from Oracle Cloud to **a team PC reached over Tailscale** (see below). Nothing has been
validated on the real car yet.

## The stack, end to end

```
car ECUs → CAN bus → MCP2515 (SPI, listen-only) → baja_agent.py
SIM7600 GNSS ────► mmcli --location-get ──────────────► ↑ (same sample queue)
              ↓ decode with baja.dbc, decimate, batch, spool to disk
              ↓
         4G modem ──► Tailscale (WireGuard) ──► the team PC
                                                    │
                                          Mosquitto :1883
                                              ├──► Telegraf ──► InfluxDB ──► Grafana
                                              └──► dashboard/app.py (Streamlit)
```

The MQTT payload **is InfluxDB line protocol**. That is what makes Telegraf need zero glue code,
and why the same payload works identically on the bench, on the PC server, and on any cloud server
this ever moves to. It is also why the bench can run one container instead of four:
`dashboard/app.py` parses that same line protocol itself (`dashboard/lineproto.py`, ~120 lines, no
dependencies) and keeps a rolling window in RAM.

## The server moved off Oracle — read this before "fixing" anything

Oracle Always Free ARM capacity in `sa-saopaulo-1` is **exhausted** — refused at 2 OCPU / 12 GB and
again at 1 OCPU / 6 GB, and that region has exactly one availability domain, so there is no other AD
to try. The Oracle machinery is still in the repo and still correct, but it is **not in use**:
everything under **`_old/server/`** — the six-container compose file, `setup.sh` (the private MQTT
CA), `caddy/`, `mediamtx/`, `oracle/` and the micro variant. Appendix B of the manual has the full
story.

**In use:** `server/pc/`. Mosquitto + Telegraf + InfluxDB + Grafana (+ MediaMTX for the camera) on
a Windows PC with Docker Desktop, reached over Tailscale.

Two consequences worth holding in your head:

1. **There is no TLS, deliberately.** Tailscale is WireGuard — the transport is already encrypted
   and authenticated, and the broker is not reachable from the internet. The MQTT passwords and
   `server/mosquitto/acl` are still there and still matter: Tailscale controls *which machines*
   reach the port, the ACL controls *what each account may do*. Do not "add TLS back" without
   reading Part 8 of the manual.
2. **The server is not always on, and that is the design.** Design rule 2 absorbs it: the agent
   spools to disk and backfills at the original timestamps. A test day with the PC switched off is
   captured in full. The one follow-up is that the downsample task only looks back six hours, so a
   backfill older than that needs `server/influx/backfill.sh --pc <range>`.

## Hardware, as currently decided

| | |
|---|---|
| Car computer | **Raspberry Pi Zero 2 W (512 MB)**, Raspberry Pi OS **Lite 64-bit** Trixie, Python 3.13 — gated on the bench, Part 20. The Pi 3B+ (1 GB) also works. |
| Modem | Waveshare SIM7600G-H 4G HAT (B) — Micro-USB data, **not** stacked on the header in the car; on a Zero 2 W through a micro-USB **OTG** adapter into the `USB` port |
| CAN | Waveshare RS485 CAN HAT: MCP2515 (**12 MHz** crystal) + SIT65HVD230, SPI0, INT on BCM 25, **listen-only**; 120 Ω by DIP switch; RS485 half unused |
| Bench CAN nodes | 2× STM32F103 Blue Pill + MCP2551, firmware in `car/firmware/` — manual Part 12.6 |
| RTC | DS3231 + CR2032 on software I²C, GPIO 23 (SDA) / 24 (SCL) — fitted on the bench Zero 2 W 2026-12-02 |
| Power | 5 V @ 4 A automotive buck behind a **low-voltage disconnect** (relay module, off < 8.5 V / on > 9.5 V — adopted 2026-12-04 after the slow-ramp test hung the Pi; manual 3.2); modem fed from the rail directly, 470 µF + 100 nF at its own input |
| Server | A team Windows PC, Docker Desktop, on the team tailnet |

## Design rules — load-bearing, do not quietly change

1. **CAN is listen-only.** The module can never disturb a bus the drivetrain depends on.
2. **Local disk is the source of truth; the network is best-effort.** A dropped link never loses
   data — the agent spools and backfills at original timestamps. This rule is what makes a
   part-time server acceptable.
3. **Everything is outbound-initiated.** Carrier CGNAT means nothing can connect *to* the car.
   Tailscale is how both ends dial out and still find each other.
4. **Telemetry outranks video.** If the link degrades, the picture starves, not the data.
5. **Record video as `.ts`, never `.mp4`.** TS segments survive an abrupt power cut.
6. **Read-only root.** SD corruption on power loss is the #1 field failure.
7. **Prove each stage before adding the next.** The gates in the manual are a sequence, not a
   suggestion.

If a change violates one of these, say so explicitly rather than working around it.

## Layout

```
docs/MANUAL.md   the ONLY instruction document
docs/INIT.md     first-time setup checklist, both ends — pointers into the manual, no new content
car/             runs in the vehicle — agent, DBC, systemd units, install.sh, forging tools
car/firmware/    STM32 bench CAN nodes: CubeIDE sources + host/frames_selfcheck.py — Part 12.6
server/pc/       >>> THE SERVER IN USE <<< compose, mosquitto conf, telegraf conf, setup.sh
server/dev/      bench stacks: broker-only (mqtt), and the four-container rehearsal (dev)
server/grafana/  THE dashboard definition — shared by pc/ and dev/, do not fork it again
server/influx/   provision.sh (--pc is the DEFAULT, --dev for the bench), backfill.sh, the task
server/mosquitto/acl   per-car write scope, read-only `pit` — shared
dashboard/       Streamlit app that reads MQTT directly — bench dashboard and pit tool
_old/            REFERENCE ONLY. Superseded guides, the Oracle stack, the original video design. See _old/README.md.
```

The repo was reorganised on 2026-08-31 so that everything outside `_old/` is live. **Do not treat
anything in `_old/` as instructions, and do not update it to match the manual** — it is a record of
what was decided and why. **This public copy does not include `_old/`; it stays in the team's private repository.** If you find yourself wanting to run something in there, read Appendix B
of the manual first.

**Video (Part 14, built 2026-09-25; run end to end on the Zero 2 W over 4G on 2026-10-11):** camera on the same Pi → `rpicam-vid` → SRT over the tailnet →
`mediamtx` on the PC → WebRTC into the Grafana **Camera** panel. Four decisions that look like
they could be simplified and cannot: (1) recorder and uplink are **two units**
(`baja-video`, `baja-video-uplink`) joined by a loopback UDP feed — one ffmpeg with both outputs
records nothing when the link is down; (2) `rpicam-vid --inline`, or a restarted uplink never gets a
picture; (3) `baja-tc.sh` shapes **`tailscale0`**, not `wwan0` — past Tailscale, MQTT and SRT are one
WireGuard flow; (4) the Grafana panel is a text panel whose **script** owns one iframe on
`document.body` — a plain iframe dies on every 1 s refresh (needs
`GF_PANELS_DISABLE_SANITIZE_HTML=true`). Video is kept out of `autostart.sh` on purpose (data
plan); its switch is `/opt/baja/video.sh`, and it never FAILs `boot_check.sh` (rule 4).

**The Zero 2 W (Part 20) — what a new session should know before touching it.** The software ran
on it unmodified; the work was measuring and fixing Trixie. The RAM budget is the design: ~155–165 MB
available with agent, camera, recorder, uplink, Tailscale and ModemManager all running, out of 415 MB
— **Lite only**, and repeat the measurement (Part 20.3) before adding anything resident. Things that
look like bugs and are not: `zramswap.service` shows `failed` (Trixie's `rpi-swap` already owns zram,
harmless); `boot_check.sh` warns that `baja-server` does not resolve when the server PC has another
name; `RX dropped` on `can0` reads ~10 000 after each boot and stops moving once the agent is up.
Things that look fine and are not: `rfkill` does **not** give a Wi-Fi-less boot (NetworkManager
undoes it — `nmcli radio wifi off`); `/etc/hosts` is rewritten by cloud-init; two copies of
`server/pc` on one PC share a compose project name and replace each other's containers; a copied
`.env` carries the other PC's `TAILSCALE_IP`; `pip install cantools` dies on Trixie unless
`python-can` is pre-installed (`install.sh` does it). **The bench Zero 2 W has a DS3231 RTC since 2026-12-02** — on a
*software* I²C bus (`dtoverlay=i2c-rtc-gpio,ds3231,i2c_gpio_sda=23,i2c_gpio_scl=24`, shows up as
`rtc-ds1307 11-0068`), because the CAN HAT sits over the hardware I²C pins 3/5. The kernel only copies
whole seconds, so `/usr/local/sbin/rtc-hctosys` (a udev rule on `/dev/rtc0`) waits for the RTC's second
to turn over and sets the clock; chrony's `rtcsync` writes it back. Measured boot error with no network:
+0.24 s (2.5 min off), +0.05 s (30 min), −0.47 s (3 h 18 min with the power cut, RTC on the coin cell)
— dominated by the phase of chrony's last write, not drift. `clock-save` stays as the fallback for a
board without the module. Do not "fix" the stale first minute by making the agent wait for `chrony`,
which was weighed and rejected (7.7.4).

**The session archive (Part 11.7).** The agent keeps a copy of **everything it publishes** on the SD
card — `/data/sessions/<session>/`, line protocol exactly as sent, telemetry and health interleaved,
gzipped segments plus a `manifest.json` that says `clean_shutdown: false` until an orderly stop. The
single tap is `Publisher.send` (so a spool replay is not archived twice). It is the **decimated**
stream: full-rate CAN is recorded nowhere, and the old manual text promising a full-rate log in
`/data/logs` was wrong — nothing ever wrote it. Two things a change must keep true: the archive runs
in its own thread behind a bounded queue and **can never block or stop the agent** (it drops and
counts; `health.archive_dropped` / `archive_errors` show it), and retention deletes the oldest
*other* sessions, never the live one. `tools/session_export.py` lists, verifies and exports a session
to one file `influx write` loads; `tools/archive_selfcheck.py` is its test (also runs on the PC).

**Laps (Part 7.8, 9.7).** `LapTimer` in the agent turns the GPS track into `LAP` points, with **no track
defined in advance**: the start/finish line is the first place the car comes back to *heading the same way*
(so a figure-eight or an out-and-back is not a lap, and a distant paddock is fine). Lap 1 is the odd, slow
first circuit lap and the dashboard hides it by default (*Hide first N laps*). Accuracy is ±1–2 s because
GPS is 1 Hz and the sample time is the agent's read time, not the NMEA time — a stated requirement, not a
bug. It never raises (the GPS thread must not die from it); `tools/lap_selfcheck.py` is its test and runs on
the PC. Never proven on a real circuit. Do not make it depend on a configured track.

**Position:** from the modem's own GNSS via `mmcli --location-get`, **not** gpsd — ModemManager
already owns that port and a second claimant is the classic "GPS worked yesterday" bug. The GPS
thread feeds the SAME sample queue as CAN, so position inherits spooling, backfill and the tags for
free and the server needed no change to receive it. ~1 Hz is a ceiling on this route, not a
throttle. Part 7 has the whole story, including the two ways to prove the map indoors, where a
real module never gets a fix: `gps.source: fake` generates the lap inside the agent, and
`gps.source: udp` takes it from `tools/gps_forge.py` running beside `can_forge.py` (Part 7.3b).
**A car config must say `modemmanager`** — `boot_check.sh` fails on the other two, because a
synthetic track is the one fault that produces confident, plausible, invented data.

**Data model:** measurement = DBC message name; tags = `car` + `session` **and nothing else**;
fields = the signals plus a `seq` counter; nanosecond timestamps taken at capture on the Pi, which
is what lets spooled data backfill into the right place. Two buckets: `telemetry` raw for 30 days,
`telemetry_1s` (1 Hz mean/min/max) forever. **Never make a measured value a tag.**

**Topics:** `baja/<car>/telemetry` and `baja/<car>/status` carry line protocol;
`baja/<car>/lwt` carries the retained bare strings `online`/`offline`. They are separate because
Telegraf allows one parser per input — putting the LWT on `status` made every birth/death message a
`metric parse error` that replayed on every reconnect. Telegraf reads `lwt` as the `link`
measurement.

`car/config/agent.yaml` is production (tailnet host, `can0`, 1 GB spool);
`car/config/agent.local.yaml` is the bench config (`vcan0`, `/tmp` spool).

## Working conventions

- **Docs are the deliverable as much as the code.** Every design decision has a written rationale,
  and a change that isn't reflected in `MANUAL.md` is half-done.
- **Prose style in the docs:** direct, second person, reasoning stated rather than asserted, tables
  for trade-offs, an explicit gate at the end of each stage, and troubleshooting as symptom → first
  thing to check. Match it.
- **Numbers over adjectives.** Bandwidth, current draw and sample rates all have real figures; keep
  new claims quantified and sourced.
- **Run the installer as `sudo bash install.sh`** when the files came from Windows: a CR on the
  shebang makes `sudo ./install.sh` fail with "no such file or directory", and the script cannot strip
  it from its own first line.
- **Never `cmd | grep -q …` in a script with `pipefail`.** `grep -q` exits at the first match, `cmd` gets
  SIGPIPE, and the pipeline reports failure on a race: 4 % of runs gave a false FAIL on the Zero 2 W
  ("no camera detected", "UNSHAPED", "can0 is down"). Write `cmd | grep … >/dev/null`, which reads all its
  input. All 16 existing uses were converted.
- **Use Git Bash on Windows** for anything in this repo. Three separate failures came from `cmd`
  and PowerShell quoting: `cmd` ignores single quotes, PowerShell strips the *inner* double quotes
  from native-command arguments (`bucket:"telemetry"` → `undefined identifier telemetry`), and the
  shell scripts need bash anyway. When a check is hard to run correctly, move it into the script —
  that is why `provision.sh` runs its own verification instead of printing commands to re-type.
- **Never commit secrets.** `server/.env`, `server/pc/.env`, `server/pc/passwd` and the generated
  certs stay off the repo — see `.gitignore`.
- **The team must outlive its members.** Accounts, domains and credentials belong to the team, not
  to whoever set them up. The code is on GitHub under the `Poli-Baja-org` org for this reason; the
  server PC and the Tailscale account need the same treatment.

## Known blockers

- `car/baja.dbc` is **v0.3** (2026-10-12): the car's rear module, five messages at IDs 0–4, `float32` in
  bytes 0–3 of DLC-8 frames (Part 10.7). `car/baja_bench.dbc` is the old v0.2 set (IDs 256–274) that the STM32
  bench nodes and `can_forge.py` still speak. IDs 258, 261 and 272 are retired and must not be reused. A
  frame shorter than the DBC's length used to kill the reader thread (cantools `DecodeError` is not a
  `ValueError`); it is now dropped with one warning per ID — keep it caught.
- The `rates:` table in `agent.yaml` is a starting point, not a measured decision. Every number
  there is a bandwidth decision to revisit with the dynamics subteam on a real track.
- APN and SIM plan type (M2M vs consumer), the PWRKEY pin on the HAT (B), and which PC is the
  long-term server — all open. Full list in Part 19 of the manual.
- **RTC: one step left for the car.** The DS3231 is in the manual (7.7.3), the snippet and
  `install.sh`; the cheap HW-084 module still has its coin-cell charging resistor, which must come off
  before it goes into the car (a CR2032 is not rechargeable).
- **The Tailscale account is a team member's personal one** on the Zero 2 W bench, with the team
  address to be invited (Part 8.2). The tailnet owner must become a team-owned login.
- **Root is still writable and `/data` is a plain directory** (Part 15.1): rule 6 is not yet true of the
  running system. Four power cuts left no filesystem error; the 20-cycle gate is not run.
- **`baja-live.json`'s map centre** is fixed on Poli-USP. Moving it to see a bench Pi is a local
  change — do not commit it (Part 19).

## This folder

Working copy is `C:\path\to\Telemetria`, pushed to
`github.com/Poli-Baja-org/Telemetria_Rasp`. **It should move out of OneDrive** — syncing a live
`.git` directory is a known corruption risk, and GitHub is the backup now.
