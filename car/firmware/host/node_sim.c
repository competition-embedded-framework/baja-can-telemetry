/* node_sim.c -- run baja_node.c on the PC against the stub HAL, one node per
 * process, 1 ms per poll. Driven by frames_selfcheck.py.
 *
 *   node_sim A <duration_ms>                        > a.log
 *   node_sim B <duration_ms> <boot_offset_ms> a.log > b.log
 *
 * B's clock starts <boot_offset_ms> after A's. B receives A's frames at the
 * moment A sent them (through the filter baja_node.c configured), so the
 * log shows whether B locks its lap clock to A's. Output: TX <tick> <id> <dlc> <bytes...>
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "main.h"
#include "baja_node.h"

GPIO_TypeDef stub_gpioa, stub_gpiob, stub_gpioc;
static CAN_TypeDef can1;
CAN_HandleTypeDef hcan = { &can1, { CAN_MODE_NORMAL } };

static uint32_t tick;
static int is_b;
static CAN_FilterTypeDef filt;

typedef struct { uint32_t tick, id, dlc; uint8_t d[8]; } rxf_t;
static rxf_t *rxq; static size_t rxn, rxi;

uint32_t HAL_GetTick(void) { return tick; }
void HAL_Delay(uint32_t ms) { tick += ms; }
void HAL_GPIO_Init(GPIO_TypeDef *p, GPIO_InitTypeDef *i) { (void)p; (void)i; }
GPIO_PinState HAL_GPIO_ReadPin(GPIO_TypeDef *p, uint16_t pin)
{ (void)p; (void)pin; return is_b ? GPIO_PIN_RESET : GPIO_PIN_SET; }
void HAL_GPIO_WritePin(GPIO_TypeDef *p, uint16_t pin, GPIO_PinState s) { (void)p; (void)pin; (void)s; }
void HAL_GPIO_TogglePin(GPIO_TypeDef *p, uint16_t pin) { (void)p; (void)pin; }
void Error_Handler(void) { fprintf(stderr, "Error_Handler called\n"); exit(3); }

HAL_StatusTypeDef HAL_CAN_ConfigFilter(CAN_HandleTypeDef *h, CAN_FilterTypeDef *f)
{ (void)h; filt = *f; return HAL_OK; }
HAL_StatusTypeDef HAL_CAN_Start(CAN_HandleTypeDef *h) { (void)h; return HAL_OK; }
uint32_t HAL_CAN_GetTxMailboxesFreeLevel(CAN_HandleTypeDef *h) { (void)h; return 3; }

HAL_StatusTypeDef HAL_CAN_AddTxMessage(CAN_HandleTypeDef *h, CAN_TxHeaderTypeDef *hdr,
                                       uint8_t data[], uint32_t *mb)
{
    (void)h; *mb = 0;
    printf("TX %u %u %u", (unsigned)tick, (unsigned)hdr->StdId, (unsigned)hdr->DLC);
    for (uint32_t j = 0; j < hdr->DLC; j++) printf(" %02X", data[j]);
    printf("\n");
    return HAL_OK;
}

static int passes_filter(uint32_t id)            /* bxCAN 32-bit mask mode */
{
    if (!filt.FilterActivation) return 0;
    uint32_t reg  = id << 21;                    /* STID in 31:21, IDE=RTR=0 */
    uint32_t fid  = (filt.FilterIdHigh << 16) | filt.FilterIdLow;
    uint32_t mask = (filt.FilterMaskIdHigh << 16) | filt.FilterMaskIdLow;
    return (reg & mask) == (fid & mask);
}

static void skip_filtered(void)
{
    while (rxi < rxn && rxq[rxi].tick <= tick && !passes_filter(rxq[rxi].id)) rxi++;
}

uint32_t HAL_CAN_GetRxFifoFillLevel(CAN_HandleTypeDef *h, uint32_t fifo)
{
    (void)h; (void)fifo;
    skip_filtered();
    return (rxi < rxn && rxq[rxi].tick <= tick) ? 1u : 0u;
}

HAL_StatusTypeDef HAL_CAN_GetRxMessage(CAN_HandleTypeDef *h, uint32_t fifo,
                                       CAN_RxHeaderTypeDef *hdr, uint8_t data[])
{
    (void)h; (void)fifo;
    skip_filtered();
    if (!(rxi < rxn && rxq[rxi].tick <= tick)) return HAL_ERROR;
    memset(hdr, 0, sizeof *hdr);
    hdr->StdId = rxq[rxi].id; hdr->IDE = CAN_ID_STD; hdr->RTR = CAN_RTR_DATA;
    hdr->DLC = rxq[rxi].dlc;
    memcpy(data, rxq[rxi].d, 8);
    rxi++;
    return HAL_OK;
}

static void load_a_log(const char *path, long offset)
{
    FILE *fp = fopen(path, "r");
    if (!fp) { perror(path); exit(4); }
    char line[256];
    size_t cap = 0;
    while (fgets(line, sizeof line, fp)) {
        unsigned t, id, dlc, b[8] = {0};
        int n = sscanf(line, "TX %u %u %u %x %x %x %x %x %x %x %x",
                       &t, &id, &dlc, &b[0], &b[1], &b[2], &b[3], &b[4], &b[5], &b[6], &b[7]);
        if (n < 3 || (long)t < offset) continue;
        if (rxn == cap) { cap = cap ? cap * 2 : 1024; rxq = realloc(rxq, cap * sizeof *rxq); }
        rxq[rxn].tick = (uint32_t)((long)t - offset);  /* A's tick -> B's tick */
        rxq[rxn].id = id; rxq[rxn].dlc = dlc;
        for (int j = 0; j < 8; j++) rxq[rxn].d[j] = (uint8_t)b[j];
        rxn++;
    }
    fclose(fp);
}

int main(int argc, char **argv)
{
    if (argc < 3) { fprintf(stderr, "usage: node_sim A|B duration_ms [offset_ms a.log]\n"); return 1; }
    is_b = (argv[1][0] == 'B');
    uint32_t duration = (uint32_t)strtoul(argv[2], NULL, 10);
    if (is_b) {
        if (argc < 5) { fprintf(stderr, "B needs offset_ms and a.log\n"); return 1; }
        load_a_log(argv[4], strtol(argv[3], NULL, 10));
    }
    baja_node_init();
    while (tick < duration) {
        baja_node_poll();
        tick++;
    }
    fprintf(stderr, "node %s: is_node_a=%u tx_ok=%u tx_busy=%u rx_sync=%u offset=%d\n",
            is_b ? "B" : "A", (unsigned)bn_is_node_a, (unsigned)bn_tx_ok,
            (unsigned)bn_tx_busy, (unsigned)bn_rx_sync, (int)bn_clock_offset_ms);
    return 0;
}
