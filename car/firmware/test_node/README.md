# car/firmware/test_node — CAN test nodes used for the validation

The firmware of the two STM32F103 "Blue Pill" boards that stood in for the car's ECUs in the bench
validation ([`docs/VALIDATION.md`](../../../docs/VALIDATION.md), section 3.2). Unlike the bench nodes
in [`car/firmware`](../README.md), which forge a lap for the dashboard, these exist to **measure**:
every frame carries a per-ID 32-bit counter, so a missing value is a lost frame wherever it was lost.

This is the exact source that was tested: rebuilt with `build.sh`, it gives a binary byte-identical to
the one flashed on board B (sha256 `5daafcee…c977b619`, 25 696 B). Code comments are in Portuguese, as
written during the tests.

## Roles — one binary, a jumper picks the board

| PA0 | Board | ID | Rate | Bytes 0–3 | Bytes 4–7 |
|---|---|---|---|---|---|
| open (pull-up) | **A** | `0x005` | 100 Hz | counter, u32 LE | DWT cycle counter at the interrupt (72 MHz) |
| to GND | **B** | `0` ENGINE_STATUS | 50 Hz | rpm, float32 LE = 3000 | counter of this ID, u32 LE |
| | | `1` WHEEL_SPEED | 50 Hz | km/h = 40 | counter |
| | | `2` BRAKE_PRESSURE | 20 Hz | bar = 20 | counter |
| | | `3` BRAKE_PRESSURE_REAR | 20 Hz | bar = 16 | counter |
| | | `4` FUEL_LEVEL | 10 Hz | % = 75 | counter |

CAN 500 kbit/s (36 MHz / 4, 1 + 15 + 2 tq), standard IDs, DLC 8. Board B follows `car/baja.dbc`
v0.3, so the agent decodes it like the car; `0x005` is not in the DBC and the agent ignores it.
Total 250 frames/s, ~6.8 % bus load in the worst case.

- Every frame is sent from the **TIM3 interrupt** (priority 0), never from the main loop, so its timing
  does not depend on the serial port or the LED. Board A ticks every 10 ms; board B every 1 ms with a
  fixed phase per ID, so two of its frames are never due in the same millisecond.
- The counter advances for every **scheduled** frame even if no transmit mailbox is free (counted in
  `tn_tx_busy`): loss at the source shows up as a gap, not hidden.
- After a bus-off longer than 500 ms, board B restarts its CAN controller by software (needed for the
  CAN_H-to-ground test, TST-607).
- **Known limitation:** IDs 0–4 outrank `0x005`, so a board-B frame already on the wire can hold
  board A back by up to ~0.27 ms. That delay is part of the TST-307 result.

LED (PC13): 1 blink at start = A, 2 = B; then 1 Hz normal, 5 Hz error-warning/passive, steady =
bus-off, fast without stopping = `Error_Handler`.

## Pins

| Pin | Use |
|---|---|
| PB8 / PB9 | CAN RX / TX (remapped) to the transceiver |
| PA0 | role jumper (GND = board B) |
| PA1 | to GND for > 50 ms = `STEP` (board B) |
| PA9 / PA10 | USART1 TX / RX, 115200 8N1, 3.3 V |
| PC13 | LED |

## Changing values at run time (board B)

Serial commands: `STEP` (toggles rpm between 3000 and 6000 on the next ENGINE_STATUS and answers
with the counter and time), `SET <id 0-4> <value>`, `AUTO` (back to the base values), `STAT`
(counters and errors), `HELP`.

Without a serial adapter, the live variables (`tn_tx_ok`, `tn_tx_busy`, `tn_tec`, `tn_rec`,
`tn_boff_events`…) can be read — and values written — through an ST-Link in **hot-plug** mode, which
neither resets nor halts the board. That is how the latency steps of TST-403 were made: the address
of the value sent in frame 0 is found by reading RAM next to the known base values, and changes
there show up on the next frame. Addresses depend on the build; look them up in your `.map` file.

## Build and check

```bash
python3 host_check.py            # schedule, rates, bus load, and decoding against car/baja.dbc (pip install cantools)
bash build.sh                    # build/MOD04_NosTeste.{elf,bin,map}
```

`build.sh` uses the `arm-none-eabi-gcc` that ships with STM32CubeIDE 1.15.1 (set `GCCBIN` to point
elsewhere). The ST HAL and CMSIS are **not** in this repository: open `CAN_F103_teste.ioc` in
STM32CubeIDE or STM32CubeMX and generate code once, which creates `Drivers/` next to `Core/` (the
generated `Core/` files keep the three user lines below). The project still opens and builds in the
IDE as well.

`main.c` changes only inside the `USER CODE` blocks: `#include "test_node.h"`, `test_node_init();`
and `test_node_poll();` inside `while (1)`.

## Flash

Back up the board first, then write and verify (STM32CubeProgrammer CLI, ST-Link):

```bash
STM32_Programmer_CLI -c port=SWD freq=1800 -r 0x08000000 0x20000 backup.bin
STM32_Programmer_CLI -c port=SWD freq=1800 -w build/MOD04_NosTeste.bin 0x08000000 -v -rst
```

## Check on the bus

```bash
timeout 60 candump -L can0 > nodes_60s.log
```

Then per ID: rate, and `lost = last − first + 1 − distinct counters` (a counter seen twice is a
retransmission, not a loss). With both boards: 50 / 50 / 20 / 20 / 10 / 100 Hz and 0 lost. Board A's
bytes 4–7 should step by exactly 720 000 cycles.
