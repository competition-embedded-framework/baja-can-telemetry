# Poli Baja — Telemetry Module Manual

**One document. Everything you need to build, run and debug the car's telemetry, from an
unopened Raspberry Pi to live data on a screen.**

This supersedes `implementation-guide.md`, `pi3b-sim7600-bringup.md`, `local-forging-guide.md`,
`database-guide.md`, `telemetria-roadmap.md` and `hardware-stack-design.md` as *instructions*.
They now live in **`_old/docs/`** — kept because they carry reasoning, sources and BOM detail worth
having, but where any of them disagrees with this manual, **this manual wins**. Everything under
`_old/` is reference, never instructions; `_old/README.md` says what each thing was. **This public copy does not include `_old/`; it stays in the team's private repository.**

| | |
|---|---|
| Last restructured | 2026-08-31 |
| Last updated | 2026-10-11 — Pi Zero 2 W brought up and gated on the bench (**Part 20**) |
| Car computer | **Raspberry Pi Zero 2 W (512 MB)** — proven on the bench, Part 20. The Pi 3B+ (1 GB) is the other supported board. |
| Server | **A team PC running Docker Desktop, reached over Tailscale** |
| Status | Bench proven end to end on the Zero 2 W with the real CAN HAT, camera and 4G modem, including four unattended power-cycle boots (one of them 4G-only). **Nothing validated on the real car.** |

---

## Part 0 — How to read this

The document is in bring-up order. **Each part ends with a gate — a specific thing that must be
true before you go on.** That structure is not decoration. Almost every hard day on a project like
this comes from carrying an unproven stage forward and then debugging two unknowns at once.

If you are new to the project, read Part 1, then skip to Part 12 and get the bench running. You can
prove the entire software chain with no car, no CAN hardware and no modem, and it takes an evening.

If you are here to fix something at a track, go straight to Part 18.

If the car computer is a **Pi Zero 2 W**, read **Part 20** alongside the part you are on: it is the
list of what is different on 512 MB (the RAM budget, the cables, the Trixie traps), with the numbers
measured on the bench and the gates that were run.

If you are setting up a machine from nothing — a fresh PC or a fresh SD card — `docs/INIT.md` is
the checklist for that, in order, for both ends. It is a **companion, not a rival**: every step in
it names the Part here that owns the step, and where the two disagree this document wins. It is the
one other file in `docs/` that is not superseded.

Three shorthand conventions:

- **PC** means the team's Windows machine running the server stack.
- **Pi** means the Raspberry Pi in the car — a Zero 2 W or a 3B+. Where they differ, the text
  says so; Part 20 collects the differences.
- Commands marked `# on the Pi` run over SSH; everything else runs on the PC, in **Git Bash**.
  Use Git Bash rather than `cmd` or PowerShell for anything in this document — the shell scripts
  need it, and Flux queries do not survive Windows quoting rules.

---

## Part 1 — What this is, and the rules it is built on

### 1.1 The shape of the system

```
car ECUs → CAN bus → MCP2515 (SPI, listen-only) → baja_agent.py
              ↓ decode with baja.dbc, decimate, batch, spool to disk
              ↓
         4G modem ──► Tailscale (WireGuard) ──► the team PC
                                                    │
                                          Mosquitto :1883
                                              ├──► Telegraf ──► InfluxDB ──► Grafana
                                              └──► dashboard/app.py (Streamlit)
```

**The MQTT payload is InfluxDB line protocol.** That single decision is why Telegraf needs no glue
code, why the bench and the server behave identically, and why the Streamlit dashboard can parse
the same bytes with 120 lines and no database at all. Everything else in this design leans on it.

### 1.2 The design rules

These are load-bearing. If a change violates one, say so out loud rather than working around it.

| # | Rule | Why |
|---|---|---|
| 1 | **CAN is listen-only** | The module can never disturb a bus the drivetrain depends on. The controller does not even generate ACK bits. |
| 2 | **Local disk is the source of truth; the network is best-effort** | A dropped link never loses data. The agent spools to disk and backfills at the original timestamps. |
| 3 | **Everything is outbound-initiated** | Carrier CGNAT means nothing can connect *to* the car. Tailscale is how both ends dial out and still find each other. |
| 4 | **Telemetry outranks video** | If the link degrades, the picture starves, not the data. |
| 5 | **Record video as `.ts`, never `.mp4`** | TS segments survive an abrupt power cut. An MP4 without its `moov` atom is unplayable. |
| 6 | **Read-only root** | SD corruption on power loss is the #1 field failure. |
| 7 | **Prove each stage before adding the next** | The gates in this document are a sequence, not a suggestion. |

### 1.3 The one thing that changed, and what it costs

The server was going to be a free Oracle Cloud instance. It is now **a PC that is not always on**,
reached over Tailscale. Appendix B has the full story; the short version is that Oracle's free ARM
capacity in São Paulo was exhausted and stayed exhausted.

What that costs you, honestly:

| | Cloud instance | PC on a tailnet |
|---|---|---|
| Available when the car is running | Always | **Only if someone turned it on** |
| Reachable by sponsors / a professor | Public URL | Tailnet members only, or an exported file |
| Certificates, domain, two firewalls | All required | **None of it** |
| Cost | R$0 until capacity says otherwise | R$0, and nobody can reclaim it |
| Data lives | Someone else's disk | **A disk you can hold**, which needs backups |

The first row is the real trade, and design rule 2 is what absorbs it. The agent records to the SD
card whether or not anything is listening, and replays at the original timestamps when the server
appears. **A test day with the PC switched off is captured in full and lands on the graph, in the
right places, when you get home.** That is not a workaround bolted on afterwards; it is the same
store-and-forward that exists because a rural track has no signal.

**Gate ✅** — you can state, without looking, why the payload is line protocol and what happens to
data recorded while the server is off.

---

## Part 2 — Bill of materials

### 2.1 Car module

| Item | Spec / notes |
|---|---|
| Raspberry Pi Zero 2 W **or** 3B+ | Zero 2 W: 512 MB, 4 × A53 @ 1 GHz, one micro-USB data port (OTG), 22-pin mini-CSI, no Ethernet. 3B+: 1 GB, four USB-A ports, 15-pin CSI. Header already soldered on both. The Zero 2 W is the one gated on the bench (Part 20); it fits with about 160 MB to spare when everything runs, including video. |
| microSD, A2, 32 GB, endurance-rated | SanDisk High Endurance or Samsung PRO Endurance. A cheap card dies from write cycles. |
| CAN board | **In use:** Waveshare **RS485 CAN HAT** — MCP2515 + SIT65HVD230, 3.3 V throughout, 12 MHz crystal, 120 Ω CAN termination on a DIP switch. Sits directly on the header, no modification. Its RS485 half is unused. **Also fine:** any MCP2515 + **SN65HVD230** (3.3 V) board. **Acceptable:** the classic MCP2515 + TJA1050 (5 V) board, *after* the fix in §3.4. **Best long-term:** MCP2518FD (`mcp251xfd` driver) — deeper FIFOs, CAN FD ready. |
| Waveshare SIM7600G-H 4G HAT (B) | Micro-USB for data. **Not** stacked on the header in the car. On a Zero 2 W it needs a **micro-USB OTG adapter** (micro-USB male → USB-A female, a *data* one, not charge-only) into the Zero's middle port, labelled `USB` — not `PWR IN`. |
| Nano SIM, data plan | 5 GB/month minimum telemetry-only; 10–20 GB if video is ever on. M2M/IoT plan preferred — cheaper per MB and not throttled. |
| LTE main + diversity antennas, GNSS antenna | u.FL/IPEX pigtails to SMA bulkhead, mounted on the roll cage. |
| Automotive DC-DC buck | **5 V @ 4 A minimum**, wide input 6–36 V. Pololu D24V50F5 / TPS54560 class. **Not** an LM2596 breakout — no transient protection, browns out on crank. |
| Inline fuse | 3 A blade, as close to the battery as possible. |
| Low-voltage disconnect (LVD) | **Fit it.** A 12 V relay module with two trimpots — the one tested is the **YX-X801** battery under-voltage protector (SRD-12VDC-SL-C relay, 10 A contacts; VR1 sets the cut-off, VR2 the reconnect; ~R$ 30) — set to **cut below 8.5 V and reconnect above 9.5 V**, between the fuse and the buck. Without it the bench module ran down to 2.2 V, drew a 0.8 A peak at 3.9 V, and on the slow climb back the Pi powered up at 2.9 V and **hung** until a manual power cycle. With it (bench, 2026-12-04, logged at 1 sample/s): cut at 8.70–8.84 V under load, the module draws nothing below, no reconnect at 9.0 V, automatic clean reboot at 9.20–9.48 V. Under load both points sit ~0.2–0.3 V above the no-load setting (lead and meter drop). The disconnect itself draws ~36 mA with the relay closed and ≤ 4.5 mA with it open. Its open relay also blocked **−14 V for 60 s** (3 µA). Section 3.2. |
| TVS diode | SMBJ26A or similar across the 12 V input. |
| Reverse-polarity protection | P-channel MOSFET (e.g. IRF4905) in the high side. |
| Bulk capacitance | 1000 µF on the 5 V rail, **plus 470 µF + 100 nF at the modem's own 5 V input**. |
| Camera Module 3 or v2 | Optional — video is deferred, see Part 14. The 3B+ takes the **standard** 15-pin ribbon; the Zero 2 W needs the **22-pin Zero camera cable** (a v2 / imx219 was proven on the Zero). |
| DS3231 RTC module + CR2032 | **Fit it** (about R$ 20): the Pi has no clock of its own, and without one the first ~60 s of every boot are stamped with the wrong time. Fitted on the Zero 2 W bench on software I²C, GPIO 23/24 (the CAN HAT covers pins 3/5). Part 7.7.3. |
| Enclosure | IP54+, vented, on vibration isolators. Locking connectors (JST-GH, or Deutsch DTM to do it properly) for everything leaving the box. |
| CAN tap cable | Shielded twisted pair. |

### 2.2 Server

| Item | Notes |
|---|---|
| A Windows PC | Docker Desktop and Git Bash. The one currently used is at `192.168.0.215` on the LAN. |
| Tailscale account | Free tier covers 100 devices and 3 users. Use a **team-owned** login, not a personal one. (The Zero 2 W bench was run on one person's account to move fast, with the team address to be invited afterwards — fine for a bench, not for the car: Part 8.2.) |
| Disk | The stack stores ~7 MB per hour of running in InfluxDB. A season fits in a few GB. |

### 2.3 What you do not need any more

No domain name, no DuckDNS, no Let's Encrypt certificate, no private MQTT CA, no port forwarding,
no router admin access, no cloud account. Tailscale removes all of it. If someone hands you an
older guide that talks about `DOMAIN=` and `ca.crt`, they are reading Appendix B's path.

**Gate ✅** — parts on the bench, and a Tailscale account someone other than you can also log into.

---

## Part 3 — Wiring the car module

### 3.1 Do not stack the modem

Both boards are called HATs. Mount the 4G board **separately** and connect it with a Micro-USB
cable plus its own power leads from the 5 V rail. Three reasons, in order of how much pain they
cause:

1. The modem draws **~2 A peaks** during LTE transmit against a ~150 mA average. Feeding that
   through the Pi's header causes brownout resets — the single most common failure in this build,
   and it looks exactly like a bad SIM.
2. It frees the entire 40-pin header for the CAN board.
3. Antennas want to be on the roll cage; the Pi wants to be in a sealed box.

### 3.2 Power topology

```
                    12 V from car battery
                            │
                     [3 A fuse]  ── as close to the battery as possible
                            │
             [low-voltage disconnect]  ── relay: off < 8.5 V, on > 9.5 V
                            │
                   [reverse-polarity FET]
                            │
                    [TVS + common-mode choke]
                            │
                 ┌──────────┴──────────┐
                 │  DC-DC buck 5 V/4 A │
                 └──────────┬──────────┘
                            │ 5 V rail  (+1000 µF bulk)
              ┌─────────────┴───────────────┐
              │                             │
     ┌────────┴────────┐        ┌───────────┴──────────────┐
     │  Pi 3B+         │        │ SIM7600G-H 4G HAT (B)    │
     │  µUSB PWR       │        │  5 V in (+470 µF, 100 nF │
     │                 │        │          AT the board)   │
     │  USB-A ─────────┼────────┼─► Micro-USB (data)       │
     │                 │        │  [SIM]  [u.FL antennas]  │
     │  40-pin header  │        └──────────────────────────┘
     └────────┬────────┘
              │ SPI0 + INT
     ┌────────┴─────────┐
     │ MCP2515 CAN board│──► CANH/CANL ──► car harness (shielded twisted pair)
     └──────────────────┘
```

**The low-voltage disconnect is there for slow ramps, not for cranking.** A weak battery that sags and recovers slowly used to bring the Pi up at a voltage too low to boot, where it hung with the green LED on until someone cycled the power. The relay keeps the module off until the input is back above 9.5 V, so every start is a clean one; the 1 V gap stops it from chattering on the threshold. Set it on the bench supply before fitting: lower the voltage in 0.1 V steps until the output opens, raise it until it closes, adjust, repeat. On the YX-X801, **VR1** is the cut-off and **VR2** the reconnect; the load goes on the `OUT` terminals, and the board's optional `ON-SW` header and buzzer pads are left unused. It is sold for 10–15 V, but the bench module above was set and tested at 8.45 / 9.5 V with no problem — check yours on the supply before trusting the setting. When measuring the module's current, use the meter's **A** jack, never mA: the mA shunt drops enough voltage on the boot peak (~1.9 A) to trip the relay, and the module cycles on and off.

**The 470 µF + 100 nF pair goes at the modem's own 5 V input, not at the buck output.** That is
what absorbs the transmit bursts. Without it you get random modem resets.

**On a Pi Zero 2 W** the diagram changes in three places (Part 20.2): power goes into **`PWR IN`**
(the micro-USB at the board edge), the modem's data cable goes through a **micro-USB OTG adapter**
into the middle port labelled **`USB`**, and the camera uses the 22-pin Zero cable. Nothing about
the 40-pin header, the CAN HAT or the GPIO map below changes.

### 3.3 GPIO map

| Function | Signal | Physical pin | BCM |
|---|---|---|---|
| CAN board logic power | 3V3 | 1 | — |
| CAN transceiver power | 5V | 2 | — |
| Ground | GND | 6 | — |
| SPI0 MOSI | `SI` | 19 | GPIO10 |
| SPI0 MISO | `SO` | 21 | GPIO9 |
| SPI0 SCLK | `SCK` | 23 | GPIO11 |
| SPI0 CE0 | `CS` | 24 | GPIO8 |
| CAN interrupt | `INT` | 22 | GPIO25 |
| Modem PWRKEY (flying lead, optional) | HAT `PWR` pad | 31 | GPIO6 |

The Waveshare RS485 CAN HAT takes every CAN row above through the header; the table matters when
you wire a flying-lead module. The HAT's **unused RS485 half is on the header too**: GPIO14/15
(the UART, physical 8/10) and GPIO4 (RS485 direction, physical 7). Nothing in this project uses the
GPIO UART — the modem is reached over USB only (`wwan0` for data, `/dev/ttyUSB2` for AT, `mmcli`
for GNSS) — so if the modem HAT ever shares this header, **take its UART jumpers off** (park each
cap on a single pin so it is not lost; do not bridge two pins on one side) and make sure none of
its jumpers sits on D4. Otherwise the modem's TX fights the RS485 receiver's output on GPIO15. Keep
the `PWR` jumper on D6.

> ⚠️ **Verify PWRKEY with a multimeter before wiring it.** Waveshare does not publish a clean GPIO
> table for the HAT (B), and the pad the `PWR` jumper selects differs between board revisions. It
> must not land on **BCM 25** — that is the CAN interrupt. If you cannot resolve it, leave the
> jumper in auto-power-on and skip GPIO control: you lose the modem power-cycle rung of the link
> watchdog and keep the other two. Note that in `/etc/baja-agent.yaml`.

### 3.4 The MCP2515 5 V problem

> **Does not apply to the Waveshare RS485 CAN HAT**, whose MCP2515 and transceiver both run on
> 3.3 V. This section is for the blue 5 V module only.

The classic blue "MCP2515 + TJA1050" board powers **both** chips from 5 V, so the MCP2515's `SO`
(MISO) output swings to 5 V straight into GPIO 9, a 3.3 V input. Out of spec, and it can damage the
SoC.

Fix, before first power-on:

1. Find the MCP2515 (U1). **Pin 18 is VDD.**
2. Cut the PCB trace between U1 pin 18 and the common VCC rail — the trace, not the pin. Scalpel,
   then verify with a multimeter in continuity mode.
3. Wire U1 pin 18 to 3.3 V (Pi physical pin 1).
4. Leave the TJA1050 on 5 V from physical pin 2. Its V_IH is ~2.0 V, so a 3.3 V logic high drives
   it correctly.
5. Verify: U1 pin 18 = 3.3 V, TJA1050 VCC = 5 V.

**Or buy an SN65HVD230 board for ~R$25 and skip all of it.** That is the recommendation.

A bench-only shortcut, never for the car: a 1 kΩ + 2 kΩ divider on `SO` alone, SPI capped at 4 MHz.
The RC with cable capacitance bites at speed and over temperature.

### 3.5 Two more CAN board checks

- **Crystal.** Read the marking on the can next to the MCP2515: `12.000` on the Waveshare HAT
  (`8.000` on HATs made before August 2019), `16.000` or `8.000` on the blue module. This value
  goes into `oscillator=` in `config.txt`. A mismatch means silently wrong bit timing, **with no
  error message**. The one check that catches it is `clock` in `ip -det link show can0`, which must
  read half the crystal (Part 5.2).
- **Termination.** A CAN bus needs exactly two 120 Ω resistors, one at each **physical end of the
  cable** — not one per node. They terminate a ~120 Ω transmission line, so bit edges are absorbed
  instead of reflected, and in parallel they make the 60 Ω load every transceiver is specified
  into. A third one gives 40 Ω: less differential margin, hotter drivers, and errors that only
  show up with the engine running. The Waveshare HAT's resistor is on a **DIP switch** (one
  position for CAN, one for RS485): **ON** if the telemetry node sits at an end of the harness,
  **OFF** if it taps the middle. Most other boards have one soldered permanently — remove it for a
  middle tap. **Verify with everything powered off: CANH–CANL across the whole harness reads 60 Ω.**
- **The right terminals.** The HAT has two buses on its screw terminals: CAN (**H / L**) and RS485
  (**A / B**). The car's CAN goes on H/L — on A/B everything looks connected and `candump` stays
  silent. Take the node's reference ground from the `GND` pin of the HAT's small reserved control
  header (`3V3 GND SCK MOSI MISO CS INT`).

### 3.6 Tapping the car's bus

- Shielded twisted pair. CANH and CANL are the twisted pair; the shield goes to chassis ground **at
  one end only**, the telemetry box end.
- CAN board GND to the car's CAN reference ground at a **single point**. Multiple grounds make a
  loop that injects ignition noise.
- Stub from the main bus to the node **under 30 cm**.
- Route away from the ignition coil and HT lead. If you must cross, cross at 90°.

**Gate ✅** — with the board powered and the Pi off, U1 pin 18 measures 3.3 V (or the board is
3.3 V throughout, like the Waveshare HAT), the `oscillator=` value you are about to write matches
the crystal you can read, and CANH–CANL reads 60 Ω across the harness.

---

## Part 4 — The Pi: OS, packages, config

### 4.1 Image

**Raspberry Pi OS Lite (64-bit), Trixie.** Lite because there is no reason to spend RAM on a
desktop you will never see.

In Raspberry Pi Imager, open the gear/settings **before writing** and set hostname, user, SSH key
and Wi-Fi. Then boot and `ssh <user>@<host>.local`.

The first bench Pi is `baja-pi3`, user `pi`, repo at `~/Telemetria/`. The Zero 2 W
bench Pi is `baja-zero`, user `pi`, repo at `~/Telemetria/` (Part 20).

**Lite, 64-bit — and not "keep the Desktop image".** On a 512 MB Zero 2 W the stock Desktop image
was already down to ~124 MB available at idle, of 415 MB the kernel leaves you. Lite idles at about
270 MB available. That difference is the whole video budget.

**Trixie Lite configures itself through netplan and cloud-init**, which matters in two places later:
`/etc/hosts` is rewritten on every boot (a hand-added name does not survive — put the server in
`/etc/baja-agent.yaml` instead, Part 11.4), and the Wi-Fi profile you typed into Imager is a netplan
NetworkManager profile named `netplan-wlan0-<ssid>`.

### 4.2 `/boot/firmware/config.txt`

Append the contents of `car/config/config.txt.snippet`:

```ini
# ---- Baja telemetry module ----
dtparam=spi=on
dtoverlay=mcp2515-can0,oscillator=12000000,interrupt=25,spimaxfrequency=2000000
# ^^ Waveshare RS485 CAN HAT, 12.000 crystal. CHECK YOURS:
#    8.000 HAT          -> oscillator=8000000,spimaxfrequency=1000000
#    16.000 blue module -> oscillator=16000000,spimaxfrequency=10000000

camera_auto_detect=1
dtparam=audio=off
disable_splash=1

# Bluetooth owns the PL011 UART on a 3B+. Only needed if you ever fall back to
# UART control of the modem.
# dtoverlay=disable-bt

# DS3231 RTC on software I2C, GPIO23/24 (the HAT covers pins 3/5) -- Part 7.7.3
dtoverlay=i2c-rtc-gpio,ds3231,i2c_gpio_sda=23,i2c_gpio_scl=24
```

`oscillator=` is the one value you must check, and getting it wrong produces no error — just a bus
that never sees a frame.

Appending the snippet **before the CAN HAT is fitted** is fine, and is the order the Zero was
brought up in (Part 20.1): `dmesg` then shows `mcp251x spi0.0: MCP251x didn't enter in conf mode
after reset` / `Probe failed, err=110`. That is the driver correctly finding nothing on the bus,
not a fault. The same overlay, with the HAT fitted, prints `MCP2515 successfully initialized`.

**Where** the lines go matters as much. Append them at the **end** of the file. The stock
`config.txt` ends with filtered sections — `[cm4]`, `[cm5]`, `[pi5]` — followed by a final `[all]`;
anything that lands under `[pi5]` is silently ignored on a 3B+. The stock file also carries a
*commented* `#dtparam=spi=on` near the top, which does nothing. Both traps look identical from the
outside: `dmesg` says nothing at all about `mcp251x` (Part 5.2).

### 4.3 Packages

```bash
# on the Pi
sudo apt update && sudo apt full-upgrade -y
sudo apt install -y \
  can-utils python3-can python3-pip python3-paho-mqtt python3-yaml \
  mosquitto-clients modemmanager network-manager minicom \
  chrony zram-tools git jq

sudo pip3 install --break-system-packages cantools

python3 -c "import can, cantools, paho.mqtt.client, yaml; print('py deps ok')"
```

> **Two things that have already cost this project time.**
>
> **`python3-cantools` does not exist as a Debian package.** It is PyPI-only, so
> `apt install python3-cantools` fails with *Unable to locate package* — and under
> `set -euo pipefail` that aborted `car/install.sh` outright. Use pip.
>
> **`--break-system-packages` is required and correct here.** From Bookworm on, Debian marks the
> system interpreter externally managed (PEP 668). It has to go into the *system* interpreter
> because `baja-agent.service` runs `/usr/bin/python3`, not a venv it never activates. Raspberry Pi
> OS points pip at piwheels, so `bitstruct`'s C extension arrives as a prebuilt ARM wheel; if it
> starts compiling anyway, `sudo apt install -y python3-dev build-essential` first.
>
> **On Trixie, `pip install cantools` fails on a fresh card** with `error: uninstall-no-record-file
> / Cannot uninstall python-can 0.0.0`. Debian's `python3-can` reports itself as version `0.0.0`
> with no RECORD file; `cantools` wants `python-can >= 4.6`, so pip tries to "upgrade" the apt copy
> and cannot remove it. Found on the Zero 2 W, 2026-10-11, and it killed `install.sh` at that line.
> The fix is to put a current `python-can` into `/usr/local` first, which shadows the apt copy
> without touching it — `car/install.sh` now does exactly that:
>
> ```bash
> sudo pip3 install --break-system-packages --ignore-installed --no-deps 'python-can>=4.6'
> sudo pip3 install --break-system-packages cantools
> ```

**zram.** Trixie already ships `rpi-swap`, which sets up a zram swap of about the size of RAM
(415 MB on the Zero) by itself. `install.sh` additionally installs `zram-tools` and writes `PERCENT=50`
— on the Zero that second zram unit fails to start (`zramswap.service ... failed`), because the
device already exists. **That is harmless**: the swap in use is `rpi-swap`'s, and the script says so
and carries on. It does leave one entry in `systemctl --failed`, which is why the `boot_check.sh`
runs in Part 20 show it. If you want a clean list, `sudo systemctl disable zramswap`.

Enable zram (optional on 1 GB, free insurance against a leak) and create the data directories:

```bash
echo -e "ALGO=zstd\nPERCENT=50" | sudo tee /etc/default/zramswap
sudo systemctl enable --now zramswap
sudo mkdir -p /data/{spool,rec,logs}
```

**Gate ✅** — `python3 -c "import can, cantools, paho.mqtt.client, yaml"` prints `py deps ok` over
SSH, and `uname -a` shows a 64-bit kernel.

---

## Part 5 — CAN bring-up

### 5.1 Virtual first

Do not debug hardware and software at the same time. `vcan0` behaves exactly like a real interface
to everything above it.

```bash
# on the Pi
sudo modprobe vcan
sudo ip link add dev vcan0 type vcan
sudo ip link set up vcan0
ip link show vcan0            # state UNKNOWN is normal for vcan
```

This resets on reboot, and rediscovering that costs you a puzzled minute every time —
`can_forge.py` fails with `[Errno 19] No such device`. Make it permanent instead:

```bash
sudo cp config/vcan0.service /etc/systemd/system/
sudo systemctl enable --now vcan0
```

Harmless to leave enabled on a car Pi: `vcan0` costs nothing and nothing publishes from it unless
the agent is pointed at it.

Prove it carries traffic:

```bash
candump -ta vcan0                                  # in one window
cangen vcan0 -g 10 -I 100 -L 8 -D i                # in another: 100 Hz, ID 0x100
```

### 5.2 The real interface

After a reboot with the overlay in place:

```bash
dmesg | grep -i mcp2515
# want: mcp251x spi0.0 can0: MCP2515 successfully initialized.
```

`Cannot initialize MCP2515. Wrong wiring?` means CS/MOSI/MISO/SCK or power. **No line at all**
means the driver never ran because the overlay was never applied — a commented `spi=on`, lines
above the final `[all]`, or no reboot since the edit (Part 4.2). This shows which:

```bash
grep -nE "spi|mcp2515|^\[" /boot/firmware/config.txt
cat /sys/bus/spi/devices/spi0.0/modalias      # want: spi:mcp2515
```

Bring it up **listen-only**:

```bash
sudo ip link set can0 up type can bitrate 500000 listen-only on restart-ms 100
sudo ip link set can0 txqueuelen 1000
candump -ta can0
```

`listen-only` means the controller does not generate ACK bits — the module is *physically* incapable
of disturbing the bus. That is design rule 1, and it stays this way in the car. Drop it only on the
bench when you need `cansend` for a test.

Then check the timing the driver actually computed:

```bash
ip -det link show can0
# want: <LISTEN-ONLY> ... bitrate 500000 ... clock 6000000
```

`clock` is the oscillator ÷ 2 — **6000000** for the 12 MHz HAT. `8000000` means the 16 MHz setting
is still in `config.txt`: the interface comes up, reports no error, and misses every frame.

Persist with `car/config/can0.service`, which binds to the interface device so it comes up correctly
at boot and after a hot replug.

**A self-test with no bus at all — loopback.** With the HAT fitted and *nothing* on CANH/CANL, the
controller can still be proven (SPI, the chip, the interrupt line) by letting it hear itself. This
sends nothing to any wire:

```bash
sudo ip link set can0 down
sudo ip link set can0 up type can bitrate 500000 loopback on listen-only off restart-ms 100
candump can0 &
cansend can0 123#DEADBEEF         # data is hex PAIRS: DEADBEEF yes, DEADBEEF1 is rejected
# want: each frame printed twice (the local echo and the receive); /proc/interrupts spi0.0 climbs
sudo ip link set can0 down
sudo ip link set can0 up type can bitrate 500000 loopback off listen-only on restart-ms 100
```

**Two traps in it, both hit on the Zero.** `listen-only` and `loopback` are separate flags and the
`ip` command *adds* to what is already set: `loopback on` on a listen-only interface gives
`<LOOPBACK,LISTEN-ONLY>`, a controller that cannot transmit, and the frames never come back. Say
`listen-only off` explicitly. And the **last two lines are not optional**: after the test, set
`loopback off listen-only on` — `ip` keeps the flags across `down`/`up`, so forgetting leaves the car
node in the wrong mode until the next reboot. Check with `ip -det link show can0`: it must read
`<LISTEN-ONLY>` and nothing else.

What this does **not** prove: the transceiver, the CANH/CANL wiring, the termination, or that the
bitrate matches the bus. That needs frames from another node — the two STM32 nodes of Part 12.6.

**`RX dropped` on `can0` after a boot is not a problem.** On the Zero, `ip -s link show can0` reads
about **10 000 `dropped`** after every boot with the bus running at ~400 frames/s, and the counter
then stays put (8 079 frames received in 20 s, `dropped` unchanged). They are the frames that arrive
between `can0` coming up and the agent opening its socket, in the first seconds of the boot. Judge
the counter by whether it *moves* after the agent is up, not by its absolute value.

