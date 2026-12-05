/*
 * baja_node.h -- one STM32F103 bench CAN node for the Poli Baja telemetry.
 *
 * The same binary runs on both boards; a jumper picks the role at boot:
 *
 *   PA0 open (internal pull-up)  -> NODE A  POWERTRAIN/CHASSIS
 *        WHEEL_SPEED 100 Hz, ENGINE_STATUS 50 Hz, BRAKE_PRESSURE 50 Hz,
 *        BATTERY 2 Hz, DIAGNOSTICS 1 Hz
 *   PA0 jumpered to GND          -> NODE B  SENSORS
 *        IMU_ACCEL 100 Hz, IMU_GYRO 100 Hz
 *
 * Rates are can_forge.py's BUS_RATES_HZ. Instructions: docs/MANUAL.md 12.6.
 *
 * Integration into a CubeIDE project -- three lines in main.c, nothing else:
 *
 *   USER CODE BEGIN Includes :  #include "baja_node.h"
 *   USER CODE BEGIN 2        :  baja_node_init();
 *   inside while (1)         :  baja_node_poll();
 */
#ifndef BAJA_NODE_H
#define BAJA_NODE_H

#include <stdint.h>

/* 1 = CAN_TX (PB9) is open-drain, pulled to 5 V by an external 1 k. That is
 *     what a 5 V MCP2551/TJA1050 needs: its TXD threshold is 0.7 x VDD = 3.5 V,
 *     above what a 3.3 V push-pull pin can give.
 * 0 = push-pull, for a 3.3 V transceiver (SN65HVD230) with NO pull-up fitted.
 *     Open-drain with no pull-up would leave TXD floating. */
#ifndef BN_TX_OPEN_DRAIN
#define BN_TX_OPEN_DRAIN 1
#endif

/* Millisecond of each second at which node A sends DIAGNOSTICS. Node B uses
 * that frame's ecu_uptime_s plus this phase to lock its lap clock to A's, so
 * the IMU (on B) agrees with the speed and brakes (on A). */
#define BN_DIAG_PHASE_MS 17u

void baja_node_init(void);   /* after MX_CAN_Init(), before the main loop */
void baja_node_poll(void);   /* call continuously from while (1)           */

/* Live Expressions -- all file-scope and volatile, readable while running. */
extern volatile uint32_t bn_is_node_a;       /* 1 = A, 0 = B (from PA0)          */
extern volatile uint32_t bn_tx_ok;           /* frames queued to a mailbox        */
extern volatile uint32_t bn_tx_busy;         /* dropped: all 3 mailboxes full     */
extern volatile uint32_t bn_tx_err;          /* HAL refused the frame             */
extern volatile uint32_t bn_rx_sync;         /* B: DIAGNOSTICS frames used for sync */
extern volatile int32_t  bn_clock_offset_ms; /* B: A's clock minus ours           */
extern volatile uint32_t bn_esr, bn_lec, bn_tec, bn_rec, bn_epvf, bn_boff;
extern volatile uint32_t bn_boff_events;     /* bus-off entries since boot        */
extern volatile float    bn_t;               /* lap time, s                       */

#endif /* BAJA_NODE_H */
