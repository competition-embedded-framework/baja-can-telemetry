# Poli Baja — CAN Telemetry Module

**English** · [Português](README.pt-BR.md)

> Open-source **CAN bus telemetry and data acquisition** for **Baja SAE** and **Formula SAE / Formula
> Student** cars: Raspberry Pi in the car, 4G uplink, MQTT → InfluxDB → Grafana live dashboard in the
> pit, with lap timing, GPS track map, video and alerts. Reference application of the
> [**Embedded Design Framework for Competition Vehicles**](https://github.com/competition-embedded-framework/embedded-design-framework)
> (undergraduate thesis, Escola Politécnica – USP, 2026).

CAN bus telemetry for the Poli Baja car. A Raspberry Pi in the vehicle (a **Zero 2 W**, or a 3B+)
reads the bus listen-only, decodes it against a DBC, decimates, and publishes over 4G to a team PC — where
Mosquitto, Telegraf, InfluxDB and Grafana turn it into dashboards the pit can watch.

Built for a student team: cheap, reproducible, and designed to survive a rural track with no Wi-Fi
and a link that drops.

---

## Start here

**[`docs/MANUAL.md`](docs/MANUAL.md) is the only instruction document.** Build, run and debug, in
bring-up order, with a gate at the end of every part.
**[`docs/INIT.md`](docs/INIT.md)** is the setup checklist for both machines — what you do once, what
you do every session, and what you no longer do at all. It points into the manual for every step.

| If you are… | Go to |
|---|---|
| New to the project | Part 1, then Part 12 — you can prove the whole software chain in an evening with no car, no CAN hardware and no modem |
| Setting up a fresh PC or a fresh SD card | [`docs/INIT.md`](docs/INIT.md) |
| Setting up the server | Part 9, or [INIT §A](docs/INIT.md#a-server-pc--first-time) |
| Wiring the car module | Parts 3–5 |
| Standing at a track with something broken | Part 18, or [INIT §F](docs/INIT.md#f-when-initialization-does-not-take) |
| Deciding whether to trust it, or repeating the tests | [`docs/VALIDATION.md`](docs/VALIDATION.md) |

### The five commands you will actually type

| I want to… | Command | Where |
|---|---|---|
| Start the server | `docker compose -f docker-compose.pc.yml up -d` | PC, `server/pc/`, Git Bash |
| Know if the Pi came up | `sudo /opt/baja/boot_check.sh` | Pi — [Part 11.6](docs/MANUAL.md) |
| **Turn autostart off** | `sudo /opt/baja/autostart.sh off` | Pi — bench work, rewiring |
| **Turn autostart back on** | `sudo /opt/baja/autostart.sh on` | Pi — **before the car goes out** |
| See what the Pi will do at the next boot | `sudo /opt/baja/autostart.sh` | Pi |
| Know if GPS is working | `sudo /opt/baja/gps_check.py` | Pi, **outdoors** — [Part 7.2](docs/MANUAL.md) |
| Send the camera to Grafana (or stop it) | `sudo /opt/baja/video.sh live` (`record`, `off`) | Pi — ~360 MB/h of 4G, [Part 14](docs/MANUAL.md) |
| See, check and export the session backups | `python3 /opt/baja/session_export.py list` (`verify`, `export`) | Pi, or the PC after an `rsync` of `/data/sessions` — [Part 11.7](docs/MANUAL.md) |

`on`/`off` change the **next boot**; `start`/`stop` change **right now**; `--now` does both. The
script prints both states every time, because mixing those two up is how a Pi that "was turned off"
starts publishing in the pit lane — and how a car that "was turned on" records nothing all session.

**In the car, there is nothing to type.** Switch it on: `can0` comes up listen-only, the 4G HAT gets
its PWRKEY pulse, the agent starts and spools whatever it cannot send yet. Part 11.6.

The manual mentions an `_old/` folder of superseded guides; it is not part of this public copy.

---

## How it fits together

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

**The MQTT payload is InfluxDB line protocol.** Telegraf parses it natively, so there is no glue
code anywhere — and the Streamlit bench dashboard parses the same bytes itself in ~120 lines with
no database at all.

Two consequences worth knowing before you change anything:

- **There is no TLS, deliberately.** Tailscale is WireGuard: the transport is already encrypted and
  authenticated, and the broker is not reachable from the internet. MQTT passwords and the ACL are
  still enforced — Tailscale decides *which machines* reach the port, the ACL decides *what each
  account may do*. Part 8 of the manual.
- **The server is not always on, and that is the design.** The agent spools to the SD card and
  backfills at the original timestamps, so a test day with the PC switched off is captured in full.

---

## Layout

```
docs/MANUAL.md        the manual
docs/INIT.md          setup checklist for both machines — pointers into the manual
docs/VALIDATION.md    bench validation report: 23 tests, method, results, what is not covered
CLAUDE.md             project context for a new session

car/                  runs in the vehicle — agent, DBC, systemd units, forging tools
server/pc/            THE SERVER: compose, mosquitto + telegraf + mediamtx conf, setup.sh
server/dev/           bench stacks — broker-only, and the four-container rehearsal
server/grafana/       the dashboard definition, shared by both stacks
server/influx/        provision.sh, backfill.sh, the downsample task
server/mosquitto/acl  per-car write scope, read-only `pit` account
dashboard/            Streamlit app that reads MQTT directly — bench and pit tool

_old/                 reference only (not in this public copy — kept in the team's private repo)
```

---

## The short version

**Server, once:**

```bash
cd server/pc
cp .env.example .env && $EDITOR .env      # secrets: openssl rand -base64 24 | tr -d '/+='
./setup.sh
docker compose -f docker-compose.pc.yml up -d
cd .. && ./influx/provision.sh
```

**Bench, no car needed:**

```bash
# on the Pi -- sudo bash install.sh --bench makes vcan0 survive a reboot
cd ~/Telemetria/car
python3 tools/can_forge.py --channel vcan0 &   # the bus:      rpm, speed, brakes, IMU, battery, fuel
python3 tools/gps_forge.py &                   # the position: a synthetic lap, since indoors has no fix
python3 baja_agent.py config/agent.local.yaml
```

Two forges, because position does not ride on the CAN bus on this car — it comes from the modem's
GNSS, and a GNSS module indoors never gets a fix. `gps_forge.py` feeds the agent's GPS thread over
loopback instead ([Part 7.3b](docs/MANUAL.md)). Leave it out and everything still runs; the map
just stays empty, and the agent says so after ten seconds.

If you are running the agent by hand like that, turn the packaged one off first so the two are not
competing for the spool: `sudo /opt/baja/autostart.sh off --now`.

Grafana on `http://baja-server:3000` from any device on the tailnet.

Use **Git Bash** on Windows for all of it. `cmd` ignores single quotes and PowerShell strips the
inner double quotes from native-command arguments, which turns a Flux query into
`undefined identifier telemetry` — a failure that reads exactly like an empty database.

---

## Design rules

1. **CAN is listen-only.** The module can never disturb a bus the drivetrain depends on.
2. **Local disk is the source of truth; the network is best-effort.** This is what makes a
   part-time server acceptable.
3. **Everything is outbound-initiated.** Carrier CGNAT means nothing can connect *to* the car.
4. **Telemetry outranks video.** If the link degrades, the picture starves, not the data.
5. **Record video as `.ts`, never `.mp4`.** TS segments survive an abrupt power cut.
6. **Read-only root.** SD corruption on power loss is the #1 field failure.
7. **Prove each stage before adding the next.**

If a change violates one of these, say so rather than working around it.

---

## Status

The full software chain is proven end to end against forged CAN frames, including the database and
the outage-and-backfill behaviour. `server/pc/` is running and Tailscale is up on both machines.

**On 2026-10-11 the Pi Zero 2 W was brought up on the bench with the real CAN HAT (fed by two STM32
nodes), the real camera and the real 4G modem**, and passed four unattended power-cycle boots —
one of them on 4G only, Wi-Fi off — with ~155–165 MB of its 512 MB to spare while everything ran,
including video. [Part 20](docs/MANUAL.md) has the numbers and, as importantly, what that does *not*
cover: **nothing has been validated on the real car**. The bench Pi now has a DS3231 RTC on software
I²C (since 2026-12-02), so the first minute of a boot is no longer stamped with the off-time (Part 7.7.3).

**Validation (1–5 December 2026):** 23 bench tests of the complete module and pit station, all
passed — CAN loss and jitter, power and boot, power cuts, link loss over 4G, two 4.5-hour sessions
with zero data lost, latency, video, and ISO 16750-2 supply tests (9–16 V, slow ramps, reverse
polarity, CAN shorts). Method, numbers and limits: [`docs/VALIDATION.md`](docs/VALIDATION.md).

**Still open:** `car/baja.dbc` (v0.3) is the car's real sensor set, but the `rates:` table in
`agent.yaml` is a starting point — every number in it is a bandwidth decision to revisit on a real
track. Full list in Part 19 of the manual.

## Related repository

This system was developed by applying a design framework for embedded electronics in competition
vehicles — seven phases, requirement traceability, decision records and artifact templates. The
framework and the thesis are in
**[competition-embedded-framework/embedded-design-framework](https://github.com/competition-embedded-framework/embedded-design-framework)**.
If you want to build a similar system for your team, start there for the process and here for the
implementation.

## How to cite

Use the **"Cite this repository"** button on GitHub (from [`CITATION.cff`](CITATION.cff)), or:

> GUTIRREZ, Calebe Mignella; TIBANA, Rodrigo Massao. *Desenvolvimento e aplicação de um framework de
> projeto para sistemas eletrônicos embarcados em veículos de competição*. Trabalho de Formatura
> (Engenharia Elétrica) — Escola Politécnica, Universidade de São Paulo, São Paulo, 2026.

## Authors

Built by the Poli Baja telemetry team:

- **Calebe Mignella Gutirrez** — [CalebeMG](https://github.com/CalebeMG)
- **Rodrigo Massao Tibana** — [massaotibana](https://github.com/massaotibana)

This public repository starts from a clean snapshot of the team's private repository (branch
`dbc-v03`, commit `8b399fa`, 2026-12-05); the full development history stays there.

This system is the reference application of the undergraduate thesis *"Development and application of
a design framework for embedded electronic systems in competition vehicles"* (Escola Politécnica da
Universidade de São Paulo, 2026; advisor: Prof. Dr. Renato Machado Monaro).

## License

MIT — see [LICENSE](LICENSE).
