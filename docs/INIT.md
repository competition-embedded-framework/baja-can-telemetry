# Initialization — the server PC and the car Pi

> **This is a checklist, not the instructions.** `docs/MANUAL.md` is the single instruction
> document for this project and it **wins wherever the two disagree**. Every step below names the
> Part that owns it — go there when a step surprises you, fails, or you want to know why it is
> there at all. What this file adds is *sequence* and *scope*: what you do once per machine, what
> you do on a test day, and what you no longer do at all.

---

## 0. The shape of it

Initialization is a **one-time act on each machine**. After it, a test day costs one command on the
PC and none on the Pi.

| | First time | Every session afterwards |
|---|---|---|
| **Server PC** | §A — ~30 min, most of it waiting for Docker | `docker compose -f docker-compose.pc.yml up -d`, or nothing at all if Docker Desktop starts on sign-in |
| **Car Pi** | §C — ~45 min, once per SD card | **Nothing.** Switch it on. Part 11.6 |

That asymmetry is deliberate. The PC is a machine a human is sitting at; the Pi is switched on by a
battery isolator at a track with no Wi-Fi, and anything it needs a human to type is a thing that
will not happen.

**Which Pi.** §C works for a **Pi Zero 2 W** and a **3B+**. The Zero 2 W is the one being taken to the
car and the one gated on the bench (2026-10-11); its differences — 512 MB, the OTG adapter, the 22-pin
camera cable, what to measure — are in **Part 20**, and the steps below carry a *Zero 2 W* note where
they change.

**Do the PC first.** Not because the Pi depends on it at boot — it does not, it spools to disk and
backfills (design rule 2) — but because §A9 proves the whole server chain with synthetic data
before the Pi exists as a variable. If the fake publisher draws a trace and the Pi later does not,
the fault is the Pi, its config, or the link between them. That halves the search space for free,
and it is the single highest-value habit in this project.

**Use Git Bash on Windows for every command in §A.** `cmd` ignores single quotes and PowerShell
strips the *inner* double quotes out of native-command arguments, which turns `bucket:"telemetry"`
into `undefined identifier telemetry`. Three separate failures on this project came from that.

---

## A. Server PC — first time

### A1. Prerequisites

| | |
|---|---|
| OS | Windows, with **Docker Desktop** (WSL2 backend) and **Git Bash** |
| Accounts | The **team** Tailscale account and the `Poli-Baja-org` GitHub org — not personal ones |
| Disk | A few GB. InfluxDB keeps raw for 30 days and 1 Hz forever |

The account point is not bureaucracy. The team must outlive its members: a server that only one
person can log into stops being a team asset the day they graduate. §G lists what has to be handed
over.

```bash
git clone git@github.com:Poli-Baja-org/Telemetria_Rasp.git
cd Telemetria_Rasp
```

### A2. Tailscale — Part 8.2, 8.3

1. Install from `tailscale.com/download`, sign in with the **team** account.
2. Admin console → Machines → rename this machine to **`baja-server`**.
3. Admin console → DNS → **enable MagicDNS**. Without it `baja-server` does not resolve and you
   end up hard-coding `100.x.y.z` into the agent config, which then survives exactly until the PC
   is reinstalled.
4. Admin console → Machines → this machine → **Disable key expiry**. Do it now. The default
   expires the node's key after ~6 months, the device drops off the tailnet silently, and the
   failure arrives without warning, months later, looking exactly like a dead modem.

### A3. Docker Desktop

Settings → General → **Start Docker Desktop when you sign in**. Every service in
`docker-compose.pc.yml` carries `restart: unless-stopped`, so with that box ticked the whole stack
comes back after a reboot with nobody doing anything. That is the PC half of "it just comes up".

The first `docker compose up` triggers a Windows firewall prompt. **Allow it on private networks** —
without it nothing reaches the broker, and the symptom is a connection timeout that looks like a
network fault anywhere else in the chain.