### 5.3 Verify quality before trusting any of it

```bash
ip -details -statistics link show can0
```

After a **one-hour soak at realistic bus load**, RX `overrun` (and RX `errors`) must be **zero**.
Climbing `overrun` means the MCP2515's two RX buffers are being outrun: raise `spimaxfrequency`
within what the board supports, or move to an MCP2518FD.

**Read the other counters for what they are.** In listen-only mode the MCP2515 resets and
deactivates its own error counters (datasheet, *Listen-Only mode*), so on this node `bus-error`,
`error-warn` and `error-passive` read zero whatever the bus is doing. They are not evidence of a
clean bus. What the Pi *can* tell you is the **frame rate**, against what the DBC says the bus
carries:

```bash
timeout 10 candump can0 | wc -l
```

A count far above the expected one — hundreds of thousands of frames in a few minutes — means some
transmitter has **lost its last ACKer** and is retransmitting back to back. A listen-only node never
ACKs, so it sees every retry. Bus health proper is read on a node that transmits: an ECU's error
counters, or the STM32 bench nodes' `bn_tec` / `bn_rec` (Part 12.6).

**Gate ✅** — `candump can0` shows real frames at the rate the DBC predicts, a one-hour soak ends
with RX `overrun` at zero, and a transmitting node's error counters are at zero.

---

## Part 6 — The 4G modem

Target: `ping 1.1.1.1` over `wwan0` with Ethernet unplugged. Budget 30 minutes, most of it waiting
for the module to reboot.

### 6.1 Confirm it enumerates

```bash
lsusb                    # want: ID 1e0e:9001 Qualcomm / SimTech
ls /dev/ttyUSB*          # want: ttyUSB0..3
dmesg | grep -i -E 'option|qmi_wwan|cdc_'
```

Nothing at all, in order of likelihood: the HAT is not powered (it has its own power path — check
the PWR LED), the cable is charge-only, or the module never powered on.

### 6.2 Put it in the QMI composition

The HAT ships in whatever composition the last person left it in. RNDIS (`9011`) creates a `usb0`
with its own NAT, fights NetworkManager and holds `/dev/ttyUSB2` open. QMI (`9001`) is what
ModemManager wants.

```bash
sudo systemctl stop ModemManager
sudo minicom -D /dev/ttyUSB2 -b 115200
```

At the AT prompt (type blind; `ATE1` turns echo on):

```
AT                       → OK
AT+CPIN?                 → +CPIN: READY
AT+CUSBPIDSWITCH?
AT+CUSBPIDSWITCH=9001,1,1     # → QMI. Module reboots (~20 s).
AT+CGPSAUTO=1                 # GNSS starts itself at power-on
AT+CGDCONT=1,"IP","YOUR_APN"
```

`Ctrl-A` then `X` to exit. Then:

```bash
sudo systemctl start ModemManager
mmcli -L
mmcli -m 0
```

`mmcli -L` empty after a minute? Re-check `lsusb` — if the PID is still `9011` the switch did not
take, most likely because you were on the wrong `ttyUSB`. AT is normally `ttyUSB2` but can be
`ttyUSB1` or `ttyUSB3`; the right one answers `OK` to a bare `AT`.

### 6.3 APN

**Get the APN from the carrier, from the plan documentation.** Consumer and M2M SIMs on the same
network use different APNs, and an M2M plan with the consumer APN registers and then refuses to
pass traffic — which looks exactly like a broken modem.

For reference only, common Brazilian consumer APNs are `zap.vivo.com.br`, `claro.com.br` and
`timbrasil.br`. An M2M/IoT plan will have its own.

**Several of them also need a username and password on the APN**, which is easy to miss because
phones fill it in automatically. Vivo wants `vivo` / `vivo` with PAP or CHAP. Omitting them gives
you a modem that registers on the network and then passes no traffic — indistinguishable from a
wrong APN until you look. `tools/modem_setup.sh` takes `--apn-user` and `--apn-pass` for this.

```bash
sudo nmcli c add type gsm ifname '*' con-name 4g \
  apn "YOUR_APN" \
  connection.autoconnect yes \
  connection.autoconnect-retries 0 \
  ipv6.method disabled

sudo nmcli c up 4g
ping -I wwan0 -c 3 1.1.1.1
```

`connection.autoconnect-retries 0` means *retry forever*, which is what you want in a car driving
through dead zones.

### 6.4 Route metrics

NetworkManager defaults are Ethernet 100 → Wi-Fi 600 → WWAN 700, so **on the bench Wi-Fi already
wins and your SIM allowance is not being spent on `apt upgrade`.** That is the behaviour you want
during development.

The risk is at the track: flaky pit Wi-Fi in range means telemetry silently goes out over it.
Handle it explicitly rather than with metrics — before a run, `sudo nmcli c modify <wifi>
connection.autoconnect no`. To force a 4G-only bench test, `sudo nmcli d disconnect wlan0`.

**A 4G-only *boot* is a different test, and two obvious ways to do it do not work.**
`nmcli d disconnect wlan0` does not survive a reboot, and `rfkill block wifi` (or writing the
`rfkill` node in `/sys`) is **undone by NetworkManager** as it starts, which restores its own
"Wi-Fi enabled" state: the Pi comes up on Wi-Fi and the test silently proves nothing — the tell is
`wlan0` holding an address. What persists is turning the radio off *in NetworkManager*:

```bash
sudo nmcli radio wifi off        # stored by NetworkManager, survives power cuts
sudo nmcli radio wifi on         # back to normal afterwards -- do not forget
```

You lose the LAN with it, so reach the Pi over Tailscale (`ssh <user>@<tailscale-ip>`; Tailscale's
own SSH accepts the normal password from another tailnet machine). Arm a way back before you cut
the power: a transient timer such as `sudo systemd-run --on-active=15min nmcli radio wifi on`
brings Wi-Fi back if the 4G path turns out not to work. Part 20.6 has the checks that make it a
real test.

### 6.5 Gate

```bash
mmcli -m 0 | grep -E 'state|access tech|signal quality'   # registered, lte, >30%
ping -I wwan0 -c 20 1.1.1.1 | tail -3                     # 0% loss, <150 ms
curl --interface wwan0 -s https://ifconfig.me             # a public IP appears
```

**Gate ✅** — all three pass. That IP is a carrier-NAT address: nothing on the internet can connect
*to* the Pi, which is design rule 3 and the reason Part 8 exists.

*On the Zero 2 W bench:* the module arrived already in the QMI composition (`1e0e:9001`), so
`tools/modem_setup.sh` did the whole of 6.2–6.5 in one run (its defaults are the team's Vivo APN
`zap.vivo.com.br`, user `vivo`, password `vivo`). Result: `registered`, `lte`, operator VIVO, signal
84 %, RSRP −94 dBm, ping over `wwan0` 26.6 ms, a carrier-NAT address. The script also enables
ModemManager's GNSS location and a 1 s refresh. It creates the `4g` profile with autoconnect on and
metric 700, under Wi-Fi's 600 — so it consumes SIM data only when Wi-Fi is not there.

### 6.6 What happens at the next boot

Once this gate passes, the `4g` connection has `connection.autoconnect=yes` and redials itself —
**provided the module is powered on**, which with the PWR jumper on D6 it is not, after a cold boot.
`baja-modem.service` pulses PWRKEY for you. It is installed and enabled by `car/install.sh`; the
reasoning is in Part 11.6, and you do not need to run `modem_setup.sh` again by hand unless the SIM
changes.

---

## Part 7 — GNSS and time

### 7.0 Which machine runs what

Three machines are involved and it is not obvious which owns which command. On Windows, **all of
these go in Git Bash** — `cmd` drops single quotes and PowerShell mangles the inner ones, and these
commands contain both. PowerShell also rejects the `\` line continuation these examples use; its
continuation character is a backtick.

**On the PC the interpreter is `python`, on the Pi it is `python3`.** The Windows venv ships
`python.exe` and no `python3.exe`, so a copy-pasted `python3 ...` fails there with something
unhelpful about the Microsoft Store. Activate the venv first so `python` is the right one:

```bash
# Git Bash, repo root
source .venv/Scripts/activate
```

| Command | Where | Needs |
|---|---|---|
| `tools/fake_publisher.py` | **PC**, `car/tools/`, Git Bash | `paho-mqtt` — already in `.venv` |
| `tools/gps_selfcheck.py` | **anywhere** — PC or Pi | nothing. It stubs `can`/`cantools`/`paho` if they are absent |
| `tools/gps_check.py` | **Pi only**, with `sudo`, **outdoors** | the modem. There is nothing for it to talk to on the PC |
| `dashboard/gps_plot.py` | **PC** | `matplotlib` — **not** in `.venv` yet, see below |
| `streamlit run dashboard/app.py` | **PC** | `matplotlib` for the Track tab |
| Grafana at `localhost:3000` | **PC**, in a browser | the stack running |

The bench `.venv` predates this work and has no `matplotlib`, so install it once:

```bash
# PC, repo root, Git Bash
.venv/Scripts/python -m pip install -r dashboard/requirements.txt
```

`can` and `cantools` are deliberately **not** on that list. They are Pi-side packages for the CAN
reader, `install.sh` handles them there, and nothing in the GPS path needs them — which is why
`gps_selfcheck.py` stubs them rather than asking you to install them on a machine with no CAN bus.

**If you are running `fake_publisher.py` on the same PC that hosts the broker, use
`--host localhost`.** `baja-server` is the tailnet name and is correct from the Pi or another
machine, but pointing a machine at itself through Tailscale adds a moving part to a test whose
whole job is to remove them.

### 7.1 Where position comes from, and why not from `gpsd`

The SIM7600G-H has a GNSS receiver and its own antenna connector, so the car needs no second piece
of hardware for position. What it does need is a decision about **who owns `/dev/ttyUSB1`**, the
module's NMEA port, because only one process can hold it:

| Route | What it costs |
|---|---|
| **`mmcli --location-get`** ← chosen | Nothing. ModemManager already owns the modem for the 4G link, so there is no second claimant, no extra package, and the agent already shells out to `mmcli` for signal quality. Capped at ~1 Hz. |
| `gpsd` | A second daemon competing for the same port. Whichever starts first wins, and that changes between boots. This is the most common reason "GPS worked yesterday" stops being true. |
| Raw NMEA on `ttyUSB1` | Possible, and the only route to 5–10 Hz — but only after telling ModemManager to ignore the port, which then breaks `--location-get` *and* the signal-quality reporting in the agent's health record. See 7.5. |

So: ModemManager. `tools/modem_setup.sh` already enables it, in step 3:

```bash
mmcli -m 0 --location-enable-gps-nmea --location-enable-gps-raw
```

**This does not survive a reboot.** ModemManager forgets it, which is why `modem_setup.sh` sets it
every time rather than once.

#### What the agent does with it

The `gps` thread polls that command, parses the NMEA burst out of the reply, and puts the result
into **the same queue the CAN reader feeds**. That is the whole design, and it is why the server
needed no change at all to receive position:

```
mmcli --location-get ─► parse NMEA ─► the SAME sample queue as CAN
                                          ↓
                     batcher ─► line protocol ─► spool ─► MQTT ─► Telegraf ─► InfluxDB
```

Position therefore inherits store-and-forward, backfill at original timestamps, and the `car` and
`session` tags for free. A lap driven with the server switched off is still on the map afterwards.

Two details that are load-bearing and easy to undo by accident:

- **Fix validity comes from the GGA sentence, not from ModemManager.** ModemManager caches the last
  known position and keeps serving it after the fix is lost. Trusting its `latitude`/`longitude`
  without checking GGA's fix-quality field draws a car parked at the last place it had sky.
- **`(0, 0)` is rejected.** An uninitialised GNSS struct serialises to Null Island, in the Gulf of
  Guinea. One such point ruins the auto-zoom on every map panel for the whole session.

#### The `gps:` block

In `/etc/baja-agent.yaml` (from `car/config/agent.yaml`):

| Key | Default | What it does |
|---|---|---|
| `enabled` | `true` | Off means the agent never starts the thread. CAN is unaffected either way. |
| `source` | `modemmanager` | `modemmanager` in the car; `fake` or `udp` on the bench (7.3, 7.3b). |
| `modem` | `0` | ModemManager modem index, same as `mmcli -m 0` everywhere else. |
| `rate_hz` | `1` | See 7.5 before raising this — on this route it is a ceiling, not a throttle. |
| `measurement` | `GPS` | The InfluxDB measurement name. |
| `timeout_s` | `8` | How long to wait on one `mmcli` call. |
| `udp.host` | `127.0.0.1` | Only read when `source: udp`. Loopback only — the port has no authentication. |
| `udp.port` | `5005` | Must match `gps_forge.py --port`. |
| `udp.stale_s` | `5` | No point newer than this ⇒ report no fix, rather than freezing the car at its last position. |

**`boot_check.sh` FAILS if a car's config says `fake` or `udp`.** Both draw a convincing 150 m
figure-eight around Poli-USP whether or not the antenna is connected, and nothing downstream can
tell that from a real lap. It is the one telemetry fault that produces confident, plausible,
completely invented data — so it is worth one `grep` at every boot.

The GPS thread can never take the agent down. A missing `mmcli`, a modem that has not enumerated
yet, a bad `gps:` block and a Pi with no sky all mean the same thing: no position, keep recording
CAN. That matters on a cold boot, where `baja-modem.service` is allowed up to 300 s and nothing
waits for it (Part 11.6) — the GPS thread backs off quietly instead of filling the journal.

Fields published: `lat`, `lon`, `alt_m`, `speed_kmh`, `course_deg`, `sats`, `hdop`, `fix`.
`sats` and `fix` are integers and `lat`/`lon` are written at nine significant figures rather than
the usual six — six leaves four decimal places, and 0.0001° is 11 m, which would quantise a 150 m
track into a staircase.

### 7.2 Proving it on the Pi

```bash
sudo python3 tools/gps_check.py            # or /opt/baja/gps_check.py after install.sh
sudo python3 tools/gps_check.py --seconds 300 --raw
```

It checks ModemManager, checks the location sources are enabled (and enables them if not), then
waits for a fix and prints one, ending in a pass/fail gate. **Run it with `sudo`**: ModemManager's
location API is polkit-protected, and without root it fails with an authorisation error that reads
nothing like a permission problem.

**A cold start takes 30–90 s outdoors with clear sky. Indoors it will never fix.** If you are at a
desk, that is the expected result and not a fault. The GNSS and LTE antennas use the same IPEX plug
and swap silently — if `sats` stays at 0 outdoors, check you have them the right way round before
anything else.

Before going outside at all, there is a check that needs no sky:

```bash
cd car && python3 tools/gps_selfcheck.py
```

Two seconds, no modem and no fix. It runs canned SIM7600 output through the real parser and the
real reader thread, and asserts the things that fail silently: hemisphere conversion, talker-id
independence (`$GPGGA` becomes `$GNGGA` the moment GLONASS locks — which means the naive version
works at your desk and fails outdoors with a *better* sky view), the stale-cache guard, coordinate
precision on the wire, and the integer/float field types. Run it after touching anything in the
GNSS path.

**Gate ✅** — `gps_selfcheck.py` passes, `gps_check.py` prints GATE PASSED outdoors, and after
`sudo systemctl restart baja-agent`, `journalctl -u baja-agent -b | grep -i gnss` shows
`GNSS fix acquired`.

*Measured on the Zero 2 W bench, in a back yard, antenna on the module's GNSS connector:* the first
cold fix took **40 s** (3 satellites, HDOP 8.4 — the script's own warning: "poor"); a minute later
it had 9 satellites and HDOP 0.8. After each of six unattended boots the agent logged
`GNSS fix acquired` **12–36 s** after it started (12 s was a warm start minutes after `gps_check.py`),
with 3–6 satellites and HDOP between 1.4 and 8.0.
HDOP depends on the sky at that moment, not on the Pi: judge it over a stretch of driving, not one
fix. **`boot_check.sh` does not test any of this** — it greps `gps.source` in the YAML and FAILs if
it is `fake` or `udp`; it never looks at the antenna or at a fix. Only `gps_check.py` outdoors, and
`GNSS fix acquired` in the journal, prove the receiver.

### 7.3 Proving the map with no sky

There is no fix indoors, and that matters more than it sounds: **"no points on the map" looks
identical** whether the cause is a disconnected antenna, a ModemManager permission, a missing
Telegraf topic, a wrong Flux query, or a Grafana panel pointed at the wrong bucket. Six causes
across three machines, one symptom.

So the agent has a synthetic source. `car/config/agent.local.yaml` already uses it:

```yaml
gps:
  enabled: true
  source: fake
  fake: {lat: -23.5577, lon: -46.7312, size_m: 150, lap_s: 90}
```

It walks a figure-eight around Poli-USP at about 35 km/h. Nobody mistakes it for real data, and it
exercises both turn directions and a full 0–360° of course. **With `source: fake`, an empty map
means the fault is downstream of the agent.** Prove the map this way first; then go outside once,
to prove the antenna.

There is a second way to do this, one process further out — see 7.3b — and a third that skips the
Pi entirely: `tools/fake_publisher.py` publishes **the same track**, at 1 Hz, alongside its synthetic CAN data —
so the map can be proven from the PC alone, with no Pi, no modem and no agent at all. That is the
quickest route to a working map, and it is already step 2 of the bring-up order (§9.2b):

```bash
# PC, Git Bash, from car/tools/ with the venv activated
python fake_publisher.py --host localhost --port 1883 --no-tls \
  --user car1 --password "$(grep '^MQTT_CAR1_PASSWORD=' ../../server/pc/.env | cut -d= -f2-)"
```

Read the password out of the file like that rather than retyping it — this one has been pasted as
the literal placeholder text before now. From the **Pi** instead: `python3`, and
`--host baja-server`. `--no-gps` turns the track off if you only want CAN.

If you are already in PowerShell and do not want to switch, this is the same thing — one line, no
backslashes, and the password never appears on screen:

```powershell
$pw = (Get-Content ..\..\server\pc\.env | Where-Object { $_ -match '^MQTT_CAR1_PASSWORD=' } |
       Select-Object -First 1) -replace '^MQTT_CAR1_PASSWORD=', ''
python fake_publisher.py --host localhost --port 1883 --no-tls --user car1 --password $pw
```

That works because there are no quotes *inside* an argument here. Do not assume it generalises —
the Flux and `mosquitto_passwd` commands elsewhere in this manual do have inner quotes, and
PowerShell strips them (Part 0). Git Bash remains the default for this repo.

### 7.3b Forging the track from a process of its own — `gps_forge.py`

`source: fake` generates the lap *inside* the agent. `source: udp` takes it from *outside*, over
loopback, from `tools/gps_forge.py`. The reason for the second one is the shape of a bench test on
the Pi: position on this car does **not** ride on the CAN bus, so `can_forge.py` cannot supply it,
and the bus half and the position half have to come from somewhere. They now come from one tool
each, and neither has to restart when the other does:

```
tools/can_forge.py  ──►  vcan0           ──►  agent reader thread   ┐
                                                                    ├─►  ONE production path:
tools/gps_forge.py  ──►  127.0.0.1:5005  ──►  agent gps thread      ┘    queue → batch → spool
                                                                         → MQTT → Telegraf →
                                                                         Influx → the map
```

Three terminals on the Pi, in any order:

```bash
cd ~/Telemetria/car
python3 tools/can_forge.py --channel vcan0          # terminal 1 — the bus
python3 tools/gps_forge.py                          # terminal 2 — the position
python3 baja_agent.py config/agent.local.yaml       # terminal 3 — the real agent
```

`agent.local.yaml` already says `source: udp`. If terminal 2 is not running, the agent says so
after ten seconds — `gps udp: nothing received on 127.0.0.1:5005 after 10 s` — and the map stays
honestly empty rather than showing a car that is not moving.

The lap is `FakeGnss` **imported from `baja_agent.py`**, not written out a second time, so the
`fake` and `udp` tracks are the same figure-eight to the last decimal. Useful flags:
`--lat/--lon/--size-m/--lap-s` for a different track, `--rate-hz` to send faster than the module
really would, `--print` to watch the points, `--port` to match a non-default config.

**What this buys over `source: fake`:** the track comes from outside the agent, so you can stop it
mid-lap with Ctrl-C and watch the agent go to no-fix after `udp.stale_s` — the one path that is
otherwise impossible to exercise indoors — restart it without restarting the agent, point it
somewhere else, or drive two agents from one track.

**Staleness is judged from the sender's clock**, from a `t_unix` field in the payload, not from
when the datagram arrived. That is not a detail: the kernel buffers datagrams the agent has not
read yet, so a generator sending at 10 Hz into a reader polling at 1 Hz leaves a backlog. Judged by
arrival, that backlog reads as *fresh* for as long as it takes to drain, and a generator killed
with Ctrl-C keeps the map alive for seconds afterwards showing points that are already old. Both
processes are on one machine, so the sender's timestamp is exact. `gps_selfcheck.py` pins this
down.

The port takes position from anything that can reach it, with no authentication. It binds
`127.0.0.1` for that reason. **Do not move it to `0.0.0.0` to "test from the PC"** — on a tailnet
that is an open invitation to write to the car's map.

**Gate ✅** — with all three running, `python3 tools/gps_selfcheck.py` passes and the Grafana map
draws a figure-eight while the CAN panels move.

### 7.4 Looking at it

Three views, for three different places you will be standing:

| | Where | Needs |
|---|---|---|
| **Grafana geomap** — top-left panel of *Baja – Live* | the pit, on the tablet | The **viewing browser** to reach openstreetmap.org for tiles. With no internet the track still draws, on a blank background. |
| **`dashboard/gps_plot.py`** — session path, coloured by speed | afterwards, on a laptop | Nothing. Reads a CSV, writes a PNG. |
| **Streamlit *Track* tab** | the bench | Nothing (tiles are an opt-in checkbox). |

#### Getting the map on screen

The dashboard is **provisioned from a file**, and the provider re-reads
`server/grafana/dashboards/` every 10 s (`updateIntervalSeconds` in `provider.yml`), so a changed
`baja-live.json` appears on its own. **Do not restart Grafana for it, and do not import the JSON by
hand** — an imported copy is a second dashboard that then fights the file on every reload.

**The map view is FIXED, and it is tied to a venue.** It is centred on Poli-USP
(-23.5577, -46.7312) at zoom 16, which frames a 300 × 150 m track. *When you test anywhere else,
edit the panel → Map view → and set the new centre*, otherwise you will be looking at an empty
patch of São Paulo while your data sits somewhere else entirely.

That is not the obvious choice — "Fit data layers" ought to do this automatically — but fit
resolved to a world extent on Grafana 11.1.0 here, and because this dashboard refreshes every
second, the panel re-applied that world view once a second. The visible symptom is the map
**snapping back to the whole world about once a second and refusing to stay zoomed in**. A fixed
centre cannot do that. If fit works on your build, by all means switch back.

Also tried, 2026-10-11, same Grafana 11.1.0: fit restricted to the **last point** of the `Points`
layer (`allLayers: false`, `lastOnly: true`, max `zoom: 17`), meant to make the map follow the car
wherever it is. With the car stationary it still shows the whole world with one dot on it: a single
point has zero extent, and the zoom cap is not applied to it. A moving car has a non-zero extent, so
this may work on the track, but the bench and the pit are the stationary case. The fixed centre stays.

Related, and worth knowing regardless of the view mode: **with a 1 s dashboard refresh, zooming and
panning the map by hand does not stick** — the panel re-applies its configured view on every
refresh. To explore the map, set the refresh dropdown (top right) to **Off** first.

1. Start the stack, and publish something. 7.3 is the fastest source.
2. Open `http://localhost:3000` → dashboard **Baja – Live**. The map is the top-left panel, with
   the **GNSS** stat panel beside it.
3. Check the **Car** textbox at the top of the dashboard reads `car1`. Every panel filters on it,
   so a mismatch empties the whole dashboard, not just the map.
4. The default range is **now-2m** — right for live data, wrong for anything backfilled. Widen it
   to the session you want.

The panel draws **two layers over the same query**: `Points` (markers) and `Track` (route). That is
deliberate belt-and-braces. The route layer builds one LineString from the whole frame and is the
fussier of the two — when it cannot, it can render almost nothing, which looks exactly like *"only
one point ever arrived"* and sends you off to debug the data when the data was fine. Markers plot
each row independently and essentially cannot fail that way. So: dots always, joined by a line when
the route layer is happy. Delete the markers layer in the panel editor if you only want the line.

```bash
cd dashboard
python3 gps_plot.py logs/20260906-143000/GPS.csv
python3 gps_plot.py export.csv -o lap.png --title "Enduro run 3"
```

It reads the bench dashboard's session CSV or an InfluxDB CSV export, either one, and prints path
length, duration, sample interval and speed alongside the plot.

**Everything is drawn in metres, not in degrees.** A degree of longitude in São Paulo is 102 km
while a degree of latitude is 111 km, so plotting lat against lon squashes the track by about 8%
along one axis and every radius measured off it is wrong. The tools project about the mean latitude
of the data and then hold a 1:1 aspect, so the shape on screen is the shape on the ground.

### 7.5 If 1 Hz is not enough

At 60 km/h, 1 Hz is a point every 17 m. That is enough to draw the lap and to say **where** a data
spike happened. It is not enough to resolve a corner apex or to compare two lines through it.

Raising `rate_hz` alone will not help: one `mmcli` fork per sample is the ceiling, and the module
emits NMEA at 1 Hz by default anyway. A real upgrade is three steps, and it has a price:

1. Tell ModemManager to leave the NMEA port alone:

   ```bash
   sudo tee /etc/udev/rules.d/99-sim7600-nmea.rules >/dev/null <<'EOF'
   ACTION=="add", SUBSYSTEM=="tty", ATTRS{idVendor}=="1e0e", ATTRS{idProduct}=="9001", \
     ENV{ID_USB_INTERFACE_NUM}=="01", ENV{ID_MM_DEVICE_IGNORE}="1"
   EOF
   sudo udevadm control --reload
   ```

2. Raise the module's own output rate with `AT+CGPSNMEARATE=`.
3. Add a serial reader behind the same `GnssSource` interface in `baja_agent.py`.

**The price:** `mmcli --location-get` stops working, and so does anything else that asks
ModemManager for position. Nothing else in the chain changes — not the batcher, not Telegraf, not
Grafana, not `gps_plot.py` — because the samples land in the same queue either way. Do not do this
until the dynamics subteam has actually asked for it.

### 7.6 When there is no position — symptom → first thing to check

| Symptom | First thing to check |
|---|---|
| `gps_check.py`: `sats` stays 0 | Antenna. GNSS connector, not LTE — same plug. Then: are you outdoors? |
| `sats` is 3–5 but no fix | Wait longer. A cold almanac takes minutes. `--seconds 300`. |
| authorisation / not permitted | You are not root. `sudo`. |
| `couldn't find modem` | The module dropped off USB. `journalctl -t baja-modem -b`, then `lsusb \| grep 1e0e`. |
| Fix is good, map is empty | `source: fake` (7.3). If that map is empty too, the fault is Telegraf/Influx/Grafana, not the car. |
| Map empty, `fake` works, car does not | The agent has a fix but is not publishing: `journalctl -u baja-agent -b \| grep -i gnss`. |
| Track is a staircase, not a curve | You are plotting an old dataset from before the nine-significant-figure fix, or something downstream rounded the coordinates. |
| Car parked at one point, never moves | ModemManager is serving its cached last-known position and the agent is not filtering. Check `gps_fix` in the health record — 0 means searching. |
| Grafana map blank but the panel has data | Tiles. The viewing browser has no internet — the route is drawn, the background is not. Use `gps_plot.py`. |
| **Map shows the whole world, repeated** | **The panel has NO POINTS.** With zero features there is no extent to fit, so the view falls back to the whole world — and at that zoom OpenLayers tiles the basemap horizontally, which is the doubling you see. This is a data symptom, not a zoom symptom: go and find out why the query returns nothing (7.6b), do not touch the view settings. |
| Map zoomed out to a continent, but the track IS drawn on it | The geomap view. **Fit data layers with "all layers" on fits the BASEMAP too, and the basemap's extent is the planet.** Turn it off in the panel editor. Second cause: one implausible row — the fitted extent then spans from the track to wherever that row claims to be. The shipped query filters those out. |
| Grafana map centred in the Atlantic | The view's `lat`/`lon` were `(0, 0)` — Null Island, in the Gulf of Guinea. The view is now a fixed centre on Poli-USP. |
| **Map keeps snapping back to the whole world, cannot stay zoomed in** | The panel re-applies its configured view on every dashboard refresh, and this dashboard refreshes every second. If the configured view is wrong, it is re-imposed once a second and manual zoom never survives. Fix the **configured** view (Part 7.4) rather than zooming; to explore by hand, set refresh to **Off** first. |
| Track is drawn but is a tiny speck | The view is centred and zoomed for a different place, or `fit` is not resolving. The view is fixed at zoom 16 on Poli-USP — retarget it for your track. |

### 7.6b An empty map — narrowing it down in three checks

An empty geomap looks the same whatever emptied it. Do these in order; each one halves the problem.

**1. Are the OTHER panels drawing?** Look at Engine RPM and Wheel speeds on the same dashboard.

- **All blank too** → nothing is reaching InfluxDB at all, and the map is innocent. Is
  `fake_publisher.py` (or the agent) actually still running and printing? Is Telegraf up
  (`docker compose -f docker-compose.pc.yml ps`)? This is a Part 9 problem, not a Part 7 one.
- **They have data, the map does not** → GPS specifically. Continue.

