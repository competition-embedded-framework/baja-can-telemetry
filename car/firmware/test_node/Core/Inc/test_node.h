/*
 * test_node.h -- nós de teste do MOD-04 (ensaios de bancada, dez/2026).
 *
 * Um só binário para as duas Blue Pill. O papel vem do jumper:
 *   PA0 solto (pull-up)  -> placa A: ID 0x005 a cada 10 ms, por interrupção do TIM3
 *   PA0 em GND           -> placa B: dicionário v0.3 (IDs 0-4) com contador, 150 quadros/s
 *
 * Ligação no main.c (só estas três chamadas, dentro dos blocos USER CODE):
 *   USER CODE BEGIN Includes : #include "test_node.h"
 *   USER CODE BEGIN 2        : test_node_init();
 *   USER CODE BEGIN WHILE    : test_node_poll();   (dentro do while(1))
 *
 * Formato dos quadros e comandos: ver README.md desta pasta.
 */
#ifndef TEST_NODE_H
#define TEST_NODE_H

#include <stdint.h>

/* ---------------------------------------------------------------- placa A */
#define TN_A_ID            0x005u   /* abaixo de 0-4 não há ID livre; ver README */
#define TN_A_PERIOD_US     10000u   /* 10 ms */

/* ---------------------------------------------------------------- placa B */
#define TN_B_NMSG          5u
/* IDs, períodos e fases (ms) da placa B. As fases fazem que nunca dois
 * quadros da B vençam no mesmo milissegundo (a bxCAN tem 3 caixas de saída). */
#define TN_B_TABLE { \
    /* id  período fase  valor de base (float32)   nome            */ \
    {  0u,  20u,   0u,   3000.0f },  /* ENGINE_STATUS.rpm            50 Hz */ \
    {  1u,  20u,   5u,     40.0f },  /* WHEEL_SPEED.speed_kmh        50 Hz */ \
    {  2u,  50u,   2u,     20.0f },  /* BRAKE_PRESSURE.front_bar     20 Hz */ \
    {  3u,  50u,   7u,     16.0f },  /* BRAKE_PRESSURE_REAR.rear_bar 20 Hz */ \
    {  4u, 100u,  13u,     75.0f },  /* FUEL_LEVEL.fuel_pct          10 Hz */ \
}
#define TN_STEP_RPM        6000.0f  /* STEP alterna o rpm entre a base e este valor */

/* -------------------------------------------- variáveis vivas (ST-Link) */
extern volatile uint32_t tn_is_node_a;
extern volatile uint32_t tn_ticks;              /* interrupções do TIM3 */
extern volatile uint32_t tn_tx_ok, tn_tx_busy, tn_tx_err;
extern volatile uint32_t tn_tec, tn_rec, tn_epvf, tn_boff, tn_boff_events;

void test_node_init(void);
void test_node_poll(void);

#endif /* TEST_NODE_H */