### A4. Secrets — `server/pc/.env`

```bash
cd server/pc
cp .env.example .env
```

Fill in the six secrets. Generate each one with:

```bash
openssl rand -base64 24 | tr -d '/+='
```

**The `tr` is load-bearing.** A raw base64 secret can contain `/`, `+` or `=`, and those break
`.env` parsing, YAML quoting and `mosquitto_passwd` in three different and unhelpful ways. Keep
every secret alphanumeric.

Leave **`GRAFANA_INFLUX_TOKEN` blank** — it falls back to the admin token until §A8 replaces it
with a scoped one.

`.env` is gitignored and **this is the only copy that exists**. Back it up somewhere the team
controls (§G). Losing it does not lose the data, but it does mean re-provisioning every account.

### A5. Accounts — before you start anything

```bash
./setup.sh          # creates the three MQTT accounts in ./passwd
```

Order matters here. If `docker compose up` runs first, Docker creates a **directory** called
`passwd` where the bind mount expected a file, and Mosquitto then fails with a config error that
says nothing about the real cause. `setup.sh` detects that and tells you how to undo it, but not
doing it is faster.

It also refuses to run on a `.env` that is still byte-identical to the template. That guard exists
because the failure it prevents is silent and unrecoverable: `docker compose` would read the blank
values and initialize InfluxDB's volume with an **empty admin token**, and `DOCKER_INFLUXDB_INIT_*`
applies on a volume's *first boot only* — fixing `.env` afterwards does not fix the database.

### A6. Start the stack

```bash
docker compose -f docker-compose.pc.yml up -d
docker compose -f docker-compose.pc.yml ps      # five services, all up
```

Five: Mosquitto (1883, 8083), Telegraf, InfluxDB (8086), Grafana (3000), and MediaMTX for the
camera (8890/udp in, 8889 + 8189 out — Part 14.3). No Caddy, no TLS — Part 8 explains why the
tailnet makes those unnecessary rather than merely skipped.

### A7. Build the database — Part 9.2

```bash
cd ..
./influx/provision.sh --pc
```

`--pc` is the default; it is written out here so nobody wonders. The script creates both buckets
with the right retentions, **runs the downsampling Flux as a plain query before registering it as a
task** — a task that fails silently is worse than one that never existed — registers it only if
that succeeded, and mints two scoped read-only tokens.

> **Both verification checks will print `EMPTY` at this point, and that is correct.** Nothing has
> published a single point yet. What proves this step is that the Flux compiled and two tokens
> appeared. The checks earn their keep when you rerun the script with data flowing.

**Save both tokens now — InfluxDB will not show them again.** `baja-grafana` goes into `.env` in
the next step; `baja-readonly` is the one you hand to a subteam that wants to query from pandas.

### A8. Rotate the Grafana token — Part 9.2c

Put the `baja-grafana` token into `server/pc/.env` as `GRAFANA_INFLUX_TOKEN=`, then:

```bash
docker compose -f pc/docker-compose.pc.yml restart grafana
```

Until you do, the Grafana datasource is running on the **admin** token — the one that can delete
every bucket you own. It works perfectly, which is exactly why it is easy to leave.

### A9. Prove the server alone — Part 9.2b

```bash
pip install paho-mqtt
python car/tools/fake_publisher.py --host localhost --port 1883 --no-tls \
  --user car1 --password "$(grep '^MQTT_CAR1_PASSWORD=' server/pc/.env | cut -d= -f2-)"
```

That reads the password out of `.env` instead of asking you to paste it, which is the house rule:
a command you can run is better than a command you have to fill in.

Leave it for a minute, open `http://localhost:3000`, and watch the six panels fill. With it still
running, rerun `./influx/provision.sh --pc` — the raw check should now say `ok`.

### Gate ✅ — the PC is initialized