**2. Is the `Car` textbox at the top of the dashboard exactly `car1`?** Every panel filters on it.
A mismatch empties the whole dashboard — which sends you looking at the map when the variable is
the fault.

**3. Ask InfluxDB directly, bypassing the panel and the variable.** Grafana → **Explore** →
InfluxDB datasource:

```flux
from(bucket: "telemetry")
  |> range(start: -1h)
  |> filter(fn: (r) => r._measurement == "GPS")
  |> limit(n: 10)
```

| Result | What it means |
|---|---|
| Many rows, but the map shows **one point** | The data is fine — this is the panel. Almost always the route layer failing to build its line. The `Points` markers layer exists precisely so this degrades to visible dots; if you see dots and no line, that is the route layer and the track is still readable. |
| Exactly one row | The publisher stopped after one sample, or you are looking at a wider time range than the run. Check it is still printing. |
| Nothing, but other measurements work | GPS is not being published. On the bench, is `--no-gps` set, or is the publisher an old copy from before GPS was added? On the car, `journalctl -u baja-agent -b \| grep -i gnss`. |
| Nothing at all, for any measurement | Telegraf or InfluxDB. Part 9.2. |

The point of this order is that the map is the **last** thing to suspect, not the first. It is the
newest panel, so it draws attention — but it is downstream of the publisher, the broker, Telegraf,
InfluxDB and a dashboard variable, and any one of those empties it.

### 7.7 Time — and why it matters more here than usual

Neither the 3B+ nor the Zero 2 W has an **RTC** of its own, so without the DS3231 of 7.7.3 the Pi
boots with a stale clock. With the link
up, plain NTP is enough to correct it a minute later (Trixie's stock `chrony.conf` already has a
pool, `makestep 1 3` and `rtcsync`; this is what it should look like):

```bash
sudo apt install -y chrony
# /etc/chrony/chrony.conf
pool pool.ntp.br iburst
makestep 1.0 3
```

Verify with `chronyc tracking`: `Leap status: Normal` and a small `System time` offset.

Two things protect the dataset from the clock:

1. **The agent carries a monotonic sample counter (`seq`) alongside the wall clock**, so a step
   mid-run cannot scramble ordering.
2. **The `session` tag gets a 4-character random suffix**, precisely because a Pi with no RTC can
   stamp a *colliding* wrong timestamp if it starts before chrony syncs.

GNSS is also a clock, and a far better one than NTP over 4G — but wiring it in means `gpsd` plus
chrony's SHM refclock, which is exactly the port fight 7.1 exists to avoid. Not worth it here: the
`seq` counter and the session suffix already cover what a wrong clock can damage.

#### 7.7.1 What the stale clock actually did — measured on the Zero 2 W

Before the fix below, every unattended boot on the bench logged `CAN bus open on can0` at **11:03**,
whatever the real time was, and `MQTT connected` an hour or two later in the same log. Three
power-cycle boots at 13:23, 13:26 and 13:30 all woke at 11:03: **2 h 20 min early, and growing**.

The cause is not chrony. At boot systemd sets the clock to the modification time of
`/var/lib/systemd/timesync/clock` if that is later than what the Pi woke up with. That file is
normally refreshed by `systemd-timesyncd` — which this project replaced with `chrony`, so **nothing
ever refreshed it**. It stayed at the minute of the *first boot of that SD card* (here, 11:02:25).
There was no `fake-hwclock` either, so no other mechanism rescued it.

What it damages: the samples captured between the boot and the moment `chrony` steps the clock
(**about 50–65 s**: the 4G link and Tailscale have to come up first) are stamped with the stale
time. Those points land in InfluxDB in the wrong place — 262 `ENGINE_STATUS` points were found
sitting an hour and a bit behind the run that produced them — and the `session` tag, which is built
from the clock at agent start, carries the same wrong date. Nothing else is affected: later samples
use the corrected clock, and the `seq` counter keeps ordering intact.

#### 7.7.2 The mitigation that ships: `clock-save`

`car/config/clock-save.sh` writes the current time into that file. `baja-clock-save.timer` runs it
**every minute**, and `baja-clock-save-shutdown.service` runs it once more at a clean shutdown.
`install.sh` installs and enables both. It never moves the file backwards, so a clock `chrony` has
not corrected yet cannot lower the floor. It costs one tiny metadata write a minute.

Measured: a power cut, the Pi back after about 2½ minutes. It woke at **13:54:03**; the real boot
time was **13:56:39**. The error was **2 min 36 s — the time it spent switched off**, not the time
since it was installed. `boot_check.sh` now has a *clock* stage that reports whether the clock is
synchronised and whether the timer is running.

**It is a mitigation, not a clock.** The error that remains is exactly the car's *off-time*: a car
that sits in a workshop for three days will wake three days behind, for the first minute. For a bench
that is minutes; for a car it is not nothing.

#### 7.7.3 The real fix: a DS3231 RTC

A DS3231 module (about R$ 20, with a CR2032) holds the time while the Pi is off, so the clock is right
from the first sample, with no network and no waiting. **Fitted and measured on the Zero 2 W bench
(2026-12-02 and 03).**

**Wiring: a software I²C bus, because the CAN HAT covers pins 1, 3 and 5.** The usual wiring (pins
3/5, the hardware I²C) is not reachable with the HAT fitted, so the module goes on two free GPIOs and
the kernel's `i2c-gpio` driver bit-bangs the bus. A clock read a few times per boot does not care
that the bus is slow.

| DS3231 (HW-084 module) | Pi header |
|---|---|
| `VCC` | pin 17 (3V3) |
| `GND` | pin 20 (GND) |
| `SDA` | pin 16 (GPIO23) |
| `SCL` | pin 18 (GPIO24) |

The line is in `config.txt.snippet`, active:

```
dtoverlay=i2c-rtc-gpio,ds3231,i2c_gpio_sda=23,i2c_gpio_scl=24
```

It appears as `rtc-ds1307 11-0068` (the ds1307 driver covers the DS3231; bus 11 is the software one)
and as `/dev/rtc0`. On a board with the module on pins 3/5 and no HAT, the two commented lines below
it in the snippet (`dtparam=i2c_arm=on`, `dtoverlay=i2c-rtc,ds3231`) are the equivalent.

**Write `config.txt`, then `sync`, then reboot with `sudo reboot`** — not by pulling the power. The
first attempt on the bench was lost because the Pi was power-cut right after the write to the FAT
boot partition.

**Two pieces of software make it exact:**

| Piece | What it does | Why |
|---|---|---|
| `/usr/local/sbin/rtc-hctosys` + `/etc/udev/rules.d/90-rtc-hctosys.rules` (`car/config/rtc-hctosys.sh`, `car/config/90-rtc-hctosys.rules`; `install.sh` installs both) | When `/dev/rtc0` appears, waits for the RTC's second to turn over and sets the system clock at that instant; logs `rtc-hctosys: system clock set from RTC …` | The kernel copies the RTC in whole seconds, truncating (0 to −1 s of error), and on the first boot with the module it did not copy it at all (most likely the RTC had no valid time yet). The script covers both |
| `rtcsync` in `chrony.conf` (Trixie's default) | Writes the NTP time back to the RTC (the kernel's 11-minute mode) | Keeps the RTC right without a cron job. Nothing to set up |

Check: `cat /sys/class/rtc/rtc0/name` (`rtc-ds1307 11-0068`), `journalctl -b -t rtc-hctosys` (one line,
about 15 s after boot), and `journalctl -b | grep rtc-ds1307` (`setting system clock to …`). This
image has no `hwclock` and no `i2cdetect`; nothing here needs them.

**Measured** — the Pi switched off, then booted with the clock compared to NTP afterwards (the
`rtc-hctosys` instant reconstructed from the monotonic clock once chrony had synced; chrony synced
25–40 s *after* the RTC had set the clock, so the error is what the Pi had with no network):

| Time off | Boot clock error |
|---|---|
| 2.5 min | +0.242 s |
| 30 min | +0.047 s |
| 3 h 18 min, power fully removed (RTC on the coin cell) | −0.472 s |

Against `clock-save` alone the error was the whole off-time (2 min 36 s after a 2.5-minute cut).
What remains is **not drift** — the DS3231's ±2 ppm is at most 24 ms in 3 h — but the phase at
which the RTC was last written: the kernel writes it through a slow software bus, so its second
boundary can sit a few hundred ms off. If that margin ever matters, compensate in `rtc-hctosys`.

`clock-save` stays installed underneath: harmless with the RTC, and the fallback for a board
without one.

**Before the car:** the cheap HW-084 module has a charging circuit (a resistor and a diode feeding
the coin cell from VCC). A CR2032 is not rechargeable; remove that resistor before the module goes
into a car. At 3.3 V it barely conducts, which is why the bench ran with it in place.

#### 7.7.4 What was considered and rejected

Making the agent wait for `chronyc waitsync` before it starts would put right times on every point
— and **lose the first ~50 s of CAN at every boot**, which in a car powered from the ignition are the
seconds you most want (engine start). It also breaks design rule 2: with no link the clock never
syncs, and a wait with no timeout would never start the agent. Wrong-by-minutes stamps with the data
present beat right stamps with the data missing. The RTC removes the trade-off.

**Gate ✅** — `gps_check.py` passes, `chronyc tracking` shows a small offset, `boot_check.sh` shows
both lines of its *clock* stage `ok`, and after a power cut the agent's first log line is within the
off-time of the real time rather than at the time of the first boot — and with the DS3231 fitted,
`journalctl -b -t rtc-hctosys` shows the clock set from the RTC before chrony's first sync.

### 7.8 Lap counting — the car finds its own start/finish line

Added 2026-10-11. The agent turns the GPS track into **laps** and publishes one `LAP` point each time the
car crosses its start/finish line. There is no track to configure: **each session finds the line by
itself**, and the dashboard (Part 9.7) shows a Formula-1-style timing table from it.

**How it finds the line.** The session usually starts away from the circuit (a paddock a few hundred
metres off), so the line cannot be "where the car began". It is the **first place the car comes back to**:
the agent keeps a trail of recent fixes, and the first time the car is within `radius_m` (25 m) of an
earlier fix, having driven at least `min_loop_m` (150 m) of road and `min_lap_s` (30 s) since, **and
heading the same way** (± `heading_tol_deg`, 45°), it puts a gate there — a segment across the road,
through the middle of the two passes, along their mean heading. The first pass is stamped as the start of
lap 1; from then on every crossing in the right direction closes a lap. The crossing instant is
interpolated between the two fixes on either side of the gate, not taken at the fix.

Two cases the heading test exists for, both in the self-check: a **figure-eight** (the bench track) crosses
itself every lap at 90°, and a road driven **out and back** revisits every point the other way round. A
distance test alone calls both laps.

**What it publishes.** Measurement `LAP`, the usual `car` + `session` tags, one point per event:

| Field | Type | When | Meaning |
|---|---|---|---|
| `lap` | int | always | 0 on the point that sets the line, then 1, 2, 3 … |
| `lap_time_s` | float | a lap closed | seconds from the previous crossing |
| `lap_best_s` | float | a lap closed | best lap of the session so far |
| `lap_delta_best_s` | float | a lap closed | this lap minus the best **before** it (0 on the first) |
| `gate_lat`, `gate_lon`, `gate_heading_deg` | float | always | where the line is; 9 significant digits on the coordinates |

Types never change between points (Part 10.1: InfluxDB rejects a field that flips type). The point is
stamped with the **crossing time**, so a spooled or backfilled lap lands where it happened. `health` also
carries `gps_laps`. A `LAP` point goes through the same queue, spool and archive as everything else and
the server needed no change; the 1 s downsample task includes it.

**Lap 1 is the odd one.** It is the first circuit lap, driven out of the paddock — a rolling start, cold
tyres, perhaps traffic — and it is timed from wherever the car first crossed the discovered line, so it
is usually slow and not comparable with the rest. It is logged at the moment the line is found, together
with the point that sets the line (`lap` 0). The dashboard hides it by
default (**Hide first N laps**, default 1). With a fixed gate (below) lap 1 is a normal lap.

**Precision: ± 1–2 s.** That was the requirement, and 1 Hz GPS delivers it: the gate is crossed between
two fixes a second apart, and the sample time is the agent's clock when `mmcli` returned (the NMEA time
is not used), which adds up to about a second of read-latency jitter. On the bench's synthetic tracks the
error was within 2 s with 3 m of position noise and ± 0.4 s of read jitter. If it must be better, extract
the RMC UTC time in `parse_nmea` and stamp with that, and get a 5–10 Hz receiver (Part 7.5) — neither is
done.

**Config** — `gps.laps` in `agent.yaml` (every key optional):

```yaml
gps:
  laps:
    enabled: true
    radius_m: 25          # "back at a place it was before"
    min_loop_m: 150       # road driven before a return can count
    min_lap_s: 30         # shortest lap accepted; also the debounce at the line
    heading_tol_deg: 45
    max_hdop: 6           # fixes worse than this are not used (also needs >= 4 satellites)
    # gate: {lat: -23.5577, lon: -46.7312, heading_deg: 90}   # a fixed line, heading of travel
```

Leave `gate` out unless the line must be somewhere specific (a real start straight, say): with it the
agent skips discovery, the first crossing starts the clock and lap 1 is a full lap. While the line is still being
searched for, a car under 3 km/h feeds nothing, so GPS wander on the grid is not a loop.

**What it cannot do — know these before a race weekend**

- **A paddock with a loop in it.** A parking area or a pit lane that is itself 150 m or more of road and
  returns to a point going the same way arms the line there. Symptom: the table shows laps of 20–40 s on
  the first outing and the gate (`gate_lat/lon`) is not on the track. Fix: raise `min_loop_m` above the
  paddock loop, or give the real `gate`.
- **A hole in the track record.** A gap over 10 s is not interpolated; a crossing inside it is lost and
  the next lap reads double. A tunnel, a tree canopy or a lost fix does this. The table shows it as one
  lap about twice the others; hide it or read it as two.
- **A pit-lane pass** over the line inside `min_lap_s` of the previous crossing is ignored; a slower one
  is a (long) lap.
- **Two circuits in one session** (a different track after lunch) keep the first line. Restart the agent
  — a new session — between them.
- **HDOP.** Fixes at HDOP above 6 are discarded. The bench saw 0.8–8.0 at 3–9 satellites indoors by a
  window; on a track with sky this is rarely an issue, under trees it is.

**Prove it without a car.** `python3 tools/lap_selfcheck.py` (about 20 s; runs on the PC too — it stubs the
CAN and MQTT libraries as `gps_selfcheck.py` does). It drives the real `LapTimer` with synthetic 1 Hz
fixes: a paddock approach into a stadium track (5 laps, each 59.5 s ± 2), a session starting on the line,
a figure-eight, a single out-and-back, 3 m noise with ± 0.4 s jitter, 6 s dropouts, HDOP 9 and 2
satellites (nothing counted), a parked car, a fixed gate and its reverse direction, `nan`/`inf` input
(never raises — the GPS thread must not die from it), and the `GpsReader` wiring with constant field
types. For the whole chain on the bench, set `gps.source: fake` with `fake: {lap_s: 60}` and
`laps: {min_lap_s: 15, min_loop_m: 100}`, restart the agent, and the *Lap times* panel fills within
about three minutes (**put the config back afterwards** — `boot_check.sh` fails a car on `fake`).

**Gate ✅** — `lap_selfcheck.py` passes; on a real circuit, drive three laps and compare the table with a
stopwatch: each lap within ± 2 s, and the journal says `lap line set at …` once and then `LAP n: …`
once per lap. **Not yet proven:** a real circuit. The first outing is the test — see Part 19.


---

## Part 8 — Tailscale: how the car finds the server

This part replaces the domain name, the TLS certificate, the private MQTT CA, the port forward and
both cloud firewalls from the old design. It is worth understanding rather than just following.

### 8.1 The problem it solves

The car is behind **carrier NAT** — the modem's public IP is shared and nothing can connect inward.
The PC is behind a **home or campus router**, usually with no public IP either, and it moves
between networks. Two machines that can both dial out but neither of which can be dialled.

Tailscale gives every device a stable `100.x.y.z` address on a private WireGuard network. Both ends
dial out to a coordination server, then talk **directly to each other**, encrypted end to end. From
the software's point of view they are on the same LAN, wherever they physically are.

That is why there is no TLS in the broker config. WireGuard has already authenticated and encrypted
the transport, and the port is not reachable from the internet at all. **The MQTT passwords and ACL
are still there and still matter** — Tailscale decides *which machines* can reach the port, the ACL
decides *what each account may do* once they are there. Different questions; you want both answers.

### 8.2 Install

**On the PC:** download the Windows installer from `tailscale.com/download`, sign in with the
**team** account, and in the admin console rename the machine to `baja-server`.

**On the Pi:**

```bash
# on the Pi
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up --ssh --hostname baja-car1
```

It prints a URL. Open it, sign in with the same team account, done. `--ssh` also gives you
`ssh <user>@baja-car1` from any team laptop, anywhere — which you will want the first time the car
is on the far side of a paddock.

**Three things the Zero 2 W bench learned about this step.**

1. **`tailscale up` needs a human with a browser.** It blocks, prints a `https://login.tailscale.com/a/…`
   link, and the link has to be opened and approved by someone logged in to the account. Run it as
   `sudo tailscale up --ssh --hostname baja-car1 --timeout=600s` so it gives up cleanly, and expect
   to re-issue the link if nobody got to it in time.
2. **One account = one tailnet, and machines in different tailnets cannot see each other.** If the
   PC is on one login and the Pi on another, `tailscale ping` simply fails. Sign every machine in
   with the *same* account, or invite the others into that tailnet (Admin console → Users → Invite
   users; or share a single machine with **Machines → ⋯ → Share**). A login screen that quietly
   picks the browser's already-open Google account is how the wrong one gets used — check
   `tailscale status` for the account name on each machine before going on.
3. **Two Pis, one car name.** While a 3B+ and a Zero both exist on the tailnet, give them different
   hostnames (the Zero ran as `baja-car1-zero`), and let **only one publish as `car1` at a time** —
   two agents on the same MQTT account and topics interleave their points into one series.

**Whose account.** The bench was run on one team member's own account, and the team address
invited afterwards, because it was faster. That is acceptable for a bench and wrong for the car: the
account, like the server PC and the SD card, has to outlive whoever set it up. Create a team-owned
login (an e-mail the team controls, two-factor on, recovery shared between at least two people),
make *that* the tailnet owner, and invite individuals into it. Moving a machine between tailnets
means logging it out and in again, so do it before the car depends on it. **Open: not done yet** —
Part 19.

### 8.3 Two settings that will bite you if you skip them

**Turn on MagicDNS.** Admin console → DNS → enable MagicDNS. Without it, `baja-server` does not
resolve and you have to hard-code `100.x.y.z` everywhere. With it, the name works from every device
on the tailnet and survives the server PC being reinstalled.

**Disable key expiry on both machines.** Admin console → Machines → each device → **Disable key
expiry**. By default a node's key expires after ~6 months and the device silently drops off the
tailnet until someone re-authenticates it interactively. On a car that lives in a workshop, that
failure arrives without warning, months later, and looks exactly like a dead modem.

### 8.4 Verify

```bash
# on the Pi
tailscale status              # baja-server should be listed
tailscale ip -4               # this Pi's 100.x address
ping -c 3 baja-server
```

Then prove the actual path, not just ICMP — with the broker running (Part 9):

```bash
# on the Pi
mosquitto_pub -h baja-server -p 1883 -u car1 -P '<MQTT_CAR1_PASSWORD>' \
  -t 'baja/car1/telemetry' -m 'test,car=car1 value=1'
```

Silence means success. `Connection refused` means the broker is not up or is bound to the wrong
interface (see `MQTT_BIND` in Part 9). `Connection Refused: not authorised` means the password or
the ACL — which is a much better problem, because it means the network works.

**If the server PC is not (yet) named `baja-server` in Tailscale**, point the agent at the name it
does have — `mqtt.host` in `/etc/baja-agent.yaml` takes any MagicDNS name or tailnet IP (the Zero
bench used the PC's own MagicDNS name). Do **not** try to alias `baja-server` in `/etc/hosts`:
cloud-init rewrites it at every boot (Part 4.1). `boot_check.sh` tests `baja-server:1883` by name
and prints a **warning, not a failure**, when that name does not resolve; it clears the day the PC
carries the name.

Two more commands that tell you more than `ping`, since a Windows PC drops ICMP:

```bash
tailscale ping <name>         # "pong ... via <ip>:<port> in NN ms" = direct; "via DERP(...)" = relayed
nc -vz <name> 1883            # "succeeded" = the broker is reachable over the tailnet
```

### 8.5 What this costs on the SIM

Tailscale keepalives are a few bytes every few seconds — negligible against 13.5 KiB/s of
telemetry. Direct connections are the normal case; if the two ends cannot negotiate one, traffic
falls back to a relay (DERP), which adds latency but still works. `tailscale status` tells you
which you got: a bare IP means direct, `relay "..."` means DERP.

**Gate ✅** — `ping baja-server` works from the Pi over **4G with Wi-Fi disconnected**, and key
expiry is disabled on both machines.

*Measured on the Zero 2 W bench, Wi-Fi off, 4G only:* the Tailscale link reconnected **6 s** after
Wi-Fi was cut, `tailscale ping` answered in **40–48 ms** over a **direct** path through the carrier's
address (no DERP relay), and ~12.9 MB crossed it in 100 s carrying telemetry and 480p video.

### 8.6 Letting the team in without handing over the PC

By default every device on a tailnet can reach **every port** of every other device, and the PC's own
Windows services (remote desktop 3389, file sharing 445) are ports too. Inviting a teammate to look at
Grafana would also let them knock on those. Two layers fix it, and you want both.

**Layer 1 — Tailscale access rules** (admin console → *Access controls*, free plan included; this is a
security setting, so the account owner applies it). Tag the machines, name the people, open only the ports
each side needs. Ports are the ones `server/pc/docker-compose.pc.yml` publishes:

```jsonc
{
  "groups":    { "group:team": ["massao@example.com", "other@example.com"] },
  "tagOwners": { "tag:server": ["autogroup:admin"], "tag:car": ["autogroup:admin"] },
  "acls": [
    // the car: the broker and the video feed, nothing else
    { "action": "accept", "src": ["tag:car"],         "dst": ["tag:server:1883,8890"] },
    // the team: Grafana and the video viewer (add 8086 for pandas queries against InfluxDB)
    { "action": "accept", "src": ["group:team"],      "dst": ["tag:server:3000,8889,8189,8888"] },
    // the owner: everything
    { "action": "accept", "src": ["autogroup:admin"], "dst": ["*:*"] }
  ]
}
```

Tag the PC with `tailscale up --advertise-tags=tag:server` and the Pi with `tag:car` (each re-authenticates;
a tagged device is owned by the tag, not by whoever logged in, which is also why the Pi's key stops
depending on one person). Check the SRT/WebRTC ports against the compose file before trusting the list:
a port missing from the rule is a video that connects and shows black.

**Layer 2 — publish the containers on the tailnet address only.** The compose file publishes Grafana,
InfluxDB, MediaMTX and the broker on `0.0.0.0`, which includes the LAN and Wi-Fi the PC is on, with or
without Tailscale. Set `BIND_HOST=<tailscale ip -4>` in `server/pc/.env` (and clear `MQTT_BIND`, which
overrides it) and `docker compose -f docker-compose.pc.yml up -d`. From then on none of them answers on the
LAN. Two costs: `http://localhost:3000` on the PC stops working (use the `100.x` address or the tailnet
name), and Docker must start after Tailscale — if a container will not come up after a reboot, run `up -d`
again.

**Also:** two-factor on the Tailscale account, device approval on, no Tailscale SSH, exit node or subnet
routes on the PC, and a **Viewer** account per person in Grafana rather than the admin password. The proper
fix is still a server that is not somebody's personal PC, on a team-owned tailnet (Part 19).

**Gate ✅** — from a teammate's device `http://<server>:3000` opens, and a connection to the PC's 3389 or
445 is refused; from a device on the PC's LAN but **off** the tailnet, `<pc-lan-ip>:3000` does not answer.
**Not run yet** (written 2026-10-11): neither layer has been applied.


---

## Part 9 — The server PC

Everything here runs on the team PC, in **Git Bash**, from the repo you cloned with
`git clone git@github.com:Poli-Baja-org/Telemetria_Rasp.git`.

### 9.1 What runs

| Container | Port | Job |
|---|---|---|
| Mosquitto | 1883, 8083 | MQTT broker. The car publishes here; browsers and the Streamlit app read over WebSocket on 8083. |
| Telegraf | — | Subscribes, parses line protocol, writes to InfluxDB. No glue code. |
| InfluxDB | 8086 | Storage. Two buckets — see Part 10. |
| Grafana | 3000 | Dashboards. |

No Caddy and no TLS — Part 8 explains why. MediaMTX (the camera, Part 14) is the fifth service.

### 9.2 First-time setup

```bash
cd server/pc
cp .env.example .env
```

Fill in `.env`. Generate every password and token with `openssl rand -base64 24 | tr -d '/+='`;
read the comments in the file, they explain each one. Leave `GRAFANA_INFLUX_TOKEN` blank for now.

**The `tr` is not optional.** Raw base64 can contain `/`, `+` and `=`, and those break `.env`
parsing, YAML quoting and `mosquitto_passwd` in three different and unhelpful ways. `setup.sh`
prints the same recipe when it refuses an unfilled `.env`.

```bash
./setup.sh                                    # creates the three MQTT accounts
docker compose -f docker-compose.pc.yml up -d
docker compose -f docker-compose.pc.yml ps    # five services running (mediamtx: Part 14)
```

Windows will prompt for a firewall exception the first time. **Allow it on private networks** —
without it nothing can reach the broker.

Then build the database and rotate the Grafana token:

```bash
cd ..
./influx/provision.sh --pc
```

That script is the reason `docker compose up` is not the end of the job. It creates both buckets
with the right retentions, **runs the downsampling Flux as a plain query before registering it as a
task**, registers the task only if that succeeded, and mints two scoped read-only tokens. It ends
by running its own two verification queries and printing `ok` or `EMPTY` for each.

> **At this point in the sequence both of those checks will say `EMPTY`, and that is correct.**
> Nothing has published a single point yet. The checks earn their keep when you rerun the script
> after data is flowing. What proves *this* step is that the Flux compiled and the two tokens
> appeared.

**Save both tokens now — InfluxDB will not show them again.** `baja-grafana` goes into `.env` in a
moment; `baja-readonly` is the one you hand a subteam.

**Gate ✅** — both buckets created, the Flux validated, the task registered, two tokens printed.

### 9.2b Prove the server before involving the Pi

```bash
pip install paho-mqtt
python car/tools/fake_publisher.py --host localhost --port 1883 --no-tls \
    --user car1 --password '<MQTT_CAR1_PASSWORD from server/pc/.env>'
```

This publishes synthetic line protocol straight at the broker from the PC itself — the same payload
shape, the same topics and the same credentials the car will use. Leave it running for a minute and
open Grafana.

Do this **before** you touch the Pi. It removes an entire class of ambiguity from everything that
follows: if the fake publisher draws a trace and the Pi later does not, the fault is the Pi, its
config, or the network between them — and you have halved the search space for free.

With it still running, rerun `./influx/provision.sh`; the raw check should now report `ok`.

**Gate ✅** — a moving trace in Grafana, sourced from the PC alone, with no Pi involved.

### 9.2c Rotate the Grafana token

Take the `baja-grafana` token, put it in `server/pc/.env` as `GRAFANA_INFLUX_TOKEN=`, and:

```bash
docker compose -f pc/docker-compose.pc.yml restart grafana
```

Until you do that, the Grafana datasource is running on the **admin** token — the one that can
delete every bucket you own — because on a fresh install it is the only token that exists. It works,
which is exactly why it is easy to leave.

### 9.3 Reaching it

| From | URL |
|---|---|
| The server PC itself | `http://localhost:3000` |
| Any tailnet device (phone, laptop, paddock tablet) | `http://baja-server:3000` |
| InfluxDB API, for pandas | `http://baja-server:8086` |
| Raw MQTT over WebSocket | `ws://baja-server:8083` — user `pit`, read-only |

Grafana login is `admin` and `GRAFANA_PASSWORD`. Set `GRAFANA_ANONYMOUS=true` in `.env` if you want
the paddock tablet to skip the login screen; that is reasonable here because the tailnet already
limits who can reach the machine, and unreasonable if the PC also sits on a shared LAN at
competition.

### 9.4 Starting and stopping it

The PC is not always on, and that is the design.

```bash
cd server/pc
docker compose -f docker-compose.pc.yml up -d      # start (also after a reboot)
docker compose -f docker-compose.pc.yml ps         # check
docker compose -f docker-compose.pc.yml logs -f telegraf
docker compose -f docker-compose.pc.yml stop       # stop, keep data
docker compose -f docker-compose.pc.yml down       # remove containers, keep data
docker compose -f docker-compose.pc.yml down -v    # WIPE the data volumes
```

`restart: unless-stopped` is set on every service, so if Docker Desktop is configured to start on
login the whole stack comes back by itself after a reboot. Do that — Settings → General → *Start
Docker Desktop when you sign in*.

**Nothing is lost while it is off.** The agent spools to the SD card and replays at the original
timestamps when the broker returns. What you lose is the *live view*, not the data.

#### 9.4b Two traps from bringing the server up on a second machine

**Two checkouts of this stack on one PC collide, silently.** Compose names a project after the
*directory* it is run from, and both this repo's `server/pc` and any older copy (the bench
prototype lived in `<prototype>/server/pc`) are called **`pc`**. They then share container names
(`pc-mediamtx-1`, …) and volume names (`pc_influx_data`, …). `docker compose up` in one of them
quietly **recreates the other's containers** from its own files — and because of
`restart: unless-stopped`, whichever checkout ran last comes back after every reboot of Docker
Desktop. The symptom is a stack that "works" but behaves like an older one: a MediaMTX that wants a
password to publish when this repo's config wants none, or a Grafana without your last dashboard
change. To see which checkout a running container came from:

