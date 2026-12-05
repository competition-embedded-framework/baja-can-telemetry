# dashboard/ — live bench dashboard, straight off MQTT

A Streamlit app that subscribes to the broker, parses the InfluxDB line protocol the agent
publishes, and plots it. This is what the forging bench uses instead of Telegraf + InfluxDB +
Grafana.

```
can_forge.py ─▶ vcan0 ─▶ baja_agent.py ─▶ MQTT :1883 ─▶ Mosquitto ─▶ app.py (Streamlit)
   Pi              Pi          Pi                          PC            PC :8501
```

## Run it

```bash
pip install -r requirements.txt
streamlit run app.py
```

Opens on `http://localhost:8501`. Set the broker host in the sidebar, or seed it from the
environment before starting:

```bash
BAJA_MQTT_HOST=localhost BAJA_MQTT_PORT=1883 streamlit run app.py
```

| Variable | Default | Notes |
|---|---|---|
| `BAJA_MQTT_HOST` | `localhost` | where Mosquitto runs |
| `BAJA_MQTT_PORT` | `1883` | `8883` against the production broker |
| `BAJA_MQTT_TOPIC` | `baja/+/#` | `+` is the car id, so multi-car works unchanged |
| `BAJA_MQTT_USER` / `BAJA_MQTT_PASS` | empty | the `pit` read-only user in production |
| `BAJA_MQTT_CA` | empty | path to `ca.crt` — **setting this is what turns TLS on** |

The same app points at the Oracle broker with nothing but those five values changed. The payload
is identical; only the transport differs.

## What's in here

| File | What it does |
|---|---|
| `app.py` | The Streamlit UI: KPI strip, six live panels, Explore, Agent health, Raw |
| `collector.py` | MQTT subscription, rolling in-RAM window per measurement, CSV logging |
| `lineproto.py` | InfluxDB line protocol parser — no dependencies, ~120 lines |
| `test_lineproto.py` | Parser tests, including the agent's escaping rules and its retained `online`/`offline` payloads |
| `test_collector.py` | Buffer, window pruning, CSV and Parquet paths, no broker needed |
| `logs/<timestamp>/` | One CSV per measurement per session (git-ignored) |

Run both test files with plain `python3` — they need no test runner:

```bash
python3 test_lineproto.py && python3 test_collector.py
```

## Why CSV while running, Parquet only on export

The live writer appends CSV, flushed every batch. An append-only text file survives a Ctrl-C, an
OOM kill or a yanked power lead with every row up to the last flush intact; a Parquet file has to
be finalised before it can be read at all. It is design rule 5 (`.ts`, never `.mp4`) applied to a
data file. Press **Export session to Parquet** when the run is over and the data has stopped
moving — that's when the columnar format earns its keep, for the subteams loading it in pandas.

## What this gives up versus Grafana

Stated plainly so nobody discovers it during a test day:

- **No query engine and no history.** You see the rolling window, plus whatever CSVs the session
  wrote. You cannot ask "show me lap 4 of last Tuesday".
- **The window lives in the process.** Restart the app and it starts empty.
- **One buffer per browser tab.** Each tab opens its own subscription. Fine for one or two
  engineers on a bench, not for a paddock of people.
- **No alerting, no sharing links, no accounts.**

For the bench, that's the right trade: four containers and ~400 MB of images become one broker and
one Python process, and the thing you're actually trying to prove — that CAN frames become decoded,
decimated, timestamped samples on a broker — is proven just as well.

For race weekend, it isn't. That's what the full stack in `server/pc/` is for, and
because the agent publishes byte-identical payloads to both, moving over costs nothing on the car.
`server/dev/docker-compose.dev.yml` is still there too if you want to bring the full Influx +
Grafana stack up locally to check Telegraf's parsing before Oracle.

## Adapting it to the real DBC

When the powertrain and dynamics subteams deliver the real `baja.dbc`, the only thing here that
needs editing is the `PANELS` table at the top of `app.py`. `collector.py` and `lineproto.py` are
signal-agnostic, and the **Explore** tab plots whatever actually arrives whether or not it is
listed in `PANELS` — so a new message shows up in the UI before anyone touches the code.