- `docker compose ps` shows four services up
- `provision.sh` printed two tokens and validated the task
- The fake publisher draws a moving trace in Grafana, **with no Pi involved**
- Grafana still works after the token rotation
- `http://baja-server:3000` opens from a phone on the tailnet

---

## B. Server PC — every session

```bash
cd server/pc
docker compose -f docker-compose.pc.yml up -d
docker compose -f docker-compose.pc.yml ps
```

With Docker Desktop starting on sign-in, even that is usually already done. Then Grafana at
`http://baja-server:3000` from anything on the tailnet.

**If the PC is staying home, that is a supported way to run** — Part 13.2. The agent spools to the
SD card and backfills at the original timestamps when the Pi next reaches the broker. Two
consequences: size the spool for the longest the server will be off (1 GB ≈ 20 h at measured
rates), and afterwards run `server/influx/backfill.sh --pc <range>` over the session, because the
downsample task only looks back six hours and your data will be older than that.

---

## C. Car Pi — first time

### C1. Image the card — Part 4.1

**Raspberry Pi OS Lite (64-bit), Trixie.** In Raspberry Pi Imager, open the gear **before writing**
and set hostname, user, SSH key and Wi-Fi. The first bench Pi is `baja-pi3`, user `pi`;
the Zero 2 W bench Pi is `baja-zero`, user `pi`.

*Zero 2 W:* **Lite only.** The Desktop image leaves ~124 MB of 415 MB free at idle; Lite leaves ~270 MB
(Part 4.1). Re-image rather than trying to trim a Desktop install.

### C2. `/boot/firmware/config.txt` — Part 4.2

Append `car/config/config.txt.snippet` **at the end of the file**, and **check `oscillator=`
against the crystal on your CAN board** — 12000000 on the Waveshare RS485 CAN HAT; the snippet
lists the others. Getting it wrong produces no error at all — just a bus that never sees a frame,
which you will spend an evening blaming on wiring. After the reboot, Part 5.2's `clock` check
settles it.

*Zero 2 W:* it is fine to do this **before the HAT is fitted**. `dmesg` then says `mcp251x … Probe
failed, err=110` — the driver correctly finding nothing — and, with the HAT on, `MCP2515 successfully
initialized` and `clock 6000000`. Power the Pi down to fit it.

### C3. Get the repo onto the Pi

Two ways, and the trade-off is real. **Cloning** is one command per update and gets file modes and
line endings right by construction. **WinSCP** needs no git on the Pi and lets you push a single
edited file mid-debug, which is genuinely convenient — at the cost of three settings you have to
get right once.

Either way, the three things that go wrong are always the same: the **executable bit**
(`sudo: ./install.sh: command not found` on a file that is plainly there), **CRLF line endings**
(`/bin/bash: no such file or directory` for an interpreter that plainly exists), and a
**partial copy** (a new `install.sh` and none of the new scripts it installs).

#### Option 1 — clone

```bash
# on the Pi
git clone https://github.com/Poli-Baja-org/Telemetria_Rasp.git ~/Telemetria
# afterwards, to update:  cd ~/Telemetria && git pull
```

Commit the shell scripts with the exec bit recorded — git on Windows does not track it, so do it
once in the index and it is right on every clone forever:

```bash
# on the PC, once
git update-index --chmod=+x car/install.sh car/tools/*.sh car/config/*.sh
```

#### Option 2 — WinSCP

Three settings, then one habit.

| Setting | Where | Why |
|---|---|---|
| Transfer mode **Automatic** (or Text) | Transfer settings → Transfer mode | Converts CRLF → LF on the way up. In Binary mode the CR survives and kills every shebang. |
| **Set permissions `0755`** | Transfer settings → Upload options | Restores the executable bit Windows never had. |
| **Preserve timestamp** off is fine either way | Transfer settings | Only matters for `.env` — see the incident in Part 9. |