```bash
docker inspect pc-mediamtx-1 --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}'
```

Run only one of them, and bring that one up with `up -d`; the volumes (and so the data and tokens)
are shared by name, so switching checkouts keeps the history.

**`TAILSCALE_IP` in `.env` must be *this* PC's address.** `.env` is copied between machines, and the
copy carries the *other* PC's `100.x` address. MediaMTX advertises that address as the WebRTC media
destination (Part 14.3): with the wrong one a browser on another tailnet device connects and then
shows **black video**, while a browser on the PC itself still works (it uses `127.0.0.1`). After any
move to a new PC or tailnet:

```bash
tailscale ip -4                                   # this PC's address (Windows: tailscale.exe ip -4)
# put it in server/pc/.env as TAILSCALE_IP=..., then recreate only MediaMTX:
docker compose -f docker-compose.pc.yml up -d mediamtx
docker inspect pc-mediamtx-1 --format '{{range .Config.Env}}{{println .}}{{end}}' | grep WEBRTCADDITIONAL
```

### 9.5 Adding a second car later

```bash
# 1. add a block for car2 in server/mosquitto/acl, copying car1's
# 2. create the account
cd server/pc
docker run --rm -v "$PWD:/m" eclipse-mosquitto:2 \
  mosquitto_passwd -b /m/passwd car2 THEPASSWORD
docker compose -f docker-compose.pc.yml restart mosquitto
```

Nothing else changes. `car` is already a tag on every point, and the Grafana dashboard has a `car`
variable.

**Gate ✅** — `docker compose ps` shows five services up, `provision.sh` printed two tokens, the
fake publisher draws a trace in Grafana, and the datasource still works after the token rotation.

### 9.6 The drivetrain and brake panels — CVT curve, gear ratio, last braking

Three panels at the bottom of *Baja – Live*, added 2026-10-11 for the powertrain and dynamics subteams.
They compute from signals the car already sends (`ENGINE_STATUS.rpm`, `WHEEL_SPEED.speed_kmh`,
`BRAKE_PRESSURE.front_bar` / `rear_bar`), so nothing changes on the Pi or in the DBC. The queries are
Flux, in `server/grafana/dashboards/baja-live.json`.

| Panel | Shows | How |
|---|---|---|
| **CVT curve — engine RPM × speed** | One dot per 200 ms: X = wheel speed, Y = engine RPM | An XY Chart (a *beta* panel in Grafana 11.1). The two measurements are aligned on 200 ms windows and pivoted into one row. Always the last 15 minutes, whatever the dashboard range (panel time override) |
| **Gear ratio — engine RPM / axle RPM** | That ratio against time | See below |
| **Last braking — front / rear pressure and bias** | The most recent braking: front and rear pressure (left axis) and front bias, front ÷ (front + rear) in % (right axis, dashed), against **seconds since the braking began** | A `trend` panel (numeric X). Looks at the last 10 minutes (panel time override) |

**The ratio.** The axle's speed is not measured; it comes from the wheel speed and the wheel size:

```
axle_rpm = speed_km/h × 1000 / 60 / (π × diameter_m)         diameter_m = wheel_in × 0.0254
ratio    = engine_rpm / axle_rpm = rpm / (speed_km/h × k),   k = 1000 / 60 / (π × diameter_m)
```

For the 23 in wheel, the circumference is 1.835 m and **k = 9.08 axle rpm per km/h**: 2 250 rpm at
10.4 km/h is a ratio of ≈ 23.8. It is the **total** ratio — the CVT and the final reduction together —
because both are between the engine and that axle. Three boxes at the top of the dashboard set the
numbers, so nobody edits a query: **Wheel Ø (in)** (23), **Min speed for ratio (km/h)** (3) and
**Braking threshold (bar)** (5).

Below the minimum speed the point is left out: the quotient grows without bound as the wheel stops, and
a ratio of 400 at a standstill is noise, not information. The bench showed ~50 at a 3–5 km/h launch
falling to 12–13 at speed — what a CVT should do.

**The last braking** is the run of samples where the front **or** the rear pressure is at or above the
threshold, ended by a gap of more than half a second (50 ms windows, so a single pulse is not a braking
and a brake held through a corner is one). The query numbers those runs and keeps the last; with no
braking above the threshold in the window it returns nothing (an empty panel) rather than an error.

**What to know before trusting them**

- **One wheel.** The DBC has a single `speed_kmh`. In a corner the inner wheel is slower, so the ratio
  reads high and the CVT curve smears; with two wheel speeds, average them. The accuracy of "23 in" also
  matters: a tyre's rolling diameter under load is a little less than its nominal one, and the ratio
  scales with it directly.
- **Wheel slip counts as ratio.** A wheel that spins faster than the ground, or locks under braking,
  moves the axle-speed estimate: the ratio and the curve are only as good as the speed signal.
- **The bench data is synthetic.** The STM32 nodes tie RPM to speed linearly, so the CVT curve on the
  bench is a straight band, not the plateau a real CVT draws, and the "braking" runs a few seconds of
  noisy pressure around the threshold. It proves the panels, not the car.
- **XY Chart is beta** in the Grafana version this project pins (11.1.0). It matches the X field by
  *display name* — which the panel renames to "Speed" — so renaming that field breaks the chart without
  an error (it draws empty). Sessions restored from the on-card archive (Part 11.7) feed these panels
  too: load them back with `influx write` and widen the time range.
- **Cost.** Each panel is a Flux query that Grafana re-runs at the dashboard's refresh (5 s minimum).
  The braking panel scans 10 minutes of 50 Hz pressure and the CVT panel 15 minutes of two channels;
  both were comfortable on the bench PC, but a long range on a slow machine is where they would show it.

### 9.7 The lap-timing panels

Six panels at the bottom of *Baja – Live*, added 2026-10-11, fed by the `LAP` points of Part 7.8. The
agent does the counting; the panels only format.

| Panel | Shows |
|---|---|
| **Laps** | Laps completed in the latest session of the time range, **not counting** the first *Hide first N laps* |
| **Last lap**, **Best lap** | `m:ss.mmm` — text built in Flux, because Grafana's own duration units print `01m:02s:950ms` |
| **Last lap vs best** | Last lap minus the best shown: 0 in purple/green when it *is* the best, orange then red as it gets slower |
| **Lap times** | The timing table, latest lap first: **Lap**, **Time**, **vs best**, **vs prev**, and `BEST` on the fastest. `vs best` is purple for the best, green within 0.5 s, orange to 2 s, red beyond |
| **Lap time per lap** | Lap time against lap number, with the best lap as a dashed line — a falling-then-flat trend is the driver learning the track, a step up is traffic or a fault |

One box at the top, **Hide first N laps** (default **1**), drops the out-lap from every panel at once;
set it to 0 to see it. The panels show **one session** — the most recent one that has a lap in the time
range — because lap numbers restart each session; to look at an older run, move the time range onto it.
They follow the dashboard's time range, so on a long range the table is longer, not slower.

How they are built, since the Flux is not obvious: all six share one preamble that selects the
`LAP` points of `${car}`, converts both fields to float (an int and a float cannot share a `_value`
column after `group()`), picks the latest `session` with a sentinel row so `findRecord` cannot fail on an
empty range, pivots `lap` and `lap_time_s` onto one row, and drops the first N laps. `best` is the
minimum, also behind a sentinel; `vs prev` uses `difference(keepFirst: true)` so the first row keeps
its place. With no laps every panel is empty, not an error — checked with an unknown car and with N
larger than the lap count.

**Known rough edges.** The panels are numbers from a 1 Hz position (± 1–2 s, Part 7.8), so `vs best` of
0.3 s between two laps is inside the noise; read the trend, not the third decimal. The table colours are
absolute gaps in seconds (0.5 s, 2 s): on a 4-minute lap the normal spread is larger and rows will look
orange or red; change the thresholds in the panel's overrides. And a blank panel on first load is Grafana's: the Flux runs in about a second, but with the
whole dashboard opening at once the first paint can take 15 s.

### 9.8 Alerts and the "no data for" counter

Two things on *Baja – Live* exist for the pit and not for analysis. Both are on the top row.

| Panel | What it shows | Requirement | Defined in |
|---|---|---|---|
| **Sem dados há** | Age of the stalest message of `${car}`'s current session (capture time on the Pi vs. now on the PC), the message's name (**Mais atrasada**), and the LWT state `online`/`offline` | REQ-022 | `baja-live.json`, panel 40 |
| **Alertas** | The threshold rules linked to this dashboard, red when one fires, one line per car | REQ-027, REQ-097 | `server/grafana/provisioning/alerting/baja-alertas.yml` |

**The rules.** Both are evaluated every 10 s on the last value of the last 5 min, and fire at once
(`for: 0s`):

| Rule | Fires when | Why that number |
|---|---|---|
| Combustível na reserva | `FUEL_LEVEL.fuel_pct` ≤ 20 | Reserve at 20 % of the tank (1.14 L), the same on the driver's panel and here (Phase 1 decision, 2026-12-01) |
| Bateria baixa | `BATTERY_VOLTAGE.voltage_v` (or v0.2's `BATTERY`) ≤ 10.0 V | REQ-097 is "less than 14 min of energy left". On the discharge curve of the team's battery (STA homologation, 2026-01-27: Li-Ion 3S, 10.8 V, 7.8 Ah, 12.75 → 9.13 V in 4.92 h at 1.56 A), 14 min of reserve is ~9.85 V with the whole car at 1.56 A and ~9.6 V with the system alone at 1.0 A. 10.0 V is the 4.46 h point: ~0.72 Ah left, 28–43 min — margin for one table point every 15 min on a steep final knee |

Two decisions in them that look wrong and are not:

1. **No data → OK, not Alerting.** A dropped link is not an empty tank. The counter shows the dropped
   link; the 5 min look-back keeps the last value through a short outage, so a firing alert does not
   clear because the link blinked.
2. **No contact point.** At the pit the screen *is* the alert. Grafana's default e-mail contact point
   has no SMTP and logs a failed send when a rule fires — harmless.

**The counter.** For each message of the car's **current session** (the `session` tag of the newest
point) it takes the age of that message's newest point, and shows the **oldest** of them, with its name in
*Mais atrasada*. The newest point alone is not enough: in TST-407 (2026-12-03) one bench node left alone on
the bus kept re-sending the same frame (no ACK — the MOD-04 only listens), `ENGINE_STATUS` kept arriving
frozen, and a newest-point counter stayed green while brakes, speed and fuel had stopped. With the stalest
message, the same harness cut and a node switched off went red in 6.4 s and 7.0 s. Earlier sessions do not
count, so a message that existed only in an old test does not hold it red; with no CAN yet in the session it
falls back to the newest CAN point of any session, and to 21 600 s when nothing arrived in six hours. It
leaves out `health` (every 10 s) and `link` (retained), which would hide a dead CAN feed behind a live
agent, and GPS, which publishes only with a fix. With live data it reads 0–1 s: on 2026-12-02, ≤ 0.1 s for the
50 Hz messages and ≤ 1.1 s for `FUEL_LEVEL` at 1 Hz. It includes the clock offset between the Pi and
the PC — a negative value means the Pi is ahead. Green below 3 s, orange to 6 s, red from 6 s (6 s
is the bound proposed for REQ-020 in the requirements review). The LWT lags a dead 4G link by up to
1.5 × the MQTT keepalive; the counter is the faster sign. **Grafana caps a provisioned dashboard's
refresh at 5 s by default** (`min_refresh_interval`; the log says "Changing refresh interval … to
minimum" at startup), which would make the counter move in 5 s steps. The compose file sets
`GF_DASHBOARDS_MIN_REFRESH_INTERVAL: 1s` so the dashboard's `1s` is honoured. That alone is not enough:
the dashboard must also list `1s` in `timepicker.refresh_intervals`. Without that list Grafana uses its default
(5s, 10s, 30s, …), the picker offers no 1 s, and reloading a page whose URL says `refresh=1s` silently turns
it into 5 s — the counter then moves in 5 s steps and the frame-to-screen time can reach ~6 s. Measured with
both in place (TST-403, 2026-12-03, over 4G): Grafana queried every 1.006 s on its own, and a CAN value step
reached the screen in 0.49–1.40 s. If you edit the dashboard, reload it and check that the picker still shows
**1s**.

**Changing them.** The dashboard reloads by itself within 10 s (7.4). **Alert rules do not**: Grafana reads
`provisioning/alerting/` only at startup, and provisioned rules are read-only in the UI on purpose.

```bash
docker restart pc-grafana-1     # ~10 s without the screen; MQTT, Telegraf, InfluxDB keep running
docker logs --since 1m pc-grafana-1 2>&1 | grep provisioning.alerting   # "finished to provision alerting"
```

Change a threshold in **two** places: the `expression` of refId C in `baja-alertas.yml`, and the
threshold line of panel 7 (fuel) or 8 (battery) in `baja-live.json`. When the car moves to DBC v1.0,
fuel arrives as `FUEL_LEVEL.fuel_l` in litres: change the field to `fuel_l` and the threshold to 1.14.

**Proving them on the bench (TST-406, TST-407).** Fuel: the test firmware of the rear-module
Blue Pill (`MOD04_NosTeste`, DBC v0.3, kept with the TCC test results) takes `SET 4 <value>` on its
serial port — `SET 4 15` fires the rule within ~10 s plus the agent's 1 Hz `FUEL_LEVEL` rate, `AUTO`
puts it back at 75 % and clears it. Battery: DBC v0.3 has no voltage message, so write
the point straight into the database from the PC — this proves the station's alert, not the CAN chain. The rule fires on the next evaluation and
clears by itself 5 min later, when the point leaves the look-back (or write 12.0 V to clear it at
once). The point stays in the database like any other — the `session=tst406` tag is how you find it:

```bash
docker exec pc-influxdb-1 influx write -b telemetry -p s \
  "BATTERY_VOLTAGE,car=car1,session=tst406 voltage_v=9.80 $(date +%s)"
```

The counter: stop the data (unplug the CAN pair, or `docker stop pc-mosquitto-1` on the PC) and watch
it climb; start it again and it drops back under 3 s.

| Symptom | First thing to check |
|---|---|
| *Alertas* is empty | Rules not loaded: no `finished to provision alerting` in the log since the last edit — restart Grafana |
| A rule shows **Error** | Run its Flux in Explore; a renamed measurement or field is the usual cause |
| Fuel at 15 % but no alert | The look-back is 5 min: is `FUEL_LEVEL` arriving at all? The counter and the *Fuel level* panel say |
| Counter shows `> 6 h` | No telemetry for `${car}` in six hours — wrong car in the variable, or nothing is publishing |
| Counter negative | The Pi's clock is ahead of the PC's (Part 7.7) |

**Gate ✅** — `SET 4 15` turns *Combustível na reserva* red within 20 s and `AUTO` clears it; a written
9.8 V point turns *Bateria baixa* red; stopping the data turns the counter red within ~10 s.


---

### 9.9 Panel order — five bands, most urgent first

*Baja – Live* is read top to bottom by someone in the pit with a few seconds to spare, so the order is
the order of urgency, not the order the panels were built in. It follows the criticality ranking of
the requirements phase — fuel level, brake-line pressure, engine RPM, wheel speed, track image, lap time —
with anything that asks for an action above any value.

| Band | Panels | Why there |
|---|---|---|
| 1 — Alerts and state | *Sem dados há*, *Alertas* (9.8) | An alert asks for a defined response; a stale screen makes every value below it a lie |
| 2 — Laps | *Laps*, *Last lap*, *Best lap*, *Last lap vs best*, *Lap times*, *Lap time per lap* (9.7) | What the pit radios to the driver |
| 3 — Quantities, by the ranking | *Fuel level*, *Brake pressure*, *Engine RPM*, *Wheel speed*, then *Battery voltage* | Fuel first: it is the one that ends a race |
| 4 — Image and map | *Camera*, *Track*, *GNSS* | Context; the picture is the first thing to starve on a weak link (rule 4) |
| 5 — Analysis | *CVT curve*, *Gear ratio*, *Last braking* (9.6) | Read between sessions, not during a lap |

The two IMU panels (acceleration, angular rate) are gone: nobody in the pit acts on them, the v0.3 DBC
has no IMU message, and the data is still in the database for a query. Panel IDs did not change, so the
alert rules' `__panelId__` links (7 and 8) still point at *Fuel level* and *Battery voltage*.
`server/grafana/dashboards/baja-live.json` is provisioned: change the file, not the dashboard in the UI.

## Part 10 — The data model and the database

### 10.1 The shape of a point

Every sample the car publishes is one line of InfluxDB line protocol:

```
ENGINE_STATUS,car=car1,session=20260831T202032-0fyl rpm=4143,fuel_pct=69.5,seq=812i 1788206824332254976
└─ measurement ─┘└──────── tags ────────┘└──────────── fields ─────────────┘└─ ns timestamp ─┘
```

| Element | Rule |
|---|---|
| Measurement | The **DBC message name**, verbatim. `ENGINE_STATUS`, `IMU_ACCEL`. Three measurements do not come from the DBC — see below. |
| Tags | **`car` and `session`. Nothing else.** |
| Fields | The decoded signals, plus `seq`, a monotonic counter for gap detection. |
| Timestamp | **Nanoseconds, taken at capture on the Pi** — not at arrival. This is what lets spooled data backfill into the right place on the graph. |

**Never make a measured value a tag.** Tags are indexed and become part of the series key, so a tag
that takes many values explodes cardinality and destroys query performance. `car` and `session` are
safe because they are small closed sets. `rpm` as a tag would create a new series for every distinct
engine speed.

#### The three measurements that are not DBC messages

| Measurement | Where it comes from | Fields |
|---|---|---|
| `health` | the agent, every 10 s, on `.../status` | `points_sent`, `points_spooled`, `queue_dropped`, `spool_files`, `spool_bytes`, `cpu_temp_c`, `throttled`, `disk_free_mb`, modem `rssi`/`rsrp`/`rsrq`/`snr`, and `gps_fix`, `gps_sats`, `gps_hdop`, `gps_points`, `gps_errors`, `gps_fix_age_s` |
| `link` | Telegraf, from the retained LWT on `.../lwt` | `value` — `online` / `offline` |
| `GPS` | the agent's GNSS thread (Part 7), on `.../telemetry` alongside CAN | `lat`, `lon`, `alt_m`, `speed_kmh`, `course_deg`, `sats`, `hdop`, `fix` |

`GPS` rides the ordinary telemetry topic on purpose. It is the reason position needed **no server
change at all** to start working: it is line protocol on a topic Telegraf already consumes, so it
inherits the spool, the backfill, the `car`/`session` tags and the batching that CAN data gets.

One field-type note, because it is unrecoverable if you get it wrong: `sats`, `fix` and `seq` are
written as integers and everything else as floats, **always**. InfluxDB rejects a point whose field
changed type, for the life of the shard, and the rejection appears in Telegraf's log rather than
anywhere the car can see. `lat` and `lon` are also written at nine significant figures instead of
the usual six — six leaves four decimal places, and 0.0001° is 11 m.

### 10.2 The `session` tag

Set in `agent.yaml`:

| Value | Effect |
|---|---|
| `auto` | `<UTC timestamp>-<4 random chars>`, generated at agent start |
| any string | Pinned by hand — `enduro-run-3` |
| `off` | Tag omitted entirely |

A session is **one agent process**, so a systemd restart begins a new one. The random suffix exists
because a Pi without the DS3231 (7.7.3) has no clock across a power cut: an agent that starts before chrony syncs stamps a wrong — and therefore
possibly *colliding* — timestamp.

### 10.3 How much data this is

Measured with the example DBC at the configured rates:

| | |
|---|---|
| Samples/s | 161 |
| Field-points/s | 686 |
| Bytes per sample | 86 |
| Wire rate | 13.5 KiB/s |
| Per hour of running | ~50 MB on the wire, ~7 MB stored in InfluxDB |
| Series per car per session | 36 |

> **A caveat measured on 2026-08-31.** On the bench every message ran at ~75% of its configured
> cap, *including the 1 Hz ones* — 119 samples/s against 161. Uniform across fast and slow channels
> is the signature of the forger's loop missing its schedule on a Pi 3B+, not of agent decimation,
> which would clip the fast channels and leave the slow ones at 100%. So treat the numbers above as
> a **floor** for planning until real ECU frame rates replace the forger.

### 10.4 Two buckets

| Bucket | Retention | Contents |
|---|---|---|
| `telemetry` | **30 days** | Every sample the car ships |
| `telemetry_1s` | **forever** | 1 Hz mean/min/max |

Raw data expires for **query speed, not disk** — it is only ~7 MB per hour. Raw answers "what
happened in that corner" and you need it for weeks. The 1 Hz aggregates answer "is the CVT running
hotter than last season" and you need those forever. Keeping raw forever buys almost nothing and
costs you every query that spans a season.

The aggregate is encoded in the **field name** (`rpm_mean`, `rpm_min`, `rpm_max`), not in a tag,
because `_field` is already part of the series key — so `to()` writes it with no regrouping, and
`rpm_mean` reads better in Grafana than `rpm` filtered by an aggregate tag.

### 10.5 The downsampling task, and the two traps in it

`server/influx/tasks/downsample-1s.flux`, registered by `provision.sh`. Two decisions in it are not
obvious and both are load-bearing:

**It looks back six hours, not one interval.** The obvious task reads `range(start: -task.every)`.
That is wrong here. Design rule 2 means the car replays spooled data **at the original timestamps**,
so those points land in a window that has already passed — and a task reading only the last interval
silently never aggregates them. Running hourly but re-reading six hours makes it correct;
`to()` overwrites a point with the same measurement, tags, field and timestamp, so reprocessing is
idempotent rather than duplicative. Each point is written ~6 times over its life, which at these
rates is nothing.

**With a PC server that is off overnight, six hours may not be enough.** A car that spools a full
Saturday and backfills on Sunday evening lands data far outside any six-hour window. For those, run
`server/influx/backfill.sh --pc <range>` once after a big backfill.

**It filters by value type.** A DBC enum signal publishes a *string*, and `mean()` on a string
column fails **the whole task**, not just that series. `types.isType` keeps one enum in the DBC from
silently stopping all downsampling. The `link` measurement — the car's online/offline flag — is a
string too, so this filter is now exercised by real data on every run.

### 10.6 Getting data back out

This is how the dynamics subteam should work, rather than screenshotting Grafana:

```python
from influxdb_client import InfluxDBClient
import pandas as pd

c = InfluxDBClient(url="http://baja-server:8086", token=READ_TOKEN, org="polibaja")
df = c.query_api().query_data_frame('''
  from(bucket:"telemetry")
    |> range(start:2026-08-31T14:00:00Z, stop:2026-08-31T15:00:00Z)
    |> filter(fn:(r) => r.car == "car1" and r._measurement == "IMU_ACCEL")
    |> pivot(rowKey:["_time"], columnKey:["_field"], valueColumn:"_value")
''')
```

Hand each subteam the **`baja-readonly`** token `provision.sh` printed — scoped to reading the two
buckets, and safe to share. Never hand out `INFLUX_TOKEN` from `.env`; that is the admin credential.
Grafana also exports any panel to CSV, which is the right answer for a one-off.

**Gate ✅** — you can explain why `rpm` must never be a tag, and why the downsample task looks back
six hours.

### 10.7 The DBC files — v0.3 for the car, v0.2 for the bench

Two DBCs live in `car/`, because the car and the bench no longer speak the same frames.

| File | Version | Who sends it | IDs |
|---|---|---|---|
| `baja.dbc` | **v0.3**, 2026-10-12 | the car's **rear module** (defined by Rodrigo Tibana Massau) | 0–4 |
| `baja_bench.dbc` | v0.2, 2026-09-08 | the two STM32 bench nodes, `can_forge.py` | 256–274 |

`agent.yaml` (the car) loads `baja.dbc`; `agent.local.yaml` (the bench) loads `baja_bench.dbc`.
`can_forge.py` and the firmware self-check default to the bench file.

**v0.3 — what the rear module sends.** Five messages, DLC 8, one IEEE-754 **float32, little-endian, in
bytes 0–3**; bytes 4–7 are unused.

| ID | Message | Signal | Range |
|---|---|---|---|
| 0 | `ENGINE_STATUS` | `rpm` | 0–8000 |
| 1 | `WHEEL_SPEED` | `speed_kmh` | 0–150 |
| 2 | `BRAKE_PRESSURE` | `front_bar` | 0–150 |
| 3 | `BRAKE_PRESSURE_REAR` | `rear_bar` | 0–150 |
| 4 | `FUEL_LEVEL` | `fuel_pct` | 0–100 |

**What changed against v0.2, and what that does downstream.** The measurement name is the message name
(Part 10.1), so splitting a message moves its signals to a new measurement:

- `rear_bar` is now in `BRAKE_PRESSURE_REAR`, and `fuel_pct` in `FUEL_LEVEL` (it was in `ENGINE_STATUS`).
  The *Brake pressure*, *Fuel level* and *Last braking* panels read **both** the old and the new
  measurement, so they work on either file's data (checked against the bench's v0.2 data and against
  synthetic v0.3 frames). *Last braking* aligns the two pressures on 50 ms windows and carries the last
  value across an empty window, because the two frames arrive on different phases.
- `IMU_ACCEL`, `IMU_GYRO`, `BATTERY` and `DIAGNOSTICS` are **not in v0.3**. If no module sends them, the
  battery panel is empty, which is correct, not a fault (the two IMU panels left the dashboard in 9.9). If another module does send them,
  they need IDs of their own in `baja.dbc`.
- Values are `float32`, not scaled 16-bit integers. The agent publishes every numeric signal as a float
  anyway, so no InfluxDB field changes type.
- `rates:` in `agent.yaml` names the five v0.3 messages (`FUEL_LEVEL` 1 Hz, the rest 20 Hz). A message not
  listed publishes at `default_rate_hz`.

**Two traps.**

1. **A frame shorter than 8 bytes does not decode.** The DBC says 8; a module that sends DLC 4 produces
   frames cantools rejects with `DecodeError`. That error is **not** a `ValueError`, and until 2026-10-12
   the agent only caught `ValueError` — so one short frame **ended the CAN reader thread**: the agent kept
   logging "agent up" and published no CAN at all. Fixed: the frame is dropped and the agent logs one
   warning per ID (`frame 0x… (n bytes) does not decode … check the DLC`). `agent_selfcheck.py` now mixes
   a short and an empty frame into the stream and fails if the thread dies. If the module cannot send 8
   bytes, change the lengths in `baja.dbc`, not the agent.
2. **IDs 0–4 are the highest priorities on a CAN bus**, and the agent decodes by ID alone. Any other node
   on the car's bus that uses 0–4 would be read as these signals. Listen-only means the module can never
   disturb the bus, not that it can tell nodes apart.

**Trying v0.3 on the bench.** The STM32 nodes still send v0.2. To exercise v0.3 end to end without
hardware: `python3 tools/can_forge.py --dbc baja.dbc --channel vcan0` (it forges all five messages), and
an agent config with `dbc: baja.dbc` and v0.3's `rates:`. The nodes need their firmware changed before
they can send these IDs.

**Gate ✅** — `tools/agent_selfcheck.py` passes against `baja.dbc` (it builds a frame for every message
in the file it is given), `firmware/host/frames_selfcheck.py` passes against `baja_bench.dbc`, and a
forged frame of each v0.3 message decodes to the value sent. **Not run:** the real rear module on a real
bus. Open questions for it are in Part 19.


---

## Part 11 — The telemetry agent

### 11.1 What it does

```
  SocketCAN ──► reader thread ──► sample queue ──► batcher thread ──┐
  (listen-only)   per-ID decimation                                 │
                  cantools decode                                   ▼
                                                          ┌──────────────────┐
  candump -l ──► raw log (ground truth, always)            │  publisher       │
                                                          │  connected? ─yes─┼─► MQTT
                                                          │             └─no─┼─► gzip spool
  mmcli ──────► signal-quality poller ──────────────────►  └────────┬─────────┘
                                                                    │ on reconnect
                                                          drainer ──┘ replays spool
```

Five principles are baked in:

1. **Local disk is the source of truth.** A dropped link never loses data.
2. **Batch at 5 Hz, not per frame.** MQTT per-message overhead would otherwise dominate the payload.
3. **The payload is line protocol.** Zero glue code on the server.
4. **Backpressure drops the cheap channels first.** Config, not scattered `if` statements.
5. **Explicit timestamps** mean backfilled data lands where it was captured, not where it arrived.

Verified end to end against a virtual bus and a live broker:

| Behaviour | Result |
|---|---|
| Rate decimation — 1170 frames at ~100 Hz per message | Published at 19.5 / 48.5 / 1.0 Hz against configured 20 / 50 / 1 — a **4.2× bandwidth reduction**, raw log still complete |
| Line protocol validity | 0 malformed records out of 277 |
| Store-and-forward — broker killed, 5 s injected | 99 records buffered across 25 gzipped spool files |
| Backfill on reconnect | All 99 replayed at their **original timestamps**, spool emptied |

### 11.2 Topics

