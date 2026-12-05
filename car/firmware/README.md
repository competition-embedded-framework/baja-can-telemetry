# car/firmware — STM32 bench CAN nodes

Two STM32F103 "Blue Pill" boards + MCP2551 transceivers that put every `car/baja.dbc` message on a
real CAN bus, at `tools/can_forge.py`'s bus rates, carrying `can_forge.py`'s lap. Same binary on
both boards; a PA0–GND jumper makes a board node B.

**Instructions are in `docs/MANUAL.md` Part 12.6** — wiring, the CubeIDE `.ioc`, the three lines in
`main.c`, the bring-up ladder and the path to Grafana. This file is only a map.

| Path | What |
|---|---|
| `Core/Src/baja_frames.c`, `Core/Inc/baja_frames.h` | DBC v0.2 packing and the lap. Plain C, no HAL |
| `Core/Src/baja_node.c`, `Core/Inc/baja_node.h` | CAN setup, schedule, role jumper, B's clock sync, LED, diagnostics |
| `host/frames_selfcheck.py` | proves both on a PC — run it after any DBC, rate or lap change |
| `host/frames_host.c`, `host/node_sim.c`, `host/stub/main.h` | what the self-check compiles |
| [`test_node/`](test_node/README.md) | a different firmware: the counter-carrying test nodes used for [`docs/VALIDATION.md`](../../docs/VALIDATION.md) |

```bash
python3 car/firmware/host/frames_selfcheck.py      # needs gcc, cantools, python-can
```