The habit: **synchronize the directory, do not drag single files.** Right-click `car/` → Synchronize
→ Remote, with `.git/`, `.venv/` and `_old/` in the exclusion mask. Pushing one file at a time is
how you end up with a new `install.sh` and no `tools/autostart.sh`.

If a transfer has already gone wrong, this fixes it in place:

```bash
cd ~/Telemetria
sed -i 's/\r$//' car/install.sh car/config/*.sh car/tools/*.sh
chmod +x car/install.sh car/config/*.sh car/tools/*.sh
```

And you can always sidestep the exec bit entirely with `sudo bash install.sh` — bash does not care
whether the file is executable, only that it can read it.

`install.sh` defends against all three: it **checks every file it needs before doing anything** and
names all the missing ones at once, and it installs each script into `/opt/baja` through
`sed 's/\r$//'` with an explicit `chmod 0755`. The one thing it cannot repair is itself, before it
runs.

### C4. Install — Part 11.3

```bash
cd ~/Telemetria/car
sudo bash install.sh            # the car module (bash, not ./install.sh: see C3)
sudo bash install.sh --bench    # a bench Pi: also brings vcan0 back after a reboot
```

It installs the packages (including `cantools`, which is PyPI-only and needs
`--break-system-packages`, and a current `python-can` first because Trixie's is "0.0.0" — Part 4.3),
the agent, the scripts and the units, sets up zram, chrony and the hardware watchdog, and then
**enables** `can0`, `baja-agent`, `baja-modem`, `link-watchdog.timer` and the `clock-save` timer
(Part 7.7) for the next boot.

*Zero 2 W:* expect one warning — `zramswap did not start. Harmless` — because Trixie's `rpi-swap`
already owns the zram device (Part 4.3). That is the only one.

It enables rather than starts them on purpose: at this point `/etc/baja-agent.secret` does not
exist yet, and starting the agent only fills the journal with `Not authorized`.

### C5. Tailscale — Part 8.2

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up --ssh --hostname baja-car1 --timeout=600s
```

Same team account — **the same account as the server PC**, because machines on different accounts
are in different tailnets and cannot see each other (Part 8.2). It prints a login link that a person
has to open; re-run if the 10 minutes lapse. Then **disable key expiry on this machine too** in the
admin console — the same six-month time bomb as §A2, and on a car that lives in a workshop it goes
off unattended.

While a 3B+ and a Zero both exist on the tailnet, give them different hostnames
(`--hostname baja-car1-zero`), and let only one publish as `car1` at a time.

`--ssh` gives you `ssh <user>@baja-car1` from any team laptop anywhere, which you will want the
first time the car is on the far side of a paddock.

### C6. The SIM — only if it is not the team's

Nothing to do for the current **Vivo prepaid data SIM**: `zap.vivo.com.br`, user `vivo`, password
`vivo`, and `modem_setup.sh` defaults to exactly that. `baja-modem.service` runs it for you on the
first boot.

For any other SIM, run it once by hand with the values **from the carrier**:

```bash
sudo /opt/baja/modem_setup.sh --apn <apn> --apn-user <user> --apn-pass <pass>
```

An APN with no auth needs `--no-apn-auth`, not empty strings. And expect a **different APN on an
M2M/IoT plan than on a consumer one** — the wrong one registers on the network perfectly and then
routes nothing, which is indistinguishable from a wrong APN until you look at the traffic.

### C7. Point the agent at the server — Part 11.4

Read the password on the PC:

```bash
# on the PC, Git Bash, repo root
grep '^MQTT_CAR1_PASSWORD=' server/pc/.env | cut -d= -f2-
```

Put it in its own file on the Pi — **not** in `/etc/baja-agent.yaml`, which is a copy of a tracked
config, and not in your shell history:

```bash
# on the Pi
read -rsp 'MQTT_CAR1_PASSWORD: ' PW; echo
printf '%s' "$PW" | sudo tee /etc/baja-agent.secret >/dev/null
sudo chown root:$(id -gn) /etc/baja-agent.secret
sudo chmod 640 /etc/baja-agent.secret && unset PW
sudo grep -n 'password_file:\|interface:\|host:' /etc/baja-agent.yaml
```

**640, not 600** — the service runs as root, but on the bench you run the agent as yourself, and
600 fails only in that second case.

`printf`, not `echo` — a trailing newline in a password file is a `Not authorized` that looks
exactly like a wrong password. That last line is the check: `password_file:
/etc/baja-agent.secret`, `host: baja-server`, and `interface:` set to `can0` in the car or `vcan0`
on the bench. There is deliberately **no `ca_cert` line** — Part 8.

**If the server PC is not named `baja-server` in Tailscale yet**, put the name it has in `host:`
(and `SRT_HOST` in `/etc/baja-video.env`) — any MagicDNS name or `100.x` works. Do not alias it in
`/etc/hosts`: cloud-init rewrites that file every boot (Part 8.4). Check the file's size if you
scripted it: a secret of the wrong length (a stray `sudo` password or newline) is the usual cause of
`Not authorized` with the right-looking password.

A missing or empty secret file does not stop the agent — it says so in the journal, is refused, and
spools (design rule 2). Part 11.4 has the full table of `password_file` / `password_env` /
`password`.

Copy your real DBC to `/opt/baja/baja.dbc` while you are here. The one in the repo is the
**v0.2 signal set** — rpm, fuel level, one wheel speed, brake pressure front/rear, 3-axis accel,
3-axis gyro, battery voltage — which matches the car's sensors but not necessarily the ECU's real
frame IDs and bit layouts; those are still owed by the powertrain and dynamics subteams.

### C8. Reboot and check — Part 11.6

```bash
sudo reboot
# then, once it is back
sudo /opt/baja/boot_check.sh
```

`boot_check.sh` verifies the four units are **enabled *and* active** — an enabled unit that is not
running and a running unit that was never enabled fail differently on the next boot, and only one
of those is visible in `systemctl status` — then `can0` up and still listen-only, the modem on USB
with an IPv4, `tailscaled`, `baja-server:1883` over **TCP** (never ICMP: Windows blocks it, so a
failed `ping baja-server` proves nothing either way), the clock (synchronised, and the `clock-save`
timer running), the GPS *source*, and the agent's last journal lines.

`baja-server:1883 not reachable` is a **warning**, and it is the expected one until the server PC
carries that name in Tailscale — Part 8.4. On Trixie, an older `boot_check.sh` also FAILed a correct
`can0` ("NOT listen-only"); that is fixed — Part 11.6.

### C9. GNSS — Part 7.2

Only meaningful **outdoors**. Indoors there is never a fix, so doing this at a desk proves nothing.

```bash
sudo /opt/baja/gps_check.py            # add --seconds 300 for a cold almanac
```

The map itself does not need a fix to be proven — set `gps.source: fake` and the agent walks a
synthetic lap, or `gps.source: udp` and run `tools/gps_forge.py` beside `tools/can_forge.py`, so
Telegraf, InfluxDB and the Grafana panel can all be checked before anyone stands outside holding a
Pi. Parts 7.3 and 7.3b. **Put it back to `modemmanager` before the car runs** — `boot_check.sh`
fails if you forget.

`boot_check.sh` does **not** test the antenna or a fix; it only checks that the *source* is the real
one. `gps_check.py` outdoors and `GNSS fix acquired` in the journal are the proof. On the Zero 2 W
bench a cold fix took 40 s in a back yard, 12–36 s after each boot (Part 7.2).

### C10. Video (optional) — Part 14.4

Camera ribbon on the CSI port, then prove the server path with the test pattern in 14.4 **before**
the camera, then `sudo /opt/baja/video.sh live`. Decide what the car does at boot with
`sudo /opt/baja/video.sh boot record` (no data spent) or `boot live` (~360 MB/h). Video never
fails `boot_check.sh` — rule 4.

**`video.sh live` is "right now", not "at boot"** — after a power cut the picture is gone unless
you also ran `video.sh boot live|record` (Part 14.6). *Zero 2 W:* the camera needs the 22-pin Zero
cable (Part 14.4).

### C11. Time — Part 7.7

The Pi has no clock of its own. `install.sh` already enabled `clock-save`, which makes the clock wake
up at the last minute the Pi was alive; the error that is left is **how long it was switched off**,
for the first ~60 s of a boot. A **DS3231 RTC** removes it: fitted on the Zero 2 W bench on a
software I²C bus, because the CAN HAT covers pins 3/5 — VCC pin 17, SDA pin 16 (GPIO23), SCL pin 18
(GPIO24), GND pin 20, the `i2c-rtc-gpio` line in the snippet, and the `rtc-hctosys` udev rule that
`install.sh` adds. Boot error with no network: under 0.5 s. Remove the module's charging resistor
before the car.

### Gate ✅ — the Pi is initialized

Pull the power. Put it back. Wait two minutes. **Touch nothing.** `boot_check.sh` prints `BOOT OK`
and data is arriving in Grafana. **Do it three times** — the failure mode you are hunting is the
one that only appears on a cold boot, and it appears intermittently.

Then, once, a **fourth time with the Wi-Fi radio off in NetworkManager** (`sudo nmcli radio wifi off`,
reach the Pi over Tailscale, arm `systemd-run --on-active=15min nmcli radio wifi on` first) — the
car has no Wi-Fi, and the first three passed on it. How to make it a real test, and why `rfkill` does
not do it: Parts 6.4 and 20.7. On the Zero 2 W bench all four were `BOOT OK`.

---

## D. Car Pi — every session

Switch it on.

That is the whole procedure, and it is the point of Part 11.6. `can0` comes up listen-only,
`baja-modem.service` pulses PWRKEY so the HAT actually powers on, NetworkManager redials, the agent
starts and spools whatever it cannot send yet, and `link-watchdog.timer` starts escalating 120 s
later if the link never arrives.

Before you leave for a test day, work through the Part 13.1 checklist — it is short, and it
includes rebooting the Pi once and confirming `BOOT OK` while you are still somewhere with tools.

**After the day**, the Pi holds a copy of everything it sent, one directory per session, under
`/data/sessions` — Part 11.7. Pull it before you forget (`rsync -avP <user>@baja-car1:/data/sessions/
./sessions/`), then `python3 car/tools/session_export.py --dir ./sessions verify latest`. It prunes
itself when it passes its size cap, so nothing needs clearing by hand.

**Things you no longer do, and should stop reaching for:**

| Used to be | Now |
|---|---|
| `sudo gpioset -t0 gpiochip0 6=1; sleep 1; ...` to wake the modem | `baja-modem.service`, at boot |
| `sudo systemctl start can0 baja-agent` after every reboot | `install.sh` enabled them |
| `sudo modprobe vcan && sudo ip link add dev vcan0 ...` on the bench | `install.sh --bench` |
| `sudo /opt/baja/modem_setup.sh --apn ...` every time | First boot only, automatically |
| `chmod +x` / `sed -i 's/\r$//'` after copying from Windows | `install.sh` installs through `sed` |
| Looking in `/data/logs` for the full-rate CAN log | It never existed. The backup is `/data/sessions` (decimated, as sent) — Part 11.7 |

### Turning it off on purpose — Part 11.6

```bash
sudo /opt/baja/autostart.sh          # what happens at the next boot, and what is running now
sudo /opt/baja/autostart.sh off      # stop starting at boot   (--now also stops it immediately)
sudo /opt/baja/autostart.sh on       # start at boot again
```

Two independent questions, which is the whole reason this script exists rather than four
`systemctl` lines: `on`/`off` change **the next boot**, `start`/`stop` change **right now**, and
`--now` does both. It prints both states every time, so you can see which one you changed.

Use it for bench work where you run the agent by hand, for rewiring, or before handing the Pi to
someone who is not doing telemetry today. **Turn it back on before the car goes out** — a Pi left
disabled looks perfectly healthy and records nothing. `boot_check.sh` exits non-zero with
`AUTOSTART IS OFF` if you forget, which is why §D of the Part 13.1 checklist is worth doing while
you still have tools.

---

## E. Verifying a cold start, both ends

In order, and stop at the first failure — each one makes the next meaningful.

| # | Where | Command | Expected |
|---|---|---|---|
| 1 | PC | `docker compose -f docker-compose.pc.yml ps` | four services up |
| 2 | Pi | `sudo /opt/baja/boot_check.sh` | `BOOT OK` |
| 3 | Pi | `tailscale status` | `baja-server` listed |
| 4 | Pi | `nc -vz baja-server 1883` | succeeded — **not** `ping`, Windows blocks ICMP |
| 5 | PC | Grafana `http://baja-server:3000` | six panels moving, `link` measurement `online` |

If 1–4 pass and 5 is empty, the question is the agent, not the plumbing: `journalctl -u baja-agent
-b -n 40` on the Pi, and remember that on this project *"starts cleanly but publishes nothing"* is a
reader-thread question first — `python3 tools/agent_selfcheck.py` settles it in two seconds.

---

## F. When initialization does not take

Symptom → first thing to check. The manual's Part 18 covers running faults; these are the ones that
bite during setup.

| Symptom | First check |
|---|---|
| `sudo: ./install.sh: command not found`, on a file that exists | The executable bit, lost copying from Windows. `chmod +x`, §C3. |
| `/bin/bash: no such file or directory` for a script that exists | CRLF in the shebang. `sed -i 's/\r$//'`, §C3. |
| `install.sh`: "car/ is incomplete -- N file(s) missing" | A partial file transfer. Synchronize the whole `car/` directory rather than pushing single files — §C3, Option 2. |
| `install.sh` stops after `>> zram` with no error of its own | It used to: `zramswap.service` fails on some Trixie images and `set -e` took the whole install down with it. Fixed — it now warns and continues, and prints `install.sh finished all steps` when it really finished. If yours stops early, you are on an older copy. |
| `/etc/baja-agent.yaml` or `/opt/baja/*` missing after "installing" | `install.sh` did not reach the end. Look for `install.sh FAILED at line N`, or the absence of `finished all steps`. |
| `setup.sh`: "`.env` is still an unfilled copy" | It is. Fill it — the guard is saving you an unrecoverable InfluxDB volume. |
| `setup.sh`: "`passwd` is a directory" | `docker compose up` ran before `setup.sh`. `down`, `rmdir passwd`, rerun. §A5. |
| InfluxDB rejects the token after a rebuild | `DOCKER_INFLUXDB_INIT_*` applies on a volume's **first** boot only. An old volume keeps its old token — `down -v` if the data is disposable. |
| Grafana loads, every panel empty | The datasource token. Check `GRAFANA_INFLUX_TOKEN` and that you restarted Grafana after setting it. §A8. |
| Telegraf: `metric parse error: expected tag at 1:7: "online"` | Something is publishing the LWT on `.../status` instead of `.../lwt`. Also restart Mosquitto — the old **retained** message replays until you do. |
| Agent: `MQTT connect failed: Not authorized` at CONNACK | Authentication, so the network is fine — the credentials or the ACL. A firewall problem times out instead. **Read the next two ERROR lines**: the agent names the username and says which source the password came from, so "wrong password" and "no password at all" stop looking alike. `(PERMISSION DENIED)` means the secret is 600 root-owned and you are running the agent as
yourself — the agent prints the `chown`/`chmod` to fix it. `(UNREADABLE)` or `(EMPTY)` also mean
`/etc/baja-agent.secret`; `none - no password configured` means `username`/`password_file` are commented out (C7). |
| `baja-server` does not resolve | MagicDNS is off (§A2), **or the PC is not named `baja-server`** — use the name it has in `mqtt.host` / `SRT_HOST`, C7. |
| `ping baja-server` fails but everything works | Windows blocks ICMP. Use `tailscale ping` or `nc -vz baja-server 1883`. |
| `tailscale ping` fails between the PC and the Pi, both "logged in" | Different Tailscale accounts = different tailnets. Same account on both, or invite one into the other's. Part 8.2. |
| `install.sh` dies at the `pip3 install cantools` line: `uninstall-no-record-file` | Trixie's apt `python3-can` is "0.0.0". Fixed in `install.sh`; on an older copy, Part 18.2 has the one-line fix. |
| `systemctl --failed` lists `zramswap.service` | Harmless on Trixie (`rpi-swap` already does it), Part 4.3. |
| Black video from a phone or another laptop, fine on the PC | `TAILSCALE_IP` in `server/pc/.env` is not *this* PC's address (a copied `.env`), Part 9.4b. |
| The stack behaves like an older version / wants a password to publish video | Two checkouts of `server/pc` on one PC share a compose project name (`pc`) and replace each other's containers. Part 9.4b. |
| Data from the first minute after a boot is hours or days early | The Pi's clock wakes stale until chrony steps it. `clock-save` bounds it; an RTC fixes it. Part 7.7. |
| A "4G-only" test where `wlan0` still has an address | `rfkill` is undone by NetworkManager. `nmcli radio wifi off`. Part 6.4. |
| No link after a cold boot, fine after running `modem_setup.sh` | The module was never powered on. `journalctl -t baja-modem -b` — PWR jumper on **D6**, the Micro-USB cable (it carries power *and* data), the 5 V feed. |
| Modem registers, then routes nothing | The APN username and password, far more often than coverage. Phones fill them in silently; `modem_setup.sh` needs them explicitly. |
| Random reboots under load | Modem brownout. Check `vcgencmd get_throttled` — a non-zero value means undervoltage has occurred. In the car the HAT must not draw from the Pi. |
| Everything works, then dies on the next reboot | A unit is installed but not `enabled`. `boot_check.sh` names it; `sudo /opt/baja/autostart.sh on` fixes all of them. |
| `AUTOSTART IS OFF` from `boot_check.sh` | Someone disabled it and did not turn it back on. `sudo /opt/baja/autostart.sh on`. |
| Stopped it, and it came back after a reboot | `stop` is *right now*; `off` is *the next boot*. Part 11.6 has the 2×2. |

---

## G. Handover — what the team must own

The code is on GitHub under `Poli-Baja-org` for exactly this reason; the rest needs the same
treatment before whoever set it up graduates.

| Thing | Where it lives | Risk if one person owns it |
|---|---|---|
| Tailscale tailnet | Team account — **today a member's personal one on the Zero 2 W bench**, team address to be invited (Part 8.2, 19) | Nobody can add the next car, or the next laptop |
| GitHub org | `Poli-Baja-org` | Already handled |
| `server/pc/.env` | **Only copy, gitignored** | Every account has to be regenerated from scratch |
| `baja-readonly` InfluxDB token | Printed once by `provision.sh` | Subteams lose query access |
| The server PC itself | Currently undecided — Part 19 | The dashboard has no home |
| SIM account and plan | Currently a Vivo prepaid | The car goes dark and nobody can top it up |

---

## H. Where to go next

| You want | Read |
|---|---|
| Why any of this is shaped the way it is | Part 1, the design rules |
| The full bring-up order, gate by gate | Part 17 |
| To develop with no car | Part 12 — forge CAN frames into `vcan0` |
| To run a test day | Part 13 |
| To harden for the car | Part 15 — read-only root, watchdogs, thermal |
| The camera on the dashboard | Part 14 |
| What is still undecided | Part 19 |