| Topic | Payload | Consumed by |
|---|---|---|
| `baja/<car>/telemetry` | Line protocol, the decoded signals | Telegraf, Streamlit |
| `baja/<car>/status` | Line protocol, `health` measurement every 10 s | Telegraf, Streamlit |
| `baja/<car>/lwt` | **The bare strings `online` / `offline`**, retained | Telegraf (as `link`) |
| `baja/<car>/cmd` | reserved; nothing publishes here yet | the car (read-only) |

> **Why `lwt` is separate, and why it matters.** Until 2026-08-31 the last-will lived on
> `.../status` alongside the health records. Telegraf allows exactly **one parser per input**, so
> every birth and death message produced
> `metric parse error: expected tag at 1:7: "online"` — and because the LWT is *retained*, that
> error replayed on every Telegraf reconnect. The Streamlit dashboard had always swallowed it
> silently, which is why nobody noticed for months. Splitting the topic fixed it and added a
> `link` measurement, so "was the car connected at 14:32" is now a query instead of an inference
> from a gap.

### 11.3 Install on the Pi

```bash
# on the Pi
cd ~/Telemetria/car
sudo ./install.sh            # car module
sudo ./install.sh --bench    # bench: also brings vcan0 back after a reboot
```

If the Pi gets its files by WinSCP rather than `git clone` — which is how this project actually
works day to day — `docs/INIT.md` §C3 has the three transfer settings that decide whether the
scripts arrive runnable. `install.sh` checks for a partial copy before it does anything.

That installs the packages, the agent, the four scripts and the six units, and then **enables**
`can0`, `baja-agent`, `baja-modem` and `link-watchdog.timer` so the Pi comes up ready on its own —
Part 11.6. It enables rather than starts them, because on a fresh install `/etc/baja-agent.yaml`
still holds the template password and starting the agent against it only fills the journal with
`Not authorized`.

By hand, if you want to see what it does:

```bash
sudo mkdir -p /opt/baja
sudo cp car/baja_agent.py car/baja.dbc /opt/baja/
sudo cp car/config/agent.yaml /etc/baja-agent.yaml
sudo cp car/config/*.service car/config/*.timer /etc/systemd/system/
sudo cp car/config/link-watchdog.sh car/config/modem-boot.sh /opt/baja/
sudo cp car/tools/modem_setup.sh car/tools/boot_check.sh /opt/baja/
sudo cp car/config/clock-save.sh /opt/baja/                  # keeps the boot clock close (Part 7.7)
sudo chmod +x /opt/baja/*.sh && sudo sed -i 's/\r$//' /opt/baja/*.sh
sudo systemctl daemon-reload
sudo systemctl enable --now can0.service baja-agent.service baja-modem.service link-watchdog.timer
sudo systemctl enable --now baja-clock-save.timer baja-clock-save-shutdown.service
```

Run the installer as **`sudo bash install.sh`** when the files came from Windows: `sudo ./install.sh`
fails with *no such file or directory* when the shebang carries a CR, and the script itself cannot
strip the CR from its own first line.

The `sed` is not decoration: copying this repo from Windows leaves CRLF line endings, and a CR at
the end of a shebang makes the kernel report *no such file or directory* for `/bin/bash`, which
plainly exists. `install.sh` copies through `sed` for exactly this reason.

### 11.4 Configure it

Edit `/etc/baja-agent.yaml`. The parts you will touch:

```yaml
car_id: car1
session: auto

can:
  interface: can0            # vcan0 on the bench
  dbc: /opt/baja/baja.dbc
  rates:
    IMU_ACCEL: 25            # every number here is a bandwidth decision
    ...

mqtt:
  host: baja-server          # the Tailscale name (any MagicDNS name or 100.x works -- Part 8.4)
  port: 1883
  username: car1
  password_file: /etc/baja-agent.secret   # NOT the password itself - see below
  topic_prefix: baja

spool:
  dir: /data/spool
  max_bytes: 1073741824      # 1 GB ~= 20 hours of running

archive:                     # optional, on by default: a copy of everything published (Part 11.7)
  dir: /data/sessions
  max_bytes: 4294967296      # 4 GB; the oldest OTHER sessions go first
```

#### The password does not go in that file

`config/agent.yaml` and `config/agent.local.yaml` are **tracked by git and pushed to a public
org**. A password typed into either one works immediately and then sits there waiting to be
committed, and a pushed secret is spent no matter what you do to the file afterwards. So the agent
reads it from somewhere else. Three options, most specific first:

| Key | Value | Use it for |
|---|---|---|
| `password_file` | a path, e.g. `/etc/baja-agent.secret` | **the default, and what the Pi should use** — outside the repo, survives `git pull`, `chmod 600` keeps it off other accounts |
| `password_env` | an environment variable name | a one-off run: `MQTT_CAR1_PASSWORD=… python3 baja_agent.py …` |
| `password` | the literal password | a throwaway anonymous broker only |

Set the file up once on the Pi. Read the value on the **PC** first — from the repo root in Git
Bash, so nothing is retyped:

```bash
grep '^MQTT_CAR1_PASSWORD=' server/pc/.env | cut -d= -f2-
```

Then on the **Pi** (`-s` keeps it off the screen, and `printf` rather than `echo` so no trailing
newline ends up in the password):

```bash
read -rsp 'paste MQTT_CAR1_PASSWORD: ' PW && echo
printf '%s' "$PW" | sudo tee /etc/baja-agent.secret >/dev/null
sudo chown root:$(id -gn) /etc/baja-agent.secret
sudo chmod 640 /etc/baja-agent.secret && unset PW
```

**640, not 600.** `baja-agent.service` has no `User=`, so as a service the agent runs as **root**
and a 0600 root-owned secret is fine. On the bench you run it as yourself — and then the same file
is unreadable, which is a `Permission denied` that only ever appears in the one workflow the manual
tells you to use. Giving your login group read access fixes both. Do **not** reach for `sudo
python3 baja_agent.py` instead: a bench agent under sudo writes a root-owned `/data/spool` that the
packaged agent then cannot use, and you find out days later.

**A missing or empty secret file does not stop the agent.** It logs the reason, connects with no
password, gets refused, and spools — design rule 2. A credentials mistake must cost the link, never
the session's data. What you will see in the journal is:

```
ERROR   mqtt.password_file: /etc/baja-agent.secret exists but this user (pi) may not read it -- connecting with NO password
ERROR     fix:  sudo chown root:$(id -gn) /etc/baja-agent.secret && sudo chmod 640 /etc/baja-agent.secret
ERROR   MQTT connect failed: Not authorized
ERROR     the broker refused the CREDENTIALS, not the network: user='car1', password from password_file /etc/baja-agent.secret (PERMISSION DENIED)
```

The extra lines are the whole point: `Not authorized` on its own cannot tell a wrong password from
no password at all, and those have completely different fixes. The tag after the path says which:

| `password from …` | What is actually wrong |
|---|---|
| `password_file <path>` | the file was read fine — the password itself is wrong, or the ACL is |
| `… (PERMISSION DENIED)` | 600 root-owned secret, agent running as you. `chown`/`chmod` as above |
| `… (UNREADABLE)` / `… (EMPTY)` | the secret file is missing, mistyped or blank |
| `password_env $X (UNSET)` | the variable is not in the agent's environment — systemd does not inherit your shell |
| `none - no password configured` | `username` / `password_file` are commented out |

There is deliberately **no `ca_cert` line**. See Part 8.

**Size the spool for the longest the server might be off.** At 13.5 KiB/s, 512 MB is ~10 hours and
1 GB is ~20. When it fills, the **oldest** batches are dropped first, so you lose the start of a
session rather than the end.

### 11.5 Check it is actually alive

The agent logs `agent up` and `MQTT connected` **before** the reader thread touches a frame, so a
dead reader looks exactly like a healthy agent that happens to publish nothing. Two seconds settles
it, with no vcan, no broker and no root:

```bash
# on the Pi
cd ~/Telemetria/car
python3 tools/agent_selfcheck.py
```

> That check exists because of a real bug. Python 3.13 (Raspberry Pi OS Trixie) added an instance
> attribute `self._handle` to `threading.Thread`, which shadowed the reader's own `_handle()`
> method and produced `TypeError: '_thread._ThreadHandle' object is not callable` inside the
> thread. Renamed to `_on_frame()`. **On this project, "starts cleanly but publishes nothing" is a
> reader-thread question first.**

**Gate ✅** — `agent_selfcheck.py` passes, and `mosquitto_sub -h baja-server -u pit -P ... -t
'baja/#' -v` on the PC shows line protocol arriving.

### 11.6 Coming up unattended — no SSH in the car

In the car the Pi is switched on by a battery isolator and nothing else. Nobody opens a laptop on
the grid, and at a rural track there is no Wi-Fi to SSH over anyway. So **everything the module
needs must happen between power-on and the first frame, with no human in the loop.**

Five things have to start. Four of them are ordinary systemd units; the fifth is the one that
catches people out.

| What | Unit | How it survives a reboot |
|---|---|---|
| `can0`, listen-only | `can0.service` | `BindsTo=` the interface device, so it also survives a hot replug |
| The agent | `baja-agent.service` | `Restart=always`, and `StartLimitIntervalSec=0` so systemd never stops retrying |
| The 4G link | `baja-modem.service` → `/opt/baja/modem-boot.sh` | pulses PWRKEY, then lets NetworkManager autoconnect |
| Link recovery | `link-watchdog.timer` | `OnBootSec=120`, then every 60 s |
| `vcan0` (bench only) | `vcan0.service` | `--bench` enables it; harmless on a car Pi |

**The modem is the one that does not start itself.** The PWR jumper on the HAT (B) is on **D6**, so
PWRKEY sits under BCM 6 and `link-watchdog.sh` can power-cycle a wedged module — which is worth
having, and the price is that the module does *not* power on when the Pi does. It waits for a
PWRKEY pulse that used to be typed over SSH. On a cold boot in the car there is nobody to type it,
so the module never enumerates, NetworkManager has no device to autoconnect, and you run a whole
session spooling to disk with a perfectly healthy radio that was simply never switched on. That
failure looks exactly like no coverage.

`modem-boot.sh` closes that. It waits 25 s for the module to appear on USB — long enough for a warm
reboot, where the module stayed powered — and only pulses PWRKEY if it is still absent. The order
matters: the pulse *toggles*, so pulsing a module that is already on would switch it off. Then it
starts ModemManager, runs `modem_setup.sh` once if there is no `4g` connection yet (first boot after
install) or the module came up in the wrong USB composition, dials, and logs a one-line verdict.

**It never fails the boot.** Every path exits 0. Design rule 2 says local disk is the source of
truth and the network is best-effort; a car with no link is still a car that is recording, and
`link-watchdog.timer` escalates from 120 s onward on its own — bounce the connection at 5 failures,
power-cycle the modem at 10, reboot the Pi at 15.

**Nothing waits for the link, and nothing waits for the clock.** It is tempting to order the agent
`After=baja-modem.service` or `After=time-sync.target`. Do not. Either one delays the agent by up to
a minute or three, and the agent is what captures CAN frames — frames that are gone forever if
nothing is listening. A late link costs nothing, because the spool backfills at the original
timestamps. A late clock is **not** free, though — the first ~60 s of samples after a boot are
stamped with the Pi's stale clock on a board without the DS3231, and the random suffix on `session: auto` only stops sessions
colliding, it does not fix the time. What bounds that error is `clock-save` (Part 7.7.2), and what
removes it is an RTC (7.7.3). Waiting for the clock instead was measured as a worse trade (7.7.4).
Capture first, publish when you can.

#### After a reboot, one command

```bash
sudo /opt/baja/boot_check.sh
```

It checks the four units are `enabled` *and* active — an `enabled` unit that is not running and a
running unit that was never enabled fail differently on the next boot, and only one of them is
visible in `systemctl status` — then `can0` up and still listen-only, the modem on USB with an IPv4,
`tailscaled`, `baja-server:1883` over TCP (never ICMP: Windows blocks it, Part 8.4), the clock
(synchronised, and the `clock-save` timer running — warn only), the GPS *source* (not the antenna),
and the agent's last three journal lines. It exits non-zero if anything is down, so it works over
SSH as a one-liner from the paddock:

```bash
ssh pi@baja-pi3 sudo /opt/baja/boot_check.sh
```

When the link is the thing that did not come up, `journalctl -t baja-modem -b` is the whole story —
`modem-boot.sh` logs each decision it made and why.

#### Turning autostart off, and back on

There are days you do not want it: flashing the ECU with the ignition on, a bench session where you
run the agent by hand against `agent.local.yaml` and do not want the packaged one competing for
`/data/spool`, or debugging the modem without `link-watchdog` power-cycling it underneath you.

```bash
sudo /opt/baja/autostart.sh          # what happens at the next boot, and what is running now
sudo /opt/baja/autostart.sh off      # stop starting at boot
sudo /opt/baja/autostart.sh on       # start at boot again
```

It exists because **there are two independent questions here and everyone mixes them up.**

| | at the next boot | right now |
|---|---|---|
| turn on | `autostart.sh on` | `autostart.sh start` |
| turn off | `autostart.sh off` | `autostart.sh stop` |

`systemctl disable` answers the first and does nothing to a running service; `systemctl stop`
answers the second and is undone by the next reboot. Getting the wrong one is how *"I turned it
off"* becomes a Pi that starts publishing again in the pit lane, and how *"I turned it on"* becomes
a car that records nothing all session. `autostart.sh` prints both states every time it runs, so
you can see which one you actually changed; `--now` does both at once.

It covers all four car units together, and picks up `vcan0.service` as well on a bench Pi that has
it enabled — `off` there means off, not off-except-the-one-you-forgot. Turning it off is safe and
reversible; forgetting to turn it back on is the expensive half, so `status` says so in red and
`boot_check.sh` exits non-zero with the single line `AUTOSTART IS OFF` rather than four unrelated
unit failures.

**Gate ✅** — pull the power, put it back, wait two minutes, touch nothing, and `boot_check.sh`
prints `BOOT OK` with data arriving in Grafana. Do it three times.

*Run on the Zero 2 W bench, 2026-10-11:* three power cuts, then a fourth with Wi-Fi switched off, each
`BOOT OK` — agent connected to the broker **51–52 s** after power-on, GNSS fix 29–36 s after the
agent started, `can0` TX 0, no disk errors afterwards, no throttling. Full table in Part 20.5. What
that gate does *not* cover is listed in Part 20.7.

**`boot_check.sh` once reported a FAIL on a correct `can0`** — "`can0` is NOT listen-only" — on
Trixie. It was looking for the text `listen-only on`, which older iproute2 prints; iproute2 6.x
prints `can <LISTEN-ONLY> state …` instead. Fixed to accept both (2026-10-11). If you ever see that
line again, do not trust it or dismiss it: `ip -j -details link show can0` and read `ctrlmode`
(`['LISTEN-ONLY']` is right, and TX packets must be 0).

### 11.7 The session archive — a copy of everything sent, on the SD card

**The gap this closes.** Design rule 2 says the local disk is the source of truth. It was only true
while the link was *down*: the spool holds what could not be sent and **deletes each batch the moment
it is published**, so with the link up nothing stayed on the card at all. Anyone who lost the
database, or the server for a day, had no second copy of a session that went out cleanly. The
archive is that second copy: **every payload the agent publishes, link up or not, kept on the SD
card for the whole session**.

**What it holds — and what it does not.** The payloads exactly as they were published: InfluxDB
line protocol, the CAN and GPS lines and the `health` lines interleaved, in the order the agent
produced them. That is the **decimated** stream at the `rates:` table's rates — the same thing the
server got, not full-rate CAN. (Full-rate CAN is not recorded anywhere; Part 19.) Because it is line
protocol, a session can be loaded straight back into InfluxDB.

```
/data/sessions/<session>/            one directory per session = one agent run
    manifest.json                    what this is, and whether it ended cleanly
    seg-000001.lp.gz  seg-000002.lp.gz ...    sealed segments, gzip, in order
    seg-000003.lp                    the segment being written now (plain text)
```

The tap is a single line in `Publisher.send`, which every payload passes through — so a spool replay
is *not* archived twice. A **segment** is sealed (fsynced, gzipped) every `segment_s` = 10 minutes or
at 32 MB, whichever comes first, and a new one is opened.

**Surviving a power cut.** The open segment is plain text on purpose: whatever reached the card is
readable, and a cut costs the last `fsync_s` = 1 second plus at most one torn line, which
`session_export.py` drops and counts. Sealed segments are written to a temp file and renamed, so
they are either complete or absent. `manifest.json` says `clean_shutdown: false` from the first second
and flips to `true` only on an orderly stop, so a session that was cut short says so. On the next
start the agent finds the old session's leftover plain segment, seals it, and writes
`recovered_after_unclean_stop: true` into its manifest.

**It cannot hurt the agent** — the same rule as the GPS. Writing happens in its own thread behind a
bounded queue. A slow card makes the archive *drop and count* batches; a dead one switches it off; a
bad `archive:` block costs the backup, never the live stream. `Publisher.send` never waits for it.
The counters ride the `health` record:

| `health` field | Meaning | Worry when |
|---|---|---|
| `archive_lines`, `archive_bytes` | lines and bytes written this session | they stop climbing |
| `archive_segments` | segments so far | — |
| `archive_dropped` | batches the card did not take | above 0 |
| `archive_errors` | write / fsync / rename errors | above 0 |

`boot_check.sh` adds a warn-only *session archive* stage: a plain segment written in the last 2
minutes. It never fails a boot (rule 4's reasoning, applied to the backup).

**Configuration** — the `archive:` block of `/etc/baja-agent.yaml`, which is optional: leave it out and
these are the values. An existing Pi needs only the new `baja_agent.py` (`sudo bash install.sh`, then
`sudo systemctl restart baja-agent`); `/etc/baja-agent.yaml` is never overwritten.

| Key | Default | |
|---|---|---|
| `enabled` | `true` | `false` turns it off entirely |
| `dir` | `/data/sessions` | on the writable `/data`, like the spool |
| `segment_s`, `segment_max_bytes` | `600`, 32 MB | when a segment is sealed |
| `max_bytes` | 4 GB | cap on the whole archive |
| `min_free_mb` | `500` | and the free space `/data` must keep |
| `fsync_s` | `1` | the most a power cut costs, besides one torn line. Was 5 until December 2026; three cuts with 1 cost 0.19–0.3 s ([VALIDATION TST-308](VALIDATION.md#tst-308--power-cut-without-shutdown)) |
| `compress` | `true` | gzip sealed segments (`compress_level` 5) |
| `queue_size` | `5000` | batches buffered between the agent and the writer thread |

**Retention.** When the archive passes `max_bytes` or `/data` falls under `min_free_mb`, the oldest
*closed* segments of **other** sessions are deleted first, whole, one at a time, until it fits — an
emptied session directory goes with them. **The live session is never touched**: a backup that can
fill the card and take the recording down with it is worse than none. Order is by the session's start
time in its manifest, not by directory time (which changes whenever a file is deleted).

**What it costs.** Measured on the Zero 2 W with the real CAN bus (the two STM32 nodes) at the
bench's rates: **about 11 KB/s of text — roughly 39 MB/hour** before compression, ~100 bytes a line,
~95 points a second. Gzip of the sealed segments: **6.6× smaller** — a 10-minute segment of 6.50 MB (58 522 lines) became 0.98 MB, so **about 6 MB an hour on disk**, with no dropped batch and no error during the compression. The agent went from 36–37 MB to 38 MB
resident and its CPU stayed at 15–17 % of one core — the same as without it, within noise. A 4 GB cap
holds roughly 690 hours of continuous running (about 29 days) at that rate.

**Reading it back.** `tools/session_export.py` (stdlib only; installed as `/opt/baja/session_export.py`,
and it runs on the PC after an `rsync`):

```bash
python3 session_export.py list                    # one line per session: start, duration, lines, size, clean?
python3 session_export.py verify latest           # intact? exit 1 on a malformed line, a gap, a damaged gzip
python3 session_export.py export latest -o run.lp # ONE file; a .gz suffix compresses it
```

`<session>` is its directory name, an unambiguous prefix of it, or `latest`. `list` marks `*` a session
whose last segment is still open (being written, or left by a power cut). `verify` warns when the
agent did not stop cleanly, when the clock was not synchronised at the start (`ntp_synced_at_start`,
`uptime_s_at_start` in the manifest: the first ~60 s of that session may be early by the car's
off-time, Part 7.7), and when the agent reported dropped batches. `export` writes the lines in order
under a short `#` comment header (valid line protocol) and a closing `# end:` line with the counts, and
**never passes a malformed or torn line on** — InfluxDB rejects a whole write over one.

**Restoring it into InfluxDB.** The exported file is what `influx write` takes; timestamps are the
capture times, so the data lands where it belongs on the graph:

```bash
influx write --bucket telemetry --precision ns --file run.lp --token "$INFLUX_TOKEN"
```

By InfluxDB's rules a point with the same measurement, tags and timestamp *replaces* the existing
one, so re-loading a session that the server already has changes nothing (this was not tested here;
a temporary bucket is the safe way to try). The hourly downsample task only looks back six hours, so
data older than that needs `server/influx/backfill.sh --pc <range>` afterwards (Part 10.5).

**Proven on the Zero 2 W bench, 2026-10-11:**

- `tools/archive_selfcheck.py` (PC and Pi, ~10 s, no hardware): every line read back in order and
  byte for byte; rotation and gzip; a stuck writer cannot block `put()` (2000 calls in under 0.25 s)
  and the loss is counted; a dead directory switches the archive off without raising; a write error
  is counted and the next batches are written after it; a torn last line is dropped on export and the
  next start seals the leftover segment and says so; retention removes the oldest other session whole
  and never the live one; `Publisher.send` archives every payload exactly once, link up or down;
  `verify` fails on a malformed line and on a truncated gzip; `export` drops them.
  It found two bugs in the first version, both fixed: a backlog could overshoot a segment's size cap
  by the whole backlog, and retention ordered sessions by directory time, which deleting a file
  changes.
- On the Pi, with the real bus: a live session exported while it was still being written (22 150
  lines), loaded into a throw-away InfluxDB bucket, gave **exactly** the per-measurement counts of the
  file — and over the same time window **the server's own copy, received over MQTT, matched the card
  to the last point, a difference of 0 in all eight measurements**.
- The archive counters arrive in InfluxDB in the `health` record.
- **A real power cut**, on the writable root, with **no `sync` beforehand**, 12 minutes into a session
  with the agent on the real bus (two segments, one sealed, one open). The next boot sealed the leftover
  segment and wrote `recovered_after_unclean_stop: true`; `clean_shutdown` stayed `false`; `verify` said
  `OK` with the two expected warnings and **no malformed or torn line**. The card ended at 18:07:47.7
  and the server's own copy at 18:07:51.9: **the cut cost 4.2 s** of the tail (~70–92 points a channel
  of ~12 600–16 600), inside the `fsync_s` = 5 s it was then set to (the default is now 1 s; see
  [VALIDATION TST-308](VALIDATION.md#tst-308--power-cut-without-shutdown)). **Up to the card's last point, the
  card and the server agreed exactly in all eight measurements (difference 0)** — no gap in the middle.
  The new session started on the next boot and `boot_check.sh`'s archive stage was `ok`. One cut is one
  sample: this one happened to land between two writes, so no torn line was produced; that case is
  covered by `archive_selfcheck.py` but not yet seen on a card.

**Not proven yet:** a cut that leaves a torn line on a real card, a full card, a read-only root with a
separate `/data`, and anything longer than a few minutes (Part 19).

---

## Part 12 — The bench: forging CAN data with no car

This is how you develop, and how a new team member gets productive in an evening. Forged CAN frames
on the Pi feed the **real** agent, which publishes to the **real** server stack. Nothing is
simulated except the frames themselves.

> The bench needs a smaller package set than Part 4.3 installs — no `modemmanager`, no `ffmpeg`. If
> you set a Pi up for the bench and later move to Part 6, install the rest then, or `mmcli` will be
> missing and the modem diagnostic will report `modem state: unknown` as though the radio were at
> fault.

### 12.1 Two ways to run it

| Setup | Broker | Dashboard | When |
|---|---|---|---|
| **Full stack** | `server/pc` (or `server/dev`) | Grafana | Anything involving the database, retention or the downsample task |
| **Light** | `server/dev/docker-compose.mqtt.yml` — one container | Streamlit | Quick iteration on the agent, the DBC or the rates table |

The light bench exists because four containers were being run to draw six charts. `dashboard/app.py`
subscribes to MQTT, parses the same line protocol itself (`dashboard/lineproto.py`, ~120 lines, no
dependencies) and keeps a rolling window in RAM. What it gives up: no query engine, no history
beyond the session CSVs, one buffer per browser tab.

### 12.2 Forge frames

```bash
# on the Pi — vcan0 must exist, see Part 5.1
cd ~/Telemetria/car
python3 tools/can_forge.py --channel vcan0
```

In another window, watch the raw bus and decode against the DBC:

```bash
candump -tz vcan0
python3 -m can.viewer -c vcan0 -i socketcan -d ~/Telemetria/car/baja.dbc
```

You want named signals — `rpm`, `speed_kmh`, `accel_x`, `gyro_z` — moving like a car. For a quick check with no
vcan at all: `python3 tools/can_forge.py --bus virtual --print --duration 3`.

Useful flags: `--rate-scale 0.25` quarters every rate for a gentle long soak; `--duration 3600`
stops after an hour.

### 12.3 Run the agent against it

```bash
# on the Pi
cd ~/Telemetria/car
python3 baja_agent.py config/agent.local.yaml
```

`agent.local.yaml` is the bench config: `vcan0`, a relative DBC path, `/tmp/baja-spool`. Point its
`mqtt.host` at whichever broker you are running.

Watch the traffic from the PC:

```bash
docker compose -f pc/docker-compose.pc.yml exec mosquitto \
  mosquitto_sub -u pit -P '<MQTT_PIT_PASSWORD>' -t "baja/#" -v
```

> Double quotes around the topic, not single. `cmd.exe` does not treat `'` as a quote character at
> all, so `'baja/#'` arrives with the quote marks attached and mosquitto_sub rejects it. Double
> quotes are correct in `cmd`, PowerShell and bash alike — one of several reasons this document
> tells you to use Git Bash.

### 12.4 The Streamlit dashboard

```bash
cd dashboard
pip install -r requirements.txt
python test_lineproto.py && python test_collector.py     # both print ok
streamlit run app.py
```

Opens `http://localhost:8501`. Four tabs: **Live** (six panels), **Explore** (any measurement, any
signals — works with a DBC nobody has updated the code for), **Agent health** (`spool_files`,
`points_sent`, CPU temp), **Raw** (last row per measurement, as parsed).

It writes one CSV per measurement to `dashboard/logs/<timestamp>/` as rows arrive, flushed every
batch — append-only text on purpose, so it survives a Ctrl-C or a yanked power lead with every row
up to the last flush intact. That is design rule 5 applied to a data file. **Export session to
Parquet** in the sidebar when the run is over.

### 12.5 The two tests that justify the architecture

**Decimation is real, and lossless on disk:**

```bash
# on the Pi
timeout 10 candump vcan0 | grep ' 103 ' | wc -l          # ~1000 = IMU_ACCEL at 100 Hz on the bus
timeout 10 mosquitto_sub -h baja-server -u pit -P '...' -t baja/car1/telemetry \
  | grep -o 'IMU_ACCEL' | wc -l                           # ~250 = 25 Hz published
```

**Store-and-forward survives a dead link — and this is the one that matters most now**, because
with a PC server the "outage" is routine rather than exceptional:

```bash
docker compose -f pc/docker-compose.pc.yml stop mosquitto      # on the PC
watch -n1 'ls -1 /tmp/baja-spool | wc -l'                      # on the Pi: climbing
docker compose -f pc/docker-compose.pc.yml start mosquitto     # on the PC
```

`spool_files` climbs during the outage and returns to 0 within seconds of the broker returning. In
Grafana the backfilled points appear **at the timestamps they were captured**, filling the hole
backwards rather than piling up at the reconnect moment. If they pile up at reconnect instead,
something is wrong with the timestamp path and you should stop and fix it.

**Stopping the broker is the easy outage — it does not test a dying radio.** `docker compose stop`
closes the TCP connection, so the agent knows at once and spools from the first batch. A 4G link
that fades (antenna off, tunnel, dead zone) closes nothing: the socket stays "open", `publish()`
keeps returning success because the batch reached the socket buffer, and paho only notices at the
MQTT keepalive — 30 s, which is ~45 s in practice. The live telemetry used to go out at **QoS 0**, so
every batch in that window was counted as sent and lost: on 2026-12-02 (TST-608, antennas pulled
for 5 min on the Zero 2 W) three windows of 42 s, 54 s and 45 s never reached InfluxDB, 8 478 of
25 351 points. They were on the card (the session archive, 11.7) — design rule 2 held for the disk,
not for the backfill. **The live batches now go out at QoS 1:** paho keeps each one until the
broker's PUBACK and, because the client uses `clean_session=False`, resends the unacknowledged ones
when it reconnects. The cost is one 4-byte PUBACK per batch (5 per second). Two limits remain:

| Limit | What happens | Bound |
|---|---|---|
| paho's in-memory queue | `max_queued_messages_set(1000)`; past it `publish()` fails and the batch goes to the spool | ~1000 batches ≈ 200 s at 5 batches/s, ~1–2 MB at bench rates |
| The agent dies or the Pi reboots with batches in that queue | They are gone from the link path; they are still in the session archive | Reload them with `tools/session_export.py` (11.7) |

So to prove store-and-forward against the failure the car will actually see, **pull the LTE
antennas** (Wi-Fi off) for a few minutes instead of stopping the broker, then compare the session
archive with InfluxDB for that window, point by point on `(measurement, seq)`.

> One honest caveat on the Streamlit path: it is a *live* buffer, so it cannot redraw a hole that
> predates its own window the way Grafana can against InfluxDB. The proof that nothing was lost is
> the session CSV row count and `spool_files` returning to 0.

**Gate ✅** — moving traces in Grafana sourced from forged frames, and an outage that backfills at
the original timestamps.

### 12.6 Real frames from two STM32 nodes

Forged frames on `vcan0` prove everything *above* the interface. They cannot prove the interface
itself: transceivers, bit timing, termination, `can0`. Two STM32F103 "Blue Pill" boards with
MCP2551 transceivers close that gap on the bench. They send **every `baja_bench.dbc` (v0.2) message at
`can_forge.py`'s bus rates, carrying `can_forge.py`'s lap**, so every dashboard looks exactly as it
does on the forge — and anything that differs is the hardware.

| Node | PA0 | Sends | Bus rate |
|---|---|---|---|
| **A** — powertrain / chassis | open | `WHEEL_SPEED` · `ENGINE_STATUS` · `BRAKE_PRESSURE` · `BATTERY` · `DIAGNOSTICS` | 100 · 50 · 50 · 2 · 1 Hz |
| **B** — sensors | **jumper to GND** | `IMU_ACCEL` · `IMU_GYRO` | 100 · 100 Hz |

One binary for both boards; the jumper picks the role at boot. About 400 frames/s, ~10 % of a
500 kbit/s bus.

Node B **locks its lap clock to A's** from `DIAGNOSTICS`: A sends it at k·1000 + 17 ms of its own
clock, carrying `ecu_uptime_s` = k. Without that the IMU on B would run a lap out of phase with the
speed and brakes on A — the same agreement `can_forge.scene()` exists to provide.

| File | What it is |
|---|---|
| `car/firmware/Core/Src/baja_frames.c` + `.h` | the DBC packing and the lap, plain C, no HAL |
| `car/firmware/Core/Src/baja_node.c` + `.h` | CAN setup, schedule, role jumper, B's clock sync, LED, diagnostics |
| `car/firmware/host/frames_selfcheck.py` | proves both on a PC, no STM32 needed — 12.6.2 |

#### 12.6.1 Wiring

Per node. The Blue Pill's right-hand header, from the USB end, reads `3V3 · GND · 5V · PB9 · PB8`
— everything the transceiver needs, in five consecutive pins.

| Blue Pill | MCP2551 (DIP-8) | Notes |
|---|---|---|
| `GND` | 2 `VSS` | and the common ground rail |
| `5V` | 3 `VDD` | **live only while the board runs on its micro-USB** |
| `PB9` | 1 `TXD` | **plus 1 kΩ from PB9 to 5 V** — the firmware makes PB9 open-drain |
| `PB8` | 4 `RXD` | 5 V-tolerant input |
| — | 8 `Rs` → **GND** | high-speed mode; a floating `Rs` is flaky |
| — | 5 `Vref` | open |
| — | 7 `CANH` / 6 `CANL` | the bus rails |
| `PA0` | — | **node B only:** jumper to GND |

Plus 100 nF across MCP2551 pins 3–2, close to the chip.

**Why the pull-up.** The MCP2551's `TXD` needs V_IH ≥ 0.7 × V_DD = 3.5 V, above what a 3.3 V
push-pull pin gives, and a `TXD` that is not read high holds the **whole bus** dominant. PB9 in
open-drain with 1 kΩ to 5 V gives a true 5 V high; PB9 is 5 V-tolerant, so this is in spec. With a
3.3 V transceiver (SN65HVD230) fit no pull-up and set `BN_TX_OPEN_DRAIN 0` in `baja_node.h`.

**Power each board from its micro-USB.** From the ST-Link connect **SWDIO, SWCLK and GND only**. On
the ST-Link's 3.3 V the STM32 runs normally but the Blue Pill's `5V` pin is dead, so the MCP2551
has no supply: a healthy-looking node on a silent bus. Never ST-Link 3.3 V *and* USB together — it
back-drives the Blue Pill's regulator.

The bus, with the Pi as the third node (3.5):

```
  Pi + CAN HAT               node A              node B
  [HAT 120 Ω: DIP ON]        (no 120 Ω)          [120 Ω on the breadboard]
    H  ─────────────────────── CANH ─────────────── CANH
    L  ─────────────────────── CANL ─────────────── CANL
  GND (reserved header) ────── GND ──────────────── GND
```

Powered off, **CANH–CANL reads 60 Ω**. Twist H and L, keep the whole run under 30 cm.

#### 12.6.2 The CubeIDE project

Keep the CubeIDE **workspace outside OneDrive** (for example `C:\STM32\`): CubeIDE's index and file
locks and OneDrive's sync do not mix. The sources live in the repo; the project is disposable.

**File → New → STM32 Project → `STM32F103C8Tx` → STM32Cube.** To *"Initialize all peripherals with
their default Mode?"* answer **No** — Yes switches on USB, which shares its RAM with CAN on this
chip. Then, in the `.ioc`:

| Where | Field | Value |
|---|---|---|
| System Core → SYS | Debug | **Serial Wire** — otherwise the next flash locks you out of SWD |
| System Core → RCC | High Speed Clock (HSE) | **Crystal/Ceramic Resonator** |
| Pin PC13 | mode · output level · label | `GPIO_Output` · **High** (the LED is active low) · **`LED`** |
| Pins PB8 · PB9 | signal | **`CAN_RX` · `CAN_TX`** — PA11/PA12 must go back to grey |
| Connectivity → CAN | Prescaler · BS1 · BS2 · SJW | **4 · 15 Times · 2 Times · 1 Time** |
| | Automatic Bus-Off Management · Automatic Retransmission | **Enable · Enable** |
| | Operating Mode | **Normal** |
| | NVIC Settings | nothing ticked — the firmware polls |
| Clock Configuration | HSE 8 MHz → PLL Source HSE → ×9 → PLLCLK | SYSCLK 72 MHz, AHB /1, **APB1 /2 = 36 MHz**, APB2 /1 |

Then check the CAN tab's three read-only fields: Time Quantum **111.11 ns**, Time for one Bit
**2000 ns**, Baud Rate **500000 bit/s**. Anything else means the clock tree is wrong. PA0 is *not*
in the `.ioc`: `baja_node.c` configures it itself.

Already have a working `.ioc` from an earlier test? **File → New → STM32 Project from an Existing
STM32CubeMX Configuration File (.ioc)** gives freshly generated code with the same configuration,
and no old test code to clear out of `main.c`.

**Ctrl+S** generates the code. Copy four files from the repo into the project and press **F5** on
the project to refresh:

| From `car/firmware/` | To the CubeIDE project |
|---|---|
| `Core/Src/baja_frames.c`, `Core/Src/baja_node.c` | `Core/Src/` |
| `Core/Inc/baja_frames.h`, `Core/Inc/baja_node.h` | `Core/Inc/` |

Three insertions in `Core/Src/main.c`, each inside its `USER CODE` markers:

```c
/* USER CODE BEGIN Includes */
#include "baja_node.h"
/* USER CODE END Includes */
```

```c
  /* USER CODE BEGIN 2 */
  baja_node_init();
  /* USER CODE END 2 */
```

```c
  /* USER CODE BEGIN WHILE */
  while (1)
  {
    baja_node_poll();
    /* USER CODE END WHILE */

    /* USER CODE BEGIN 3 */
  }
  /* USER CODE END 3 */
```

In the last block only `baja_node_poll();` is new — `while (1) {` and the closing `}` are
generated. A second `while (1)`, or a deleted `}`, produces `expected declaration or statement at
end of input` with `'SystemClock_Config' defined but not used` below it: the compiler has nested
the rest of the file inside `main()`.

Project → Properties → C/C++ Build → Settings → MCU GCC Compiler → Optimization: **None (-O0)**,
so Live Expressions can read variables while the core runs. **Ctrl+B** to build.

Flash the **same ELF to both boards**: Run → Run As → STM32 C/C++ Application, move the ST-Link's
three wires to the other board, Run again. Then put the PA0–GND jumper on the board that is B.

**Before any hardware is involved**, the firmware can be proven on a machine with `gcc` — the Pi
has one (`sudo apt install -y gcc` if not), or any Linux/WSL:

```bash
pip3 install --break-system-packages cantools python-can     # once
python3 car/firmware/host/frames_selfcheck.py
```

It compiles `baja_frames.c` for the PC with the noise off and decodes every frame of a ten-minute
lap against `baja_bench.dbc` *and* against what `can_forge.py` would have forged at the same instant. Then
it runs `baja_node.c` itself on a stub HAL: both nodes' rates, never more than one frame per
millisecond (bxCAN has three mailboxes), `DIAGNOSTICS` timing, and B locking to A's clock with a
1.234 s boot offset, through the CAN filter the firmware configures. It ends with `ALL CHECKS
PASSED` or names the check. **Rerun it after any change to the DBC, the rates or the lap** — it is
the firmware's half of the signal-name cross-check.

#### 12.6.3 Bring-up ladder

| # | Check | Pass |
|---|---|---|
| 1 | Press reset on each board | A: **one** short flash. B: **two**. A *long* flash means the CAN peripheral is not in Normal mode |
| 2 | The LED after boot | **1 Hz** blink = healthy. B blinks **slowly (0.5 Hz)** until it has heard A's `DIAGNOSTICS`. **5 Hz** = error-warning or error-passive. **Solid** = bus-off |
| 3 | Live Expressions (ST-Link + **F11**) | `bn_tx_ok` climbing, `bn_tx_busy` = 0, `bn_tec` = `bn_rec` = 0. On B also `bn_rx_sync` +1 per second and a steady `bn_clock_offset_ms` |
| 4 | Pi — rates | `timeout 10 candump can0 \| awk '{print $2}' \| sort \| uniq -c` → `101` `103` `106` ~1000 each, `100` `104` ~500, `111` ~20, `112` ~10 |
| 5 | Pi — decode | `candump can0 \| python3 -m cantools decode /opt/baja/baja.dbc` → every message by name, sane values |
| 6 | Agent → Grafana | 12.6.4 |

Step 4 is not optional: the Pi's own error counters prove nothing while it is listen-only (5.3), so
the frame rate is the Pi-side health check. The node-side one is step 3.

Watch these in Live Expressions: `bn_is_node_a`, `bn_tx_ok`, `bn_tx_busy`, `bn_tx_err`, `bn_lec`,
`bn_tec`, `bn_rec`, `bn_epvf`, `bn_boff`, `bn_boff_events`, `bn_rx_sync`, `bn_clock_offset_ms`,
`bn_t`.

#### 12.6.4 All the way to Grafana

Each stage is documented where it lives; this is the order with real frames.

**1. The server stack — PC, Git Bash.** Start Docker Desktop and wait for it, then:

```bash
cd server/pc
docker compose -f docker-compose.pc.yml up -d
docker compose -f docker-compose.pc.yml ps          # four services running (9.4)
```

A PC that has never run the stack does Part 9.2 first.

**2. Watch the broker — PC, second Git Bash, `server/pc`.** The password is read from `.env`, so
nothing is retyped:

```bash
docker compose -f docker-compose.pc.yml exec mosquitto \
  mosquitto_sub -u pit -P "$(grep '^MQTT_PIT_PASSWORD=' .env | cut -d= -f2-)" -t "baja/#" -v
```

**3. The agent on `can0` — Pi.**

```bash
grep -A2 '^can:' /etc/baja-agent.yaml               # must say interface: can0 (11.4)
sudo /opt/baja/autostart.sh start                   # right now; `on` is for the next boot
journalctl -u baja-agent -f                         # want: MQTT connected
```

The `mosquitto_sub` window fills with `ENGINE_STATUS,car=car1,session=…` lines at the agent's
published rates (20–25 Hz), not the bus rates — that is decimation working (12.5).

**4. Grafana.** `http://localhost:3000` on the PC, or `http://baja-server:3000` from anything on
the tailnet. Dashboard **Baja - Live**, `car` = `car1`; it shows the last two minutes and refreshes
every second.

What the lap looks like: wheel speed swinging between about 4 and 56 km/h on a ~57 s cycle, brake
pressure rising as the speed falls, rpm following the speed, lateral g and yaw rate following the
(latent) steering, fuel draining from 85 % at ~0.7 %/min, battery around 13.2 V. **GNSS and Track
stay empty indoors** with `gps.source: modemmanager` — expected. Part 7.3b if you want the map
too.

**Gate ✅** — the rates of 12.6.3, every panel except GNSS/Track moving, and B locked to A's clock:
B's LED at 1 Hz rather than the slow 0.5 Hz, `bn_rx_sync` rising by one per second. On the
dashboard that shows as `accel_x` sitting mostly negative whenever brake pressure is high (about
80 % of the time above 30 bar — the forge's lap couples them loosely, not exactly). A B that is not
locked runs the same lap shifted by its boot delay, and that coupling disappears.

#### 12.6.5 When it does not work

| Symptom | First check |
|---|---|
| `expected declaration or statement at end of input` | Braces in `main.c` — see the last block of 12.6.2 |
| No boot flashes, LED frozen | Your firmware is not running: Run (not only Build); *Connect under reset* in the debug configuration for clone chips |
| Both boards give one flash | No PA0–GND jumper on B, or it is on the wrong board |
| Long boot flash | Operating Mode is not Normal in the `.ioc` |
| `bn_lec` = 3, `bn_tec` parked at 128, LED at 5 Hz | Nobody ACKs this node: the other one is off the bus. The listen-only Pi never ACKs. The Pi meanwhile sees thousands of retries per second |
| `bn_lec` = 5 — sent dominant, read recessive | This node's TX is not reaching the bus: MCP2551 unpowered (pin 3 ≠ 5 V — ST-Link power?), PB9 pull-up missing, TXD miswired |
| `bn_lec` = 4, or the idle bus reads CANH ≈ 3.5 V / CANL ≈ 1.5 V | Something is holding the bus dominant: a TXD that never reaches 5 V. Check open-drain and the 1 kΩ |
| `bn_lec` = 1 or 6, intermittent | Termination (60 Ω?), the ground wire, stub length |
| B's LED slow forever, `bn_rx_sync` = 0 | B hears nothing from A: A not sending (A's LED, A's `bn_tx_ok`), or B's CANH/CANL/GND |
| `accel_x` no longer mostly negative under braking | Same as the row above — B is running on its own clock |
| Live Expressions: *failed to evaluate* | `-O0` not set, or you are watching a local. Watch the `bn_*` globals |
| `frames_selfcheck.py` FAIL after a DBC change | Update `baja_frames.c/.h` (layout) and the slot tables in `baja_node.c` (rates) to match |

---

## Part 13 — Running a test day

### 13.1 Before you leave

- [ ] Server PC: `docker compose -f pc/docker-compose.pc.yml up -d`, and confirm `docker compose ps`
- [ ] Pi: `tailscale status` shows `baja-server`, key expiry disabled on both
- [ ] Pi: `/data` has room — `df -h /data`. The spool needs its GB.
- [ ] Pi: disable Wi-Fi autoconnect so telemetry cannot silently leave over flaky pit Wi-Fi:
      `sudo nmcli c modify <wifi> connection.autoconnect no`
- [ ] `session:` — pin it (`session: enduro-run-3`) if this is a named test you will want to find
      again, otherwise leave `auto`
- [ ] Confirm `can0` is **listen-only**: `ip -details link show can0 | grep -i listen-only` (`-i`:
      iproute2 6.x on Trixie prints it as `<LISTEN-ONLY>`, in capitals)
- [ ] **Reboot the Pi once and run `sudo /opt/baja/boot_check.sh`** — it must print `BOOT OK`
      before you leave, because in the car that boot happens with nobody watching (Part 11.6)

### 13.2 If the server PC is staying home

That is a supported way to run. The agent spools to `/data/spool` and backfills when the Pi next
reaches `baja-server`. Two things to do:

1. Check the spool is big enough for the session — 1 GB is ~20 hours at measured rates.
2. When you get back and the backfill has drained, run
   `server/influx/backfill.sh --pc <range>` covering the session, because the hourly downsample task only
   looks back six hours and your data is older than that. Part 10.5.

### 13.3 During the session

Grafana on `http://baja-server:3000` from any tailnet device. Set the dashboard refresh to 1–5 s and
the range to `now-5m → now` for live watching.

Keep an eye on the **health** measurement, not just the pretty charts:

| Field | Watch for |
|---|---|
| `spool_files` | Should be 0 with the link up. Climbing means the uplink is down. |
| `queue_dropped` | Non-zero means the reader is outrunning the batcher — the Pi is overloaded. |
| `cpu_temp_c` | A sealed black box in the sun throttles. |
| `link` (measurement) | `online` / `offline`, straight from the LWT. |

### 13.4 Afterwards

The Pi keeps a copy of everything it ships — one directory per session, the backup of what the
server received (Part 11.7):

| On the Pi | What |
|---|---|
| `/data/sessions/<session>/` | **Everything the agent published**, link up or down: line protocol in gzipped segments plus a `manifest.json`. The decimated stream, not full-rate CAN |
| `/data/spool/` | Only what could not be sent yet — the retry queue, emptied as it drains |
| `/data/rec/*.ts` | Video segments, if enabled |

> **`/data/logs/` is empty and nothing writes to it.** An earlier version of this table promised a
> full-rate `candump` there. It was never implemented. Full-rate CAN is not recorded anywhere yet
> (Part 19); what the card holds is the same decimated stream the server got.

Pull the sessions home, check them, and make one file per session:

```bash
rsync -avP <user>@baja-car1:/data/sessions/ ./sessions/                 # copy, leave the originals
python3 car/tools/session_export.py --dir ./sessions list               # what you have
python3 car/tools/session_export.py --dir ./sessions verify latest      # is it intact?
python3 car/tools/session_export.py --dir ./sessions export latest -o run.lp.gz
```

Add `--remove-source-files` to `rsync` only after `verify` says `OK` **and** you have a second copy:
the Pi's `max_bytes` cap deletes the oldest sessions by itself when the card fills, so you do not
need to clear it by hand.

That works from anywhere over Tailscale, which is worth appreciating — before, it meant walking to
the car with a keyboard.

**Gate ✅** — data on the dashboard from the paddock, `spool_files` at 0, and a session pulled off
the card that `verify` calls `OK`.

---

## Part 14 — Video: the car's camera on the Grafana dashboard

Video used to be deferred here. It is now built: the camera on the car's Pi (the same one as the
CAN agent, with the full HAT stack — a 3B+ or a Zero 2 W) streams over the same 4G modem and the
same tailnet to a `mediamtx` container on the server PC, and the **Camera** panel sits in the top
row of *Baja – Live* between Track and GNSS — one dashboard, not two.

It started as a bench prototype on a Pi Zero 2 W over Wi-Fi, which proved the pipeline and found the
Grafana refresh bug (14.8). What follows is that prototype moved onto the real topology: the car Pi,
the modem, the server. It has since been run **end to end on the Zero 2 W with the real camera, over
4G only** (14.9, and Part 20). Design rule 4 still holds everywhere — **telemetry outranks video** —
and this Part is mostly about how that is enforced rather than hoped for.

```
3B+   rpicam-vid (H.264, VideoCore) ─► ffmpeg ─► /data/rec/<session>/*.ts      baja-video.service
                                           └──► udp 127.0.0.1:5600 (loopback)
                                                  │
      ffmpeg ─► SRT :8890 ─► tailscale0 (HTB: MQTT first) ─► wwan0 ─► 4G        baja-video-uplink.service
                                                  │
PC    mediamtx container: SRT in :8890/udp ─► WebRTC out :8889 + :8189/udp ─► browser
                                           └─► /recordings (fMP4, 7 days)
      Grafana "Camera" panel ─► <iframe> MediaMTX player page, kept alive across refreshes
```

### 14.1 What changed from the design in `_old/`

The four files in `_old/` (`baja-video.service`, `baja-video.env`, `baja-tc.sh`,
`server/mediamtx/mediamtx.yml`) were correct for the Oracle box with a public IP. They stay in
`_old/` as the record. The live versions are new files, and every difference has a reason:

| Where | Was | Now | Why |
|---|---|---|---|
| `mediamtx.yml` | `webrtcAllowOrigin` | `webrtcAllowOrigins: ["*"]` | Renamed upstream; the old key is **silently ignored** (prototype) |
| `mediamtx.yml` | `recordPath: /recordings/car1/…` | `/recordings/%path/…` | Current MediaMTX refuses to start without `%path` (prototype) |
| `mediamtx.yml` | `webrtcAdditionalHosts: [PUBLIC_IP]` | `127.0.0.1` + the PC's **Tailscale IP**, from `.env` | No public IP; a LAN IP changes with every DHCP lease, the tailnet IP never does |
| `baja-tc.sh` | MQTT on **8883** | **1883** | The broker has no TLS (Part 8) — 8883 prioritised nothing, silently (prototype) |
| `baja-tc.sh` | shaped `wwan0` | shapes **`tailscale0`** | On `wwan0` everything is one WireGuard flow — no port 1883 or 8890 to match. See 14.7 |
| `baja-video.service` | one ffmpeg → SRT **and** file | recorder and uplink are **two units** | ffmpeg exits when an output fails: no link meant **no local recording** — rule 2 broken exactly when it matters |
| `rpicam-vid` | no `--inline` | `--inline` | Without it SPS/PPS appear once: every `.ts` after the first is undecodable alone, and a restarted uplink never gets a picture |
| SRT URL | payload 1316 | `payload_size=1128`, `mss=1200` | Tailscale's MTU is 1280; 1316 + 44 bytes of headers fragments every packet |
| `.ts` names | `/data/rec/%Y%m%d-%H%M%S.ts` | `/data/rec/<date>-<random>/…` | No RTC: a restored clock can repeat a name and ffmpeg overwrites the old segment |
| SRT auth | `car1` + password | none; publish only to `car[0-9]+` | Tailscale already gates the port; see AUTH in `mediamtx.pc.yml` |
| Grafana panel | plain `<iframe>` | script-owned iframe on `document.body` | The refresh bug, 14.8 |

### 14.2 What it costs

| | Figure | Consequence |
|---|---|---|
| Uplink | 800 kbit/s video + ~25% SRT overhead ≈ **1 Mbit/s** | Needs a 4G uplink comfortably above 1.5 Mbit/s — see `UPLINK` |
| Data | ≈ **360 MB per hour** of uplink | ~87% of the whole data bill. On the team's **40 GB/month prepaid** plan, video plus telemetry (~400 MB/h) is about **100 hours a month**: a 6-hour test day is ~2.4 GB, so video can run at every boot (14.6). It spends data only while the Pi is on 4G, not on Wi-Fi |
| SD card | ≈ 360 MB/h, pruned at `REC_MAX_MB` (8 GB ≈ 22 h) or when `/data` has < 2 GB free | The spool (1 GB, same partition) always wins |
| Power | Camera Module 3 ≈ **200–300 mA** at 5 V | On a rail that already browns out (Part 6, `get_throttled` = `0xd0000`). `video.sh` prints `get_throttled` every time |
| CPU | H.264 is encoded by the VideoCore; the ARM only copies bytes | `Nice=10`, `CPUWeight=20`: the agent is served first |
| Latency | ~0.4 s SRT window + ~0.5 s WebRTC | ~1 s glass-to-glass on a good cell; raise `SRT_LATENCY` on a bad one |

### 14.3 The server side — once

1. Pull the repo changes onto the PC, then in Git Bash:

   ```bash
   cd server/pc
   ./setup.sh                      # also writes TAILSCALE_IP=100.x.y.z into .env
   docker compose -f docker-compose.pc.yml up -d
   docker compose -f docker-compose.pc.yml ps        # FIVE services now
   docker compose -f docker-compose.pc.yml logs mediamtx | head
   ```

   `setup.sh` is still idempotent — rerunning it only rewrites the three MQTT accounts and adds the
   one `TAILSCALE_IP` line. If it warns that `tailscale ip -4` gave nothing, the Tailscale CLI is not
   on Git Bash's PATH: open the Tailscale tray icon, copy *This device*'s 100.x address and add
   `TAILSCALE_IP=` with it to `.env` yourself. `up -d` then recreates only the containers whose
   config changed (Grafana, for the new environment variable) and creates `mediamtx`.

2. The MediaMTX log must show three listeners: `[HLS] … :8888`, `[WebRTC] … :8889 (TCP/HTTP),
   :8189 (UDP/ICE), :8189 (TCP/ICE)`, `[SRT] … :8890 (UDP/SRT)`.

3. **Windows firewall and UDP.** MQTT already reaches this PC over the tailnet, so TCP is allowed.
   SRT (8890) and WebRTC media (8189) are **UDP**, and Windows keeps UDP and TCP rules separately. If
   14.4's test pattern never arrives while MQTT works, look here first: *Windows Defender Firewall
   → Advanced settings → Inbound Rules*, the Docker Desktop entries, protocol UDP, allowed.

**Gate ✅** — five services up, three MediaMTX listeners, and Grafana's top row shows *Camera*
with the text **"connecting to the camera…"**. If it says **"Camera panel script did not run"**,
the Grafana container did not pick up `GF_PANELS_DISABLE_SANITIZE_HTML` — `up -d` again.

### 14.4 The car side — once

**Camera hardware.** The 3B+ has the full-size 15-pin CSI connector (between HDMI and the audio
jack); on the 3B+ the ribbon's contacts face the HDMI port. With the CAN HAT and the modem HAT
stacked on top, route the ribbon through the HATs' camera slot if they have one, or out past the
edge before stacking — a ribbon pinched between headers works on the bench and fails on the first
bump. `camera_auto_detect=1` is already in `config.txt.snippet`.

**On the Zero 2 W** the connector is the small 22-pin mini-CSI one and the camera needs the **Zero
camera cable** (22-pin to 15-pin) — the ribbon that came with the camera does not fit. A v2 module
(imx219) was detected on first boot with nothing configured beyond `camera_auto_detect=1`:
`rpicam-hello --list-cameras` lists `imx219 [3280x2464]` with 640×480, 1640×1232, 1920×1080 and full
modes. Power the Pi down before connecting or removing the cable.

**Install.** `install.sh` now always installs the video files and enables them only when asked:

```bash
sudo bash install.sh              # telemetry as before; video installed, NOT enabled
sudo bash install.sh --video      # + record the camera from boot (local .ts, no data spent)
sudo bash install.sh --video-live # + send it to Grafana from boot (~360 MB/h)
```

Copy the **whole** `car/` directory across first (WinSCP synchronize) — the preflight lists six new
required files. `/etc/baja-video.env` is written once and never overwritten; its defaults are right
for this car: `SRT_HOST=baja-server` (the tailnet name — never a LAN IP), `STREAM=car1`. If the
server PC is not named `baja-server` in Tailscale (as on the Zero bench), edit `SRT_HOST` to the
name it does have — same reasoning as `mqtt.host` in Part 8.4 — *before* `video.sh live`, or the
uplink will loop on `failed to resolve`.

**Prove the server path before the camera.** One unknown at a time (rule 7). This sends a 30 s
test pattern from the Pi straight to MediaMTX, with no camera and no recorder involved:

```bash
ffmpeg -re -f lavfi -i testsrc=size=640x360:rate=20 -t 30 -c:v libx264 -pix_fmt yuv420p \
  -profile:v baseline -g 40 -f mpegts \
  "srt://baja-server:8890?streamid=publish:car1&payload_size=1128&mss=1200"
```

While it runs, the Camera panel shows the colour bars. If it does not, the fault is the tailnet, the
firewall or MediaMTX (14.8) — nothing on the car.

**Then the camera:**

```bash
sudo /opt/baja/video.sh            # camera detected? (rpicam-hello --list-cameras)
sudo /opt/baja/video.sh live       # record + uplink now
```

**Gate ✅** — `video.sh` shows a fresh segment under `/data/rec/`, the uplink running, HTB on
`tailscale0` with bytes in `1:30`; the Camera panel shows the car; and **the telemetry panels keep
moving at their normal rate while it does.** Then pull the server's plug (or stop `mediamtx`): the
uplink restarts every ~10 s in the journal and `/data/rec/` **keeps growing** — that is rule 2.

### 14.5 Watching and fetching

| You want | Where |
|---|---|
| The live picture with the data | Grafana → *Baja – Live* → **Camera**, from the PC (`localhost:3000`) or any tailnet machine (`http://baja-server:3000`) |
| The picture alone, bigger | `http://baja-server:8889/car1/` |
| A device whose browser refuses WebRTC | `http://baja-server:8888/car1/` (HLS, 2–6 s more delay) |
| The whole session, complete | The car: `/data/rec/<date>-<random>/*.ts` — WinSCP, like the logs. Plays in VLC; `ffmpeg -f concat` joins them |
| What reached the server | `docker compose -f docker-compose.pc.yml cp mediamtx:/recordings ./recordings` (fMP4, kept 7 days, gaps where the link dropped) |

The panel follows the dashboard's **Car** variable, so `car2` gets its own camera with no edit.

### 14.6 Running it on a test day

Video is deliberately **not** part of `autostart.sh`: switching telemetry on must never quietly
start spending the data plan. It has its own switch, with the same "now vs next boot" split:

```bash
sudo /opt/baja/video.sh                      # status
sudo /opt/baja/video.sh live                 # record + send, now
sudo /opt/baja/video.sh record               # record only, now (no data)
sudo /opt/baja/video.sh off                  # stop both, now
sudo /opt/baja/video.sh boot live|record|off # what the next boot does
```

From the paddock, over the tailnet: `ssh pi@baja-pi3 sudo /opt/baja/video.sh live`.
A sensible default for the car is **`boot record`**: every run is on the SD card at no data cost,
and someone turns on `live` for the laps worth watching.

**`video.sh live` does not survive a power cut.** "Now" and "next boot" are separate (the same split
as `autostart.sh`): `live` starts the two units but leaves them disabled, so after the next
reboot the picture is gone and the Camera panel is blank — which is exactly what happened after the
power-cycle gate on the Zero (Part 20.5). To have it back at every boot, also run
`sudo /opt/baja/video.sh boot live` (or `boot record`).

The Zero 2 W bench is set to `boot live`, and that was **proven on 2026-10-11**: after a power cut the
recorder and the uplink came back by themselves, MediaMTX logged `is publishing to path 'car1'` about
70 s after power-on, the video stage of `boot_check.sh` was all `ok`, and the picture was on the WebRTC
player.

Tuning lives in `/etc/baja-video.env`, then `sudo systemctl restart baja-video baja-video-uplink`:

| Symptom at the track | Change |
|---|---|
| Picture breaks up or freezes, then recovers | `SRT_LATENCY=800000` (more retransmission time) |
| Constant freezing, `video.sh` shows drops in `1:30` | The uplink is smaller than `UPLINK` thinks. Lower `BITRATE` (500000), then `UPLINK` |
| Telemetry panels lag only while video runs | `UPLINK` is above what the cell really carries — the queue formed in the modem. Lower it |
| Picture too slow to appear after a dropout | `INTRA=20` (keyframe every 1 s) — costs bitrate |

### 14.7 How the telemetry is protected

- **On the link:** HTB on `tailscale0`, three classes — MQTT to :1883 first, other tailnet traffic,
  SRT to :8890 last — under a ceiling (`UPLINK`) set **below** the real 4G uplink, so the queue
  forms where it can be ordered. It must be `tailscale0`: past it, WireGuard has turned MQTT and
  video into one encrypted UDP flow and `wwan0` cannot tell them apart. IPv4 **and** IPv6 filters,
  because MagicDNS gives `baja-server` both. Applied when the uplink starts, removed when it stops
  (so it never caps a backfill). **Drops belong in `1:30`, never in `1:10`.**
- **On the disk:** pruning deletes the oldest segments when the recordings pass `REC_MAX_MB` or
  `/data` falls below `REC_MIN_FREE_MB` — the spool on the same partition never runs out first.
- **On the CPU:** `Nice=10`, `CPUWeight=20`, `IOWeight=20` on the recorder.
- **In the boot check:** video is never a FAIL. `boot_check.sh` adds warn-only lines when video is
  enabled; a dead camera does not make a car that records its data look broken.

### 14.8 Troubleshooting

| Symptom | First thing to check |
|---|---|
| Panel says **"Camera panel script did not run"** | `GF_PANELS_DISABLE_SANITIZE_HTML` not in the running Grafana — `docker compose … up -d` |
| **"connecting to the camera…"** forever, on every machine | Nothing is publishing. `docker compose … logs mediamtx \| grep car1` must say `is publishing to path 'car1'`; on the Pi `journalctl -u baja-video-uplink -n 20`. Then the test pattern (14.4) |
| Works in a browser **on the PC**, black on the tablet | `TAILSCALE_IP` empty or wrong in `.env` — MediaMTX is advertising only 127.0.0.1. Fix, `up -d` |
| Connects, then **black frame** everywhere | UDP 8189 blocked (firewall, 14.3); the TCP fallback should still carry it, slowly |
| Uplink journal: `Connection to srt://… failed: Input/output error` every few seconds | Server PC off, `mediamtx` down, or UDP 8890 blocked. `tailscale ping baja-server` first. **Expected** when the PC is off — the recording continues |
| `mediamtx` log: **`detected drift between recording duration and absolute time, resetting`** every ~10 s, and the server's recordings are ~10-second files instead of 10-minute ones; on the Pi the `.ts` segments are **120 s apart instead of 60** | The camera delivered **half the frame rate** (10 fps real, stamped as 20), so the recorded video plays at **double speed** and MediaMTX sees its media clock run ahead of the wall clock. **Seen once** (the first boot with video enabled, 2026-10-11 15:28–15:53+), **not reproduced**: the next boot, and 30-second tests of the exact pipeline — with the SD card, the UDP feed and consumer, and the systemd `Nice`/`CPUWeight`/`IOWeight` limits, one at a time — all ran at a true 20 fps, and the system clock ran at the right rate. Ruled out by those tests: the ffmpeg flags, the SD card, the resource limits. Not ruled out: something that starts with that boot (no log line names it). Detect it with `ls /data/rec/<session>/` (names 60 s apart is healthy), `docker compose logs mediamtx \| grep drift`, or `rpicam-vid --save-pts` (real frame times). If it recurs, capture `journalctl -u baja-video -b`, `top` and `vcgencmd get_throttled` *during* it, and restart the recorder (`sudo systemctl restart baja-video`) |
| `video.sh`: **no camera detected** | Ribbon seated both ends, contacts toward HDMI, `camera_auto_detect=1`, reboot. `dmesg \| grep -i -E 'imx\|ov5647'`. **Once, on the Zero, this FAILed while `rpicam-hello --list-cameras` listed the imx219 a minute later** — the check ran at the wrong moment, cause not found. Before touching the cable, run `sudo rpicam-hello --list-cameras` yourself and rerun `video.sh` |
| Uplink / `mediamtx` log: **`failed to authenticate: authentication failed`** | The MediaMTX that is running is not this repo's: an older config that wants a user and password to publish (the bench prototype's). Part 9.4b — find which checkout the container came from. This repo's `mediamtx.pc.yml` needs none |
| `mediamtx` log: WebRTC **`deadline exceeded while waiting connection`**, picture black, but the stream is "publishing" | The media address MediaMTX advertises is wrong. `webrtcAdditionalHosts` still holds an old LAN IP (a DHCP lease that changed) or `TAILSCALE_IP` is the wrong PC's. A quick check that the picture exists independent of that: open the HLS player, `http://<pc>:8888/car1/` — it needs no media address |
| `video.sh`: **uplink is running UNSHAPED** | No `tailscale0` when the uplink started (tailscaled down). `sudo systemctl restart baja-video-uplink` once it is up |
| `get_throttled` non-zero with video on | Power, Part 6. The camera is the extra load that tips a marginal rail over |
| Someone "simplified" the panel to a plain `<iframe>` and it went black | Read the panel's description. A plain iframe is torn down on every 1 s refresh, before WebRTC finishes connecting — the prototype's finding |

**The refresh bug, in full.** Grafana 11's text panel re-inserts its whole HTML on every dashboard
refresh (`dangerously-set-html-content` with `allowRerender`), and this dashboard refreshes every
second. A plain `<iframe>` is destroyed and recreated each time; a WebRTC handshake takes 0.5–2 s,
so it never finishes — black, with nothing useful in the console. The panel's script instead
creates **one** iframe, attaches it to `document.body` (outside the panel, whose scroll container
also has `contain: strict`, which would trap `position: fixed`), and moves it over a placeholder
every frame, clipped to what is visible. It hides the moment you leave the dashboard and hangs up
after ~5 s. The player URL comes from the address you opened Grafana with, on port 8889, so there
is no IP to keep in sync.

### 14.9 What has been proven, and what has not

Verified on the bench (Rodrigo's machine, 2026-09-25), with MediaMTX **1.21.1** — the tag pinned in
the compose file:

- `mediamtx.pc.yml` loads and opens exactly the three listeners; `MTX_WEBRTCADDITIONALHOSTS` from
  the environment produces WebRTC candidates for 127.0.0.1 and the Tailscale IP (UDP and TCP), and
  H.264 is negotiated.
- `baja-video.sh` with a synthetic H.264 camera: SRT publish with `payload_size=1128`/`mss=1200`;
  mid-stream readers decode cleanly; every `.ts` segment decodes on its own; server-side fMP4 written.
  **Negative control:** without `--inline` the uplink never published at all.
- Killing the uplink, and switching the "server" off, left the recording running; the uplink exited
  on its own (~8 s) for systemd to restart.
- Pruning deletes oldest-first, removes emptied session directories, never the segment in progress.
- `baja-tc.sh` in a network namespace: MQTT → `1:10`, SRT → `1:30`, other → `1:20`, IPv4 and IPv6.
- The panel script in headless Chromium against a page that re-renders it every second like Grafana
  11.1: one iframe, loaded once over six refreshes, positioned and clipped exactly, hidden and then
  removed on navigation, back on return. **Negative control:** a plain iframe reloaded on every
  refresh.

Verified on the **Zero 2 W bench, 2026-10-11** (real imx219, real SIM7600G-H, MediaMTX 1.21.1):

- Real `rpicam-vid` → recorder → `.ts` segments of about 6.5 MB per 60 s, and the SRT uplink into
  the server's MediaMTX, which logged `is publishing to path 'car1'` and `1 track (H264)`.
- The picture reached the PC twice: the HLS player (`:8888/car1/`) and the WebRTC player
  (`:8889/car1/`) both showed the live camera. WebRTC from the PC itself works through the
  `127.0.0.1` candidate; **from another tailnet device it is not yet confirmed.**
- **Over 4G only, Wi-Fi off:** 100 s with the agent on `can0`, the camera, the recorder and the
  uplink all running — `wwan0` carried ~12.9 MB, `wlan0` carried nothing, the uplink log had no
  errors, and the telemetry was undisturbed (9 721 points sent, none spooled, none dropped).
- Power: `get_throttled=0x0` throughout with the camera running, 48–50 °C with no heatsink.
- The agent, the recorder, the uplink and Tailscale together left **154–166 MB available** of
  415 MB on the Zero. Per-process: `rpicam-vid` 19 MB, the recording `ffmpeg` ~50 MB, the uplink
  `ffmpeg` ~61 MB, the agent ~36 MB.
- `video.sh live` applied the HTB shaper on `tailscale0` (`1:10` MQTT bytes counted, `1:30` empty,
  no drops).

**Video at boot — proven 2026-10-11 (Zero 2 W):** with `video.sh boot live` enabled, a power cut brought
back `baja-video` and `baja-video-uplink` unattended, together with the agent, the session archive,
the modem and Tailscale: `boot_check.sh` `BOOT OK`, a fresh `.ts` segment, the stream published to
MediaMTX ~70 s after power-on, **166 MB of RAM available** at 139 s uptime (agent 35 MB, load 1.45,
58 °C, `get_throttled=0x0`). That boot ran on Wi-Fi; the 4G data it would cost is in 14.2.

**Not yet proven:** the HTB ceiling **under a real 4G uplink** (the 4G run above used
`baja-video.sh` directly, without the shaper, and the shaped run was over Wi-Fi); WebRTC from a
second tailnet device and through the 8189 rule in the PC's firewall; the power budget on the
car's buck converter instead of a bench supply; and anything longer than a couple of minutes — no soak. The gates in 14.3 and 14.4 are those
tests.

---

## Part 15 — Hardening the car module

None of this matters on the bench and all of it matters in the car.

### 15.1 Read-only root

```bash
sudo raspi-config    # Performance Options → Overlay File System → enable
```

Root becomes an in-RAM overlay; nothing reaches the SD card unless explicitly mounted writable. Put
`/data` on a **separate partition** so recordings and the spool survive:

```
/dev/mmcblk0p3  /data  ext4  defaults,noatime,commit=5  0  2
```

This eliminates the number-one field failure. **Verify by yanking power 20 times** and confirming a
clean boot every time.

### 15.2 Watchdogs

```bash
# /etc/systemd/system.conf
RuntimeWatchdogSec=15
RebootWatchdogSec=2min
```

`car/config/link-watchdog.{sh,service,timer}` pings a known host every 60 s; after 5 consecutive
failures it bounces the NetworkManager connection, after 10 it pulses PWRKEY to power-cycle the
modem. **The LTE link will wedge in the field.** Plan for it.

### 15.3 Thermal

A sealed black box in the Brazilian sun throttles. Heatsink, vent the enclosure, and soak for two
hours:

```bash
watch -n5 'vcgencmd measure_temp; vcgencmd get_throttled'
```

*Measured on the Zero 2 W, no heatsink, on a bench (the room's air temperature was not logged —
an ordinary day, so call it 25–30 °C):* **46–47 °C** with the agent alone, **50–56 °C** with camera,
recorder, uplink and agent all running for an hour. That is on the order of 25–30 °C above ambient.
The Pi starts to throttle near 80 °C, so the same load with the air around the Pi at 50 °C (a closed
box, the sun, an engine bay) lands at the edge of it. That is the case for a
small adhesive aluminium heatsink on the SoC (the metal can) **and** a vented enclosure away from the
engine — the enclosure matters more. Read `get_throttled` rather than the temperature: `0x0` is
healthy, bit `0x8` is "soft temperature limit active now" and `0x80000` is "has throttled since
boot". Not measured yet: the Pi in its box, in the car.

`get_throttled` must stay `0x0`.

**Where the root stands today.** The Zero 2 W bench Pi has a **writable ext4 root** (`rw,noatime`) and
`/data` is a plain directory on it — 15.1 has **not** been applied, so design rule 6 is not yet true
of the running system. Five power cuts (three, one with Wi-Fi off, one for the clock test) left no filesystem error
(`dmesg` shows only the routine `EXT4-fs … orphan cleanup`), after an explicit `sync` beforehand; that
is evidence the card survives a cut, not a substitute for the 20-cycle gate below. The hardware
watchdog from 15.2 *is* in place (`install.sh` writes it; `/dev/watchdog` exists on the Zero).

**Gate ✅** — 20 power-cut cycles with a clean boot every time, and a two-hour thermal soak at
`0x0`.

---

## Part 16 — Backups

The data now lives on a PC in a workshop rather than in a datacentre. That is a real change in
risk, and it is the main thing the cloud was buying you.

```bash
cd server/pc
docker compose -f docker-compose.pc.yml exec -T influxdb \
  influx backup /tmp/backup -t "$INFLUX_TOKEN"
docker compose -f docker-compose.pc.yml exec -T influxdb \
  tar czf - /tmp/backup > influx-$(date +%F).tar.gz
```

Do that **after every test day**, and put the tarball somewhere that is not that PC — the team
Google Drive is fine. A season of aggregates is small.

What protects you, in layers:

| Layer | Protects against |
|---|---|
| `git` on GitHub | Losing the configuration and the docs |
| The InfluxDB backup | Losing the PC |
| `dashboard/logs/*.csv` | Losing a single session |
| `/data/sessions/` on the Pi | Losing the database: it is a copy of **everything the server was sent**, session by session (Part 11.7) |

That last row is worth remembering. The SD card holds the same decimated stream the server got — not
full-rate CAN, which is not recorded anywhere yet (Part 19). As long as you pull the sessions off
after a day (13.4), a lost database costs you dashboards, not data: `session_export.py export`
makes a file that `influx write` loads straight back, at the original timestamps (11.7).

---

## Part 17 — Bring-up order

Each row is independently verifiable. **Do not skip ahead.** Debugging two unknowns at once is how
weeks disappear.

| # | Step | Gate — done when |
|---|---|---|
| 1 | Server stack on the PC (Part 9) | `docker compose ps` shows five up; Grafana opens on `localhost:3000` |
| 2 | `provision.sh`, then `fake_publisher.py` (9.2, 9.2b) | Two tokens printed; a trace in Grafana sourced from the PC alone |
| 3 | Pi imaged, SSH working, packages installed (Part 4) | `py deps ok` over SSH |
| 4 | Tailscale on both (Part 8) | `ping baja-server` from the Pi, key expiry disabled |
| 5 | `vcan0` + forger + agent (Part 12) | Moving traces in Grafana from forged frames |
| 6 | Store-and-forward test (Part 12.5) | Backfill lands at **original** timestamps |
| 7 | Modem on the bench (Part 6) | `ping -I wwan0` 0% loss; a public IP from `ifconfig.me` |
| 8 | Agent over 4G, Wi-Fi disconnected (Part 6.4) | Same traces, now via the modem |
| 9 | GNSS + chrony (Part 7) | `gps_check.py` prints GATE PASSED outdoors; the track draws in Grafana; small `chronyc tracking` offset |
| 10 | MCP2515 wired, `can0` listen-only (Parts 3, 5) | `candump can0` shows frames at the predicted rate; 1 h soak, zero RX overrun |
| 10b | Two STM32 bench nodes on `can0` (Part 12.6) | `frames_selfcheck.py` passes; 12.6.3 rates; every Grafana panel but GNSS moving |
| 11 | Real CAN → agent → Grafana | Real signals, correct scaling per the DBC |
| 12 | Hardening: read-only root, watchdogs (Part 15), unattended boot (11.6) | 20 power-yank cycles, `boot_check.sh` prints `BOOT OK` every time with nothing typed |
| 13 | Engine running, static | No new CAN errors, no reboots — the real EMI test |
| 14 | One full session in the car, listen-only | Data on the dashboard from the paddock |
| 15 | Video (Part 14) — test pattern, then camera, over 4G | The car on the Camera panel **and** telemetry panels unaffected; `/data/rec` keeps growing with the server off |

**On a Pi Zero 2 W, the order that worked** (2026-10-11, Part 20.1) puts hardware *last* and one
piece at a time, because every stage before it is provable with nothing attached: image and OS (3) →
`config.txt` snippet (10 without the HAT) → packages and `install.sh` → Tailscale (4) → server and
`vcan0` bench with a **measurement** of RAM, load and temperature (5) → **then** the CAN HAT (10),
the STM32 nodes (10b), the camera (15), the modem and `modem_setup.sh` (7, 8) → GPS outdoors (9) →
`install.sh` for real and the power-cycle gate (12). Power the Pi down before each piece is
connected. Skipping the software-only measurement is how you end up not knowing whether a hardware
fault is the hardware or the 512 MB.

Step 6 is the one people skip and the one that saves a season — and with a PC server that is
sometimes off, it is not an edge case any more, it is Tuesday.

---

## Part 18 — Troubleshooting

Symptom → first thing to check. Tape the CAN and power rows inside the enclosure lid.

### 18.1 CAN

| Symptom | First check |
|---|---|
| No `can0` interface | `dmesg \| grep mcp2515`. Wrong `oscillator=`, or CS/INT miswired. |
| `dmesg` shows nothing at all for `mcp251x` | The overlay never applied: `#dtparam=spi=on` still commented, the lines above the final `[all]`, or no reboot since. `grep -nE "spi\|mcp2515\|^\[" /boot/firmware/config.txt` |
| `clock` in `ip -det link show can0` is not half the crystal | Wrong `oscillator=`. `8000000` on a 12 MHz HAT means the 16 MHz line is still there. |
| `can0` up but no frames | Bitrate mismatch; termination (exactly two on the bus, 60 Ω); CANH/CANL swapped; wires on the HAT's RS485 **A/B** instead of CAN **H/L**. |
| RX packets climbing by thousands per second | A transmitter lost its last ACKer and is retrying back to back. The listen-only Pi never ACKs. Check the other nodes' power and CANH/CANL/GND. |
| RX `overrun` climbing | Bus load exceeds the MCP2515's two RX buffers. Raise `spimaxfrequency`, or move to MCP2518FD. |
| `Cannot find device "vcan0"` | `sudo modprobe vcan` did not run, or ran in a different session. Rerun the three `ip link` lines. |
| Forger: `Network is down` / `No buffer space` | Interface exists but is not up: `sudo ip link set up vcan0`. |

### 18.2 The agent

| Symptom | First check |
|---|---|
| `agent up` and `MQTT connected`, but nothing published | **The reader thread died.** `python3 tools/agent_selfcheck.py` reproduces it in two seconds. This is the first hypothesis on this project, not the last. |
| `TypeError: '_thread._ThreadHandle' object is not callable` in thread `reader` | Pre-2026-08-24 `baja_agent.py`. Python 3.13 shadowed the reader's `_handle()`; it is `_on_frame()` now. Update the file. |
| `MQTT connected` never appears | Wrong `host` in the config, broker not running, or Windows Firewall. Prove the path with `mosquitto_pub -h baja-server` from the Pi first. |
| `Connection Refused: not authorised` | Password or ACL — which is good news: the network works. Check the account exists in `server/pc/passwd` and has a block in `server/mosquitto/acl`. |
| MQTT connects then drops every few seconds | Two clients sharing a client ID, each kicking the other off. Check `car_id` is unique. |
| `E: Unable to locate package python3-cantools` | No such Debian package. `sudo pip3 install --break-system-packages cantools`. |
| `install.sh`: "car/ is incomplete -- N file(s) missing" | A partial file transfer to the Pi. Copy the whole `car/` directory (WinSCP: Synchronize → Remote), not single files. `docs/INIT.md` §C3 has the three WinSCP settings that matter. |
| `install.sh` ends quietly partway through | It runs under `set -euo pipefail` and prints `install.sh FAILED at line N` on any failure; a run that reached the end says `install.sh finished all steps`. Nothing after the failing line ran, so `/opt/baja` and `/etc/baja-agent.yaml` will be missing or stale. |
| `zramswap.service` fails to start | Harmless — on Trixie `rpi-swap` already provides the zram swap and the second unit cannot create its device (Part 4.3). `install.sh` warns and continues. It stays in `systemctl --failed`; `sudo systemctl disable zramswap` if that bothers you. |
| `error: externally-managed-environment` from pip | PEP 668. Add `--break-system-packages`, or use a venv with a matching `ExecStart=`. |
| `install.sh` dies at `pip3 install cantools`: `error: uninstall-no-record-file`, `Cannot uninstall python-can 0.0.0` | Trixie's apt `python3-can` is "0.0.0". Fixed in `install.sh` (a current `python-can` into `/usr/local` first); on a Pi running an older copy: `sudo pip3 install --break-system-packages --ignore-installed --no-deps 'python-can>=4.6'`, then the cantools line again. Part 4.3. |
| `sudo ./install.sh`: `no such file or directory` | CRLF on the shebang (the files came from Windows). `sudo bash install.sh`, or `sed -i 's/\r$//' install.sh` first. |
| `boot_check.sh`: **"can0 is NOT listen-only"** on a correct `can0` | The old check looked for `listen-only on`; iproute2 6.x prints `<LISTEN-ONLY>`. Fixed. Verify with `ip -j -details link show can0` → `ctrlmode`, and TX packets 0. Part 11.6. |
| `video.sh` / `boot_check.sh` / `modem-boot.sh` report a FAIL that is gone on the next run ("no camera detected", "UNSHAPED", "can0 is down") | A `cmd \| grep -q …` under `pipefail`: `grep -q` exits at the first match, `cmd` gets SIGPIPE, and the pipeline fails on a race — **4 % of runs** measured (14 of 300). Fixed in all 16 places by `grep … >/dev/null`; do not write the pattern again. Run the check twice before believing a FAIL you cannot reproduce |
| `ip link set can0 … loopback on` and no frame ever comes back | `listen-only` was still set: a listen-only controller cannot transmit. Say `listen-only off`. Part 5.2. |
| `cansend` prints "Wrong CAN-frame format!" | The data is hex **pairs**; `123#DEADBEEF` is valid and `123#DEADBEEF1` is not. |
| `mcp251x … Probe failed, err=110` in `dmesg` | The overlay is applied and **no HAT is fitted** (or it is not seated). Expected before the HAT goes on; with it fitted, check the crystal, `oscillator=`, and the seating. |
| `RX dropped` ~10 000 on `can0` right after a boot | Frames that arrived before the agent opened its socket. Benign if it then stops moving. Part 5.2. |

### 18.3 Tailscale and the network

| Symptom | First check |
|---|---|
| `baja-server` does not resolve | MagicDNS is off. Admin console → DNS → enable. Or use the `100.x` address from `tailscale ip -4`. |
| The Pi vanished from the tailnet months later | **Key expiry.** Admin console → Machines → Disable key expiry. This is the failure that arrives without warning. |
| `ping baja-server` works, MQTT does not | The broker is bound to the wrong interface. Check `MQTT_BIND` in `server/pc/.env`, or that the stack is actually up. |
| Works on Wi-Fi, not on 4G | Wi-Fi autoconnect is still on and winning. `sudo nmcli d disconnect wlan0` to force the test. |
| "4G-only boot" test passed, but `wlan0` has an address | The Wi-Fi was never off. `rfkill block` is undone by NetworkManager at boot; use `sudo nmcli radio wifi off` and check `wlan0` rx/tx stay 0. Part 6.4. |
| `tailscale ping` fails between the PC and the Pi though both show logged in | Different accounts = different tailnets. `tailscale status` on each; sign in with the same account or invite one into the other's. Part 8.2. |
| A name added to `/etc/hosts` is gone after a reboot | cloud-init rewrites it (`manage_etc_hosts`). Put the name in the config that needs it (`mqtt.host`, `SRT_HOST`). Part 4.1. |
| Lost SSH to the Pi right after turning Wi-Fi off | You were on the LAN address. Use the Tailscale address (`ssh <user>@100.x`), and arm the way back first (`systemd-run --on-active=15min nmcli radio wifi on`). Part 6.4. |
| High latency, `tailscale status` shows `relay "..."` | The two ends could not negotiate a direct connection and fell back to DERP. It still works; expect extra latency. |
| `mmcli -L` empty | `lsusb` PID. `9011` = still RNDIS, redo Part 6.2. No device at all = power, not software. |
| Modem registers, no data passes | Wrong APN for the plan type (M2M vs consumer). Ask the carrier, not a forum. |
| Random modem resets under load | Missing 470 µF at the modem's own 5 V input, or it is powered through the Pi. Part 3.2. |
| Data gaps that match vehicle speed | Antenna placement or cell handover. Check logged RSRP against the gap. |

### 18.4 The server stack

| Symptom | First check |
|---|---|
| Telegraf: `metric parse error: expected tag at 1:7: "online"` | The agent is publishing its LWT on `.../status` instead of `.../lwt`. Pre-2026-08-31 `baja_agent.py`; update it. Also restart Mosquitto — the old **retained** message replays until you do. |
| Telegraf log quiet, no data in InfluxDB | Not the parser — the topic filter. Compare `inputs.mqtt_consumer.topics` with the agent's `topic_prefix`. |
| `401 unauthorized` from `influx query` | The CLI inside a fresh container has no config profile. Pass `--token`. Reads exactly like "no data" and is not. |
| `undefined identifier telemetry` from a Flux query | **Windows quoting.** PowerShell strips the *inner* double quotes from a native-command argument, so `bucket:"telemetry"` arrives as `bucket:telemetry`. Use Git Bash. |
| `no such service: influxdb` with healthy containers | Compose project-name mismatch. It names the project after the directory you invoke it in — pin `-p pc` or run from `server/pc`. |
| InfluxDB rejects the token after a rebuild | `DOCKER_INFLUXDB_INIT_*` applies on a volume's **first boot only**. An old volume keeps its old token. `down -v` if the data is disposable. |
| `bind: address already in use` on 1883 | Another broker is running — usually `server/dev/docker-compose.mqtt.yml`. `down` it first. |
| Grafana loads but every panel is empty | Datasource token. Check `GRAFANA_INFLUX_TOKEN`, and that you restarted Grafana after setting it. |
| Nothing in `telemetry_1s` after a big backfill | The task only looks back six hours. Run `server/influx/backfill.sh --pc <range>`. Part 10.5. |

### 18.5 The dashboards

| Symptom | First check |
|---|---|
| Streamlit header: **not connected** | Broker host, broker not running, or Windows Firewall. |
| Connected, Points stuck at 0 | The agent is not publishing, or the topic filter does not match. Default `baja/+/#` matches any `car_id`. |
| **Bad lines** climbing | Something is publishing non-line-protocol to `baja/#`. The Raw tab shows what parsed; `mosquitto_sub -t "baja/#" -v` shows what arrived. |
| Charts empty but Points climbing | Window too short, or the measurement is not in `PANELS`. The Explore tab plots whatever actually arrives. |
| `st.fragment` missing | Streamlit older than 1.37. `pip install -U streamlit`. |
| Sidebar changes ignored | Broker host/port/auth are fixed at connect time. Press **Reconnect / apply settings**. |

### 18.6 Power and the card

| Symptom | First check |
|---|---|
| Random reboots under load | Modem brownout. It is not on its own 5 V feed, or the buck is undersized. |
| Module clicks on and off every few seconds | The low-voltage disconnect is tripping: something between the supply and the relay drops the voltage under load (a meter on its mA jack, a thin lead, a loose clip). Section 3.2. |
| SD corruption after a session | Overlay FS not enabled, or you recorded `.mp4` instead of `.ts`. |
| Data with wrong timestamps | The first ~60 s after a boot are stamped with the Pi's stale clock until chrony steps it. Check `boot_check.sh`'s clock stage and that `baja-clock-save.timer` is running (error = the car's off-time); the cure is a DS3231. Cross-check against `seq`. Part 7.7. |
| The agent's first log line is hours (or days) before the boot | `baja-clock-save.timer` missing or never ran: `/var/lib/systemd/timesync/clock` is stale. `sudo bash install.sh`, then `systemctl list-timers baja-clock-save.timer`. Part 7.7.2. |
| Everything works, then dies on reboot | `vcan0` and manual `ip link` commands do not persist. Part 5.1. |
| Works over SSH, dead after an unattended boot | A unit is installed but not `enabled`. `sudo /opt/baja/boot_check.sh` names it. Part 11.6. |
| No link after a cold boot, fine after `modem_setup.sh` | The module was never powered on — PWRKEY is not pulsed by the Pi booting. `journalctl -t baja-modem -b`. Part 11.6. |
| Agent dead with no crash in the last hour of journal | systemd hit the default restart limit early in the boot and gave up. `StartLimitIntervalSec=0` in `baja-agent.service` prevents it; check yours has it. |
| `/bin/bash: no such file or directory` running a script that exists | CRLF from Windows in the shebang. `sudo sed -i 's/\r$//' /opt/baja/*.sh`, or reinstall with `install.sh`. |

---

## Part 19 — Open items

Ordered by what blocks the most.

- [ ] **Full-rate CAN is not recorded.** The on-card session archive (Part 11.7) is a copy of what was
      *published* — the decimated stream, at the `rates:` table's rates. Every frame at full rate
      (a `candump -L` to `/data`, or a second archive tap before the decimation) would let the
      dynamics subteam re-decimate offline, but costs ~10× the space and a CAN-reader change. Earlier
      text promised a full-rate log in `/data/logs`; nothing ever wrote it, and that text is gone.
- [ ] **The session archive under real conditions.** Proven on the Zero 2 W bench (11.7): the agent
      and its self-check, a real bus, rotation and gzip, and one real power cut with no `sync`
      first (it cost 4.2 s of the tail, and the rest matched the server exactly). Not yet: a cut that
      leaves a torn line on a real card, a full card, a read-only root with a separate `/data`, and a
      day-long session.
- [ ] **Lap counting on a real circuit.** Proven on the bench's synthetic tracks and end to end through
      the agent with `gps.source: fake` (Part 7.8, 9.7); never on a real car at speed on a real
      track. Open: ± 2 s against a stopwatch over three laps, a paddock with a loop in it (the line is
      armed in the wrong place — raise `min_loop_m` or give a `gate`), HDOP under trees, and whether
      the NMEA UTC time is worth extracting for better than ± 1 s.
- [ ] **The drivetrain panels on real data.** The CVT curve, gear ratio and last-braking panels (Part 9.6)
      are proven on the bench's synthetic signals only. Open: check the 23 in against the tyre's rolling
      diameter, a second wheel speed in the DBC (one wheel misreads corners), and the braking threshold
      and the half-second gap against a real stop.
- [x] **A real clock.** A **DS3231** on software I²C (GPIO 23/24; the CAN HAT covers pins 3/5) was
      fitted on the Zero 2 W bench on 2026-12-02: boot error with no network −0.47 to +0.24 s, against
      the whole off-time with `clock-save` alone (Part 7.7.3). Open for the car: remove the module's
      charging resistor before it goes in.
- [ ] **A team-owned Tailscale account.** The Zero 2 W bench runs on one member's personal account,
      with the team address to be invited (Part 8.2). Also open: which PC is `baja-server` — the bench
      server PC is reached by its own MagicDNS name, and `boot_check.sh` warns about the missing one.
- [ ] **Read-only root and a separate `/data` partition** (Part 15.1) — not applied on the Zero. Rule 6
      is not yet true of the running system; the 20-cycle power-yank gate is not run (four were).
- [ ] **The Zero 2 W in its box, in the car:** thermal (a heatsink and a vented enclosure, 15.3), and
      the power draw from the car's buck converter instead of a bench supply (14.2). Both unmeasured.
- [ ] **GPS in motion.** One back-yard fix and five boots' worth of fixes (HDOP 0.8–8.0, 3–9
      satellites); nothing at speed, nothing under the roll cage (7.2).
- [ ] **The Grafana map's centre.** `baja-live.json` carries a fixed centre (Part 7.4), and the committed one
      is Poli-USP. To see a Pi that is somewhere else, move the centre in **your working copy** and do
      not commit it, or the next person's map looks at the wrong city. "Fit to data" was tried again and
      does not work on 11.1.0 with the car stationary (7.4).
- [ ] **Do this Part's documented fixes land in a fresh install?** `install.sh` now carries the
      `python-can` fix and the `clock-save` units, tested on the Zero by re-running it, and by
      reproducing the old failure and the fix separately; it has **not** been run from a freshly
      imaged card start to finish since.
- [x] **The Pi Zero 2 W as the car computer** — brought up and gated on the bench (Part 20).
- [x] **The real DBC.** `car/baja.dbc` is **v0.3** (2026-10-12), the rear module's five messages at IDs
      0–4 (Part 10.7); the v0.2 set (IMU, battery, `DIAGNOSTICS`, IDs 256–274) is `baja_bench.dbc`, what the
      bench speaks. IDs 258, 261 and 272 stay retired — see the DBC header before adding a message.
- [ ] **The DBC v0.3 against the real rear module.** Unanswered: does the module send **8-byte** frames
      (shorter ones are dropped with one warning per ID); is any other node on the bus using IDs 0–4; are
      IMU, battery and diagnostics coming from other modules (they have no IDs in v0.3, so their panels
      are empty); does the module send front and rear pressure as two frames at the same instant.
- [ ] **The `rates:` table** in `agent.yaml` is a starting point, not a measured decision. Every
      number is a bandwidth decision; revisit it with the dynamics subteam once there is a real
      car on a real track.
- [ ] **APN and SIM plan type** (M2M vs consumer) — confirm with the carrier before ordering.
- [ ] **PWRKEY pin on the HAT (B)** — verify with a multimeter (Part 3.3) before wiring.
- [ ] **Which PC is the server**, long-term. It is currently a personal machine; the "team must
      outlive its members" rule applies to it exactly as it did to the cloud account.
- [ ] **Backup discipline.** Part 16 is a procedure nobody owns yet.
- [ ] **Move the working copy out of OneDrive.** OneDrive syncing a live `.git` directory is a known
      corruption risk; GitHub is the backup now.
- [x] **Video** with the PC server — built, Part 14. Camera on the same Pi as the agent (3B+ or Zero 2 W).
- [ ] **Video on the real car:** the 4G run is done on the bench (14.9). What is left: the HTB
      shaper under a real uplink, WebRTC to a second tailnet device, the power budget with the camera
      running on the car's buck, and the keyframe
      interval (`INTRA`) under real loss — the bench had none to speak of.
- [ ] **Server-side video recording** (fMP4, 7 days) duplicates the car's `.ts` on purpose. Confirm
      it is still wanted, and that the PC has the disk for it.

---

## Part 20 — The Pi Zero 2 W as the car computer

The car module was designed on a 3B+. The team wants the **Zero 2 W** in the car instead: smaller,
lighter, a fraction of the power. This Part is the record of bringing it up on the bench on
**2026-10-11**, with the real CAN HAT, the real camera and the real 4G modem — what was done in what
order, what is different from the 3B+, and the numbers that say whether 512 MB is enough. It adds
nothing to the design rules; where it contradicts an older line in this manual, this Part, which was
measured, is the newer word.

**The verdict, on the bench:** it is enough. With the agent, the camera, the recorder, the uplink,
Tailscale and ModemManager all running, the Zero has **~155–165 MB of RAM to spare**, a load of
about 1 on four cores, `get_throttled=0x0` and 50–56 °C with no heatsink. It boots unattended four
times out of four, once of them on 4G alone. **Nothing here has been in the car.**

### 20.1 The order it was brought up in

Hardware last, one piece at a time, with the Pi powered **down** for every connection. Each stage
was proven before the next was attached (rule 7), which is why a failure was always one unknown.

| # | Stage | What proved it |
|---|---|---|
| 1 | Re-image: **Raspberry Pi OS Lite 64-bit (Trixie)** with hostname, user, SSH and Wi-Fi set in Imager | `uname -m` `aarch64`; 272 MB available at idle (Part 4.1) |
| 2 | `apt update && full-upgrade`; copy `car/` over; strip CRLF | `bash` finds every script |
| 3 | `config.txt` snippet (at the **end**) and reboot — no HAT yet | `dmesg`: `mcp251x … Probe failed, err=110` — expected |
| 4 | `sudo bash install.sh --bench --no-enable`, then `systemctl enable --now vcan0` | `install.sh finished all steps` |
| 5 | Tailscale, secret file, **server on the PC**, forger + agent on `vcan0` | MQTT connected; every measurement in InfluxDB |
| 6 | **Measure** (20.3, 20.4) | the go/no-go for the 512 MB, before any hardware |
| 7 | CAN HAT fitted | `MCP2515 successfully initialized`, `clock 6000000`; loopback self-test (5.2) |
| 8 | Two STM32 nodes on CANH/CANL | 4 510 frames in 10 s, 0 errors, all IDs in the DBC; agent on `can0` |
| 9 | Camera, 22-pin cable | `imx219` listed; recorder + SRT uplink; picture on the PC |
| 10 | 4G modem, `modem_setup.sh` | registered on LTE, `wwan0`, ping 26.6 ms |
| 11 | Everything at once over **4G only** | 14.9 and 20.4 |
| 12 | `gps_check.py` outdoors | fix in 40 s (7.2) |
| 13 | `sudo bash install.sh` **for real**, reboot, `boot_check.sh` | 20.5 |
| 14 | Power-cut gate, four boots | 20.5 |

Stage 6 is the one to keep when this is done again on another board. Stages 7–11 each added a
service or a cable and could have been blamed for a RAM problem; because the software-only
measurement was already in hand, none could.

### 20.2 What is different from the 3B+

| | Pi Zero 2 W | Pi 3B+ | Consequence here |
|---|---|---|---|
| RAM | **512 MB** (415 MB visible to Linux) | 1 GB | The budget in 20.3 *is* the design. Lite OS only (4.1) |
| Swap | `rpi-swap` zram ≈ RAM, already on | not compared | `zram-tools` is redundant and fails harmlessly (4.3) |
| USB | **one** micro-USB data port (OTG) | four USB-A | The modem needs a micro-USB OTG adapter into the port labelled `USB`; power goes in `PWR IN` (3.2) |
| Camera connector | 22-pin mini-CSI | 15-pin | The Zero camera cable (14.4) |
| Network | Wi-Fi only; no Ethernet | Wi-Fi + Ethernet | The bench is on Wi-Fi; the car uses the 4G modem either way |
| CPU | 4 × A53 @ 1 GHz | 4 × A53 @ 1.4 GHz | The agent takes ~16–19 % of one core (20.4) |
| Header, SPI0, GPIO | identical | identical | The CAN HAT, the GPIO map (3.3) and `config.txt` are unchanged |
| CMA (GPU memory) | 256 MB reserved by default (`CmaTotal 262144 kB`) | not compared | **Left alone** — the camera pipeline ran with it (`CmaFree` ~116 MB while idle), and changing it before measuring would risk the budget. `config.txt.snippet` has `cma-128` commented out for the day it is needed |

The 40-pin header, the MCP2515 overlay, the modem's USB composition, ModemManager, the agent, the
DBC and every systemd unit worked on the Zero **without modification**. The only changes this
bring-up produced are the ones listed in 20.6.

### 20.3 The RAM budget, measured

`free -m` "available", on a Zero with 415 MB total, at each stage:

| Stage | Available | |
|---|---|---|
| Fresh Lite, idle, SSH | **272 MB** | the starting point |
| Raspberry Pi OS **Desktop**, idle (what was on the card before) | ~124 MB | why it was re-imaged (4.1) |
| Agent + forgers on `vcan0`, 2 min, server on the PC over Wi-Fi | 211–215 MB | go/no-go for the software: passed |
| + the real CAN HAT and agent on `can0` | 220–223 MB | |
| + camera and recorder (no uplink) | 187–196 MB | |
| + the SRT uplink | 161–173 MB | |
| + Tailscale and ModemManager, all of it over 4G | **154–166 MB** | the loaded figure |
| + the session archive, and everything — video included — started by a fresh boot (139 s up) | 166 MB | agent 35 MB, load 1.45, 58 °C, `get_throttled=0x0` |
| After each unattended boot, agent only | 219–222 MB | |

The pass criterion used was **≥ 60 MB available**, no swap growth without bound, no OOM. It passed
with ~100 MB of margin to spare. The processes, at the loaded point:

| Process | Resident |
|---|---|
| `baja_agent.py` | 36–37 MB |
| recording `ffmpeg` | ~50 MB |
| uplink `ffmpeg` | ~61 MB |
| `rpicam-vid` | 19 MB |
| `tailscaled` | ~45 MB |

Swap sat at 8–25 MB used throughout and `journalctl -k` showed **zero** out-of-memory events in
every run. **The pass criterion is a measurement to repeat, not a guarantee:** the car will add
whatever it adds (a longer session grows the page cache and the spool; a second camera is not an
option), so repeat 20.4 with the final config before trusting 150 MB.

### 20.4 The other numbers

| | Measured |
|---|---|
| Agent CPU | 16–19 % of one core in steady state (≈ 25 % in the first seconds); load average 0.2–1.0 |
| CAN | ~400 frames/s, ~403 interrupts/s on `spi0.0`: ID 0x101/0x103/0x106 ≈ 100 Hz, 0x100/0x104 ≈ 50 Hz, 0x111 ≈ 2 Hz, 0x112 ≈ 1 Hz — all seven in the DBC, none of the retired IDs |
| Telemetry out | ~5 650 points/min after decimation (the agent sent 5 653 in 60 s, 14 860 in ~170 s) — none spooled, none dropped, with the video running |
| Video + telemetry over 4G | ~12.9 MB in 100 s ≈ **1 Mbit/s**, i.e. the ~360 MB/h of 14.2 |
| 4G | VIVO, LTE, RSSI −59 dBm, RSRP −94 dBm, signal 84–94 %, ping 26–48 ms |
| Temperature | 46–47 °C agent alone; 48–50 °C with video; 55.8 °C after an hour of video; 50–51 °C at the boot checks |
| Power | `get_throttled=0x0` in every sample, including with the modem and camera attached |

### 20.5 The gate: four unattended boots

Pull the power (no `shutdown`; an explicit `sync` first), put it back, touch nothing, wait two
minutes, run `boot_check.sh`. Four times; the fourth with the Wi-Fi radio off in NetworkManager
(20.7).

| | Boot 1 | Boot 2 | Boot 3 | Boot 4 (**4G only**) |
|---|---|---|---|---|
| `boot_check.sh` | BOOT OK | BOOT OK | BOOT OK | **BOOT OK** |
| Agent → MQTT connected | 52 s | ~51 s | ~52 s | ~51 s |
| GNSS fix after agent start | 35 s, HDOP 1.4 | 34 s, 3.5 | 29 s, 1.4 | 32 s, 3.6 |
| `can0` TX packets | 0 | 0 | 0 | 0 |
| Disk errors (ext4) afterwards | none | none | none | none |
| `get_throttled` | 0x0 | 0x0 | 0x0 | 0x0 |
| Available RAM | 220 MB | 219 MB | 222 MB | 221 MB |
| Path to the server PC | Wi-Fi | Wi-Fi | Wi-Fi | **carrier address, Wi-Fi 0 bytes** |
| Data arriving at InfluxDB | yes | yes | yes | yes — all eight measurements, ~1 900 IMU points in 2 min |

Every boot also showed one `failed` unit — `zramswap.service` (4.3) — and one warning — `baja-server`
does not resolve, because the bench server PC has another name (8.4). The clock-save fix, applied
between boots 3 and 4 and tested on a fifth cut, took the boot-time clock error from 2 h 20 min to
2 min 36 s (7.7).

### 20.6 What this bring-up changed in the repo

| Where | Change | Why |
|---|---|---|
| `car/install.sh` | puts `python-can >= 4.6` into `/usr/local` before cantools | Trixie's apt `python3-can` is "0.0.0" and killed the install (4.3) |
| `car/install.sh`, `car/config/` | `clock-save.sh`, `baja-clock-save.service`, `.timer`, `-shutdown.service`; enabled by `install.sh` | The boot clock was stuck at the first boot (7.7) |
| `car/tools/boot_check.sh` | accepts `<LISTEN-ONLY>`; new *clock* stage | A correct `can0` was reported as FAIL on Trixie (11.6) |
| `server/grafana/dashboards/baja-live.json` | the map panel's description ("fit to data" result) | 7.4; the centre stays on Poli-USP (Part 19) |
| `docs/MANUAL.md`, `docs/INIT.md`, `CLAUDE.md`, `README.md` | this Part and the pointers to it | |

On the Pi (not in the repo, by design): `/etc/baja-agent.yaml` has `mqtt.host` set to the server
PC's MagicDNS name, `/etc/baja-video.env` has `SRT_HOST` likewise, and `/etc/baja-agent.secret` holds
the `car1` password (mode 640). The originals are beside them as `*.orig`. The server PC's
`server/pc/.env` had `TAILSCALE_IP` changed to its own address (the old value was another PC's). Keep
any backup of that file **outside the repo**: `.gitignore` now also covers `server/pc/.env.*`, but a
copy with secrets does not belong next to the code at all.

### 20.7 What the gate does not cover

Be exact about this, because "BOOT OK" reads as more than it is:

- **The car.** Power from the buck converter (and what it does on a crank), vibration, EMI, the
  real CAN, the Pi in a sealed box in the heat. None of it.
- **Twenty cycles, and a read-only root.** Four boots on a writable ext4 root, with a `sync` before
  each cut — a cut without the `sync` was tried once (Part 11.7: no filesystem error), not twenty times (15.1).
- **The video at boot** is enabled (`video.sh boot live`) and came back by itself after one power cut,
  with the picture on the server (14.6). That boot was on Wi-Fi; a long session with video at boot,
  and the 4G data it costs, was not run.
- **The 4G-only boot** was done by switching the radio off in NetworkManager and cutting power once.
  It proves the chain comes up with no Wi-Fi *present* and the Pi reachable over Tailscale. It was on
  a good cell next to a window, not under a roll cage at a rural track.
- **A real server.** The server was a team member's PC, on that member's personal Tailscale account
  (8.2), not the team's `baja-server`.
- **The clock** wakes up wrong by the off-time (7.7); an RTC was not fitted then (it was on
  2026-12-02, 7.7.3).
- **GPS at speed.**

#### The 4G-only boot, as a method

```bash
# arm the way back first, then turn the radio off in NetworkManager (it persists across the cut):
sudo systemd-run --on-active=15min --unit=wifi-failsafe nmcli radio wifi on
sudo nmcli radio wifi off
sudo sync
# cut the power; put it back; reach the Pi over Tailscale (ssh <user>@100.x) after ~2 min
```

and then, to make the result a *test* rather than a hope: `nmcli radio wifi` says `disabled`;
`wlan0` has no address and its rx/tx stay at 0 in `/proc/net/dev`; `ip route show default` lists
only `wwan0`; `tailscale ping <server>` answers via the *carrier's* address; `boot_check.sh` is `BOOT OK`;
data is arriving. Afterwards `sudo nmcli radio wifi on`. The first attempt at this (an `rfkill` block
at boot) passed every check except the one that mattered, because NetworkManager unblocked the radio
— see 6.4.

### 20.8 Following a boot, from the PC

Over SSH, or the Tailscale address when there is no LAN:

```bash
sudo /opt/baja/boot_check.sh                                        # the one command
journalctl -u baja-agent -b | grep -E 'CAN bus open|MQTT connected|GNSS fix|points_sent'
journalctl -t baja-modem -b                                         # the modem's story
vcgencmd get_throttled; vcgencmd measure_temp; free -m              # health, RAM
ip -s link show can0                                                # RX moving, TX 0
tailscale status; tailscale ping <server>                           # the path
```

and on the server, that the data is landing:

```bash
docker compose -f docker-compose.pc.yml logs --since 2m mediamtx | grep -E 'publishing|WebRTC'
```

with the dashboard (*Baja – Live*, `http://<server>:3000`) as the last word: the `link` stat turns
`online`, the charts move, the Camera panel shows a picture once `video.sh live` is on.

### 20.9 Things this bring-up found that are not about the Zero

They are in the Parts they belong to; collected here because they would have bitten a 3B+ too:

| Finding | Where |
|---|---|
| The stale boot clock: `timesyncd` replaced by `chrony`, so nothing refreshed the file systemd uses at boot | 7.7 |
| `boot_check.sh` FAILed a correct `can0` on iproute2 6.x | 11.6 |
| `pip install cantools` fails on Trixie (`python3-can` 0.0.0) | 4.3 |
| Two checkouts of the server stack on one PC share a compose project name and silently replace each other | 9.4b |
| `TAILSCALE_IP` in a copied `.env` is another machine's address: black video from other devices | 9.4b |
| Machines on different Tailscale accounts cannot see each other | 8.2 |
| `rfkill` cannot force a Wi-Fi-less boot; NetworkManager undoes it | 6.4 |
| "Fit to data" cannot follow a stationary car on Grafana 11.1.0 | 7.4 |
| `video.sh live` is not boot-persistent | 14.6 |
| cloud-init rewrites `/etc/hosts` | 4.1 |

---

## Appendix A — File map

Everything under `_old/` is reference only. Everything else is live.

```
CLAUDE.md             project context for a new session (or a new AI)
README.md             the 60-second orientation
docs/
  MANUAL.md           >>> THIS FILE — the only instruction document <<<
  Arquitetura-Telemetria-Poli-Baja.pdf

car/                  runs in the vehicle
  baja_agent.py         the agent
  baja.dbc              v0.3 — the rear module, IDs 0-4 (2026-10-12)
  baja_bench.dbc        v0.2 — what the STM32 bench nodes and can_forge speak
  install.sh
  config/
    agent.yaml          production: can0, Tailscale host, 1 GB spool
    agent.local.yaml    bench: vcan0, relative DBC, /tmp spool
    can0.service        brings up can0 listen-only at boot
    vcan0.service       recreates vcan0 at boot — bench only
    baja-agent.service
    baja-modem.service  powers the HAT on at boot (PWRKEY) and dials
    modem-boot.sh       what that unit runs — Part 11.6
    link-watchdog.{sh,service,timer}
    config.txt.snippet  the mcp2515 overlay — Waveshare HAT, 12 MHz; check oscillator=
    baja-video.env      camera tuning -> /etc/baja-video.env, written once — Part 14
    baja-video.sh       record (camera -> .ts + loopback) | uplink (loopback -> SRT)
    baja-video.service  the recorder;  baja-video-uplink.service  the uplink
    baja-tc.sh          HTB on tailscale0: MQTT first, video last — Part 14.7
    clock-save.sh       writes the time to disk so the boot clock wakes near the truth — Part 7.7.2
    baja-clock-save.{service,timer}   runs it every minute
    baja-clock-save-shutdown.service  and once at a clean shutdown
  tools/
    can_forge.py        DBC -> realistic frames -> vcan0
    gps_forge.py        a synthetic lap -> udp -> the agent's gps thread — Part 7.3b
    agent_selfcheck.py  reader-thread check: no vcan, no broker, 2 s
    fake_publisher.py   synthetic line protocol straight to a broker, GPS included
    modem_setup.sh      guided 4G bring-up with gates
    gps_check.py        "does GNSS work on this Pi?" with a gate — Part 7.2
    gps_selfcheck.py    the GPS parsing + reader thread, no hardware, 2 s
    boot_check.sh       one command that answers "did everything come up?"
    autostart.sh        turn boot-time autostart on/off — Part 11.6
    video.sh            the camera: status | live | record | off | boot … — Part 14.6
    session_export.py   list | verify | export the on-card session archive — Part 11.7
    archive_selfcheck.py  the archive and that tool, no hardware, ~10 s — Part 11.7
  firmware/           two STM32F103 bench CAN nodes — Part 12.6
    Core/Src/baja_frames.c  DBC packing + can_forge's lap, plain C, no HAL
    Core/Src/baja_node.c    CAN, schedule, role jumper, B's clock sync, LED
    Core/Inc/baja_frames.h  baja_node.h
    host/frames_selfcheck.py  proves both on a PC: cantools, can_forge, stub HAL
    host/frames_host.c  node_sim.c  stub/main.h   what the self-check compiles

server/
  pc/                 >>> THE SERVER IN USE <<<
    docker-compose.pc.yml   Mosquitto + Telegraf + InfluxDB + Grafana + MediaMTX
    mediamtx.pc.yml         the camera: SRT in, WebRTC/HLS out — Part 14
    mosquitto.pc.conf       auth + ACL, no TLS (Tailscale provides it)
    telegraf.pc.conf        two inputs: line protocol, and the LWT as `link`
    setup.sh                creates the MQTT accounts; fills TAILSCALE_IP
    .env.example
  dev/                bench stacks
    docker-compose.mqtt.yml   broker only — the light bench
    docker-compose.dev.yml    the four-container rehearsal
    mosquitto.dev.conf  telegraf.dev.conf
  grafana/            THE dashboard definition — shared by pc/ and dev/
  influx/
    provision.sh        --pc (default) | --dev
    backfill.sh         for backfills older than the task's 6 h lookback
    tasks/downsample-1s.flux
  mosquitto/acl       per-car write scope, read-only `pit` — shared

dashboard/            Streamlit app that reads MQTT directly
  app.py                live panels, the Track tab, Explore, health
  gps_plot.py           session path -> PNG, in metres, offline — Part 7.4

_old/                 REFERENCE ONLY — see _old/README.md
  docs/                 the six superseded guides
  server/               the Oracle stack: compose, CA setup, caddy, mediamtx,
                        oracle bootstrap + A1 retry, micro variant
  car/config/           the ORIGINAL video design (Oracle era) -- superseded by Part 14
```

## Appendix B — The Oracle path, and why it was not taken

The server was designed as an Oracle Cloud Always Free instance: `VM.Standard.A1.Flex`, 2 OCPU /
12 GB, São Paulo, with Caddy terminating TLS for Grafana, a private CA for MQTT, MediaMTX for video,
and both of Oracle's firewalls opened. All of that machinery is still in the repo and still correct.

All of it now lives under **`_old/server/`**, moved out of the way on 2026-08-31 so that `server/`
contains only what is actually run.

It was abandoned for one reason: **there was no capacity.** `Out of host capacity`
at 2 OCPU / 12 GB, and again at 1 OCPU / 6 GB. `sa-saopaulo-1` has exactly **one** availability
domain, so the console's "try a different availability domain" is not advice you can act on, and
Oracle's own community forum has reports of retry scripts running for days in that region without
success. The home region cannot be changed after signup, and Always Free compute exists only in the
home region.

What was built before that decision, and is worth keeping if anyone revisits cloud hosting:

- `_old/server/docker-compose.yml` — the full six-container stack, all images multi-arch
- `_old/server/setup.sh` — generates the private MQTT CA (with `DNS:mosquitto` in the SAN, which
  Telegraf needs) and the accounts
- `_old/server/oracle/bootstrap.sh` — Docker, swap, persisted iptables including the two UDP ports
- `_old/server/oracle/a1-retry.sh` — retries the instance launch until capacity appears, and stops
  on any error that is *not* a capacity error
- `_old/server/docker-compose.micro.yml` — a broker-only variant for `VM.Standard.E2.1.Micro`
  (1/8 OCPU, 1 GB), written when A1 was full. Not used, but it is the right shape if you ever want
  a public broker with the database elsewhere.
- `_old/server/caddy/`, `_old/server/mediamtx/`, `_old/server/telegraf/`,
  `_old/server/mosquitto/mosquitto.conf` — TLS termination, video, and the 8883 broker config

**If the team wants an always-on public server later**, the honest options are a paid VPS in São
Paulo (~US$5–7/month, runs `_old/server/docker-compose.yml` unchanged once moved back) or
retrying A1. Nothing on the car
changes either way — that is the whole return on making the payload line protocol and the transport
plain MQTT.

---

## Appendix C — The custom carrier board

`_old/docs/hardware-stack-design.md` specifies a 4-layer carrier PCB that would collapse the stack into three
boards with no flying wires: MCP2518FD, an M.2 key-B socket for the modem, integrated power, and
pogo pins to the Pi's USB test pads.

**It is a rev-2 project and it is deliberately not started.** Its own §8 says why: a PCB spun before
the software is proven solves the wrong problems — wrong connector count, wrong GPIO assignments, a
rail sized for a guessed load. Realistic timeline is ~3 months to a board you would trust at
competition, and it assumes a rev 2 from the start.

Read it when the perfboard version has run in the car and told you what it actually needs.

---

## Sources

**Hardware**
- [Waveshare SIM7600G-H 4G HAT (B) wiki](https://www.waveshare.com/wiki/SIM7600G-H_4G_HAT_(B))
- [SIMCom SIM7600G/G-H Hardware Design](https://simcom.ee/documents/SIM7600E/sim7600g_sim7600g-h_hardware_design_v1.00.pdf) — the ~2 A transmit peak
- [Revisiting the SIM7600G-H 4G HAT using Bookworm — WimsWorld](https://wimsworld.wordpress.com/2023/12/21/revisiting-the-sim7600g-h-4g-hat-using-bookworm/)
- [rpi-firmware overlays README — mcp2515 parameters](https://github.com/Hexxeh/rpi-firmware/blob/master/overlays/README)
- [Raspberry Pi Forums — MCP2515 with Pi Zero 2 W](https://forums.raspberrypi.com/viewtopic.php?t=382073)

**Server and cloud**
- [Oracle — Always Free resource reference](https://docs.oracle.com/en-us/iaas/Content/FreeTier/resourceref.htm) — 2 OCPU / 12 GB A1; E2.1.Micro at 1/8 OCPU and 1 GB
- [Oracle — Regions and Availability Domains](https://docs.oracle.com/en-us/iaas/Content/General/Concepts/regions.htm) — `sa-saopaulo-1` has one AD
- [Oracle Cloud Customer Connect — A1 out of capacity in sa-saopaulo-1](https://community.oracle.com/customerconnect/discussion/949983/cannot-upgrade-free-tier-to-payg-a1-flex-out-of-capacity-in-sa-saopaulo-1-for-3-days)
- [InfoQ — Oracle quietly halves Free Tier Ampere A1 limits](https://www.infoq.com/news/2026/07/oracle-cloud-free-tier-limits/)

**Video, if it is ever picked up**
- [MediaMTX — SRT-specific features](https://mediamtx.org/docs/usage/srt-specific-features)
- [MediaMTX — WebRTC / WHIP / WHEP](https://github.com/bluenviron/mediamtx/discussions/5386)
