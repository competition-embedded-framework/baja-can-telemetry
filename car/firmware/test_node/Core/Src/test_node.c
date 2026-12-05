/*
 * test_node.c -- nós de teste do MOD-04 (ensaios de bancada, dez/2026).
 *
 * Todo envio CAN acontece na interrupção do TIM3 (temporizador de hardware),
 * nunca no laço principal: assim o instante de cada quadro não depende do que
 * o laço estiver fazendo (serial, LED). O laço só cuida da serial, do pino de
 * STEP, do diagnóstico e do LED.
 *
 * Placa A: TIM3 a cada 10 ms -> ID 0x005, DLC 8:
 *            bytes 0-3 = contador u32 LE (0, 1, 2, ...)
 *            bytes 4-7 = DWT->CYCCNT (72 MHz) na entrada da interrupção
 * Placa B: TIM3 a cada 1 ms -> agenda das 5 mensagens do DBC v0.3, DLC 8:
 *            bytes 0-3 = valor float32 LE (o sinal do DBC)
 *            bytes 4-7 = contador u32 LE próprio de cada ID
 *
 * O contador avança a cada quadro AGENDADO, mesmo que a bxCAN não tenha caixa
 * livre: assim uma perda na origem aparece como buraco no contador (e é
 * contada em tn_tx_busy), em vez de ficar escondida.
 */
#include "main.h"
#include "can.h"
#include "usart.h"
#include "test_node.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define TN_VERSION "MOD04-nos-teste 2026-12-03 v2 (bus-off restart)"

#define ROLE_PORT  GPIOA
#define ROLE_PIN   GPIO_PIN_0
#define STEP_PORT  GPIOA
#define STEP_PIN   GPIO_PIN_1

#ifndef LED_Pin
#define LED_Pin       GPIO_PIN_13
#define LED_GPIO_Port GPIOC
#endif
#define LED_ON()   HAL_GPIO_WritePin(LED_GPIO_Port, LED_Pin, GPIO_PIN_RESET)   /* ativo em 0 */
#define LED_OFF()  HAL_GPIO_WritePin(LED_GPIO_Port, LED_Pin, GPIO_PIN_SET)

/* ------------------------------------------------------------- estado */
typedef struct {
    uint16_t id;
    uint16_t period_ms;
    uint16_t phase_ms;
    float    base;
} tn_msg_t;

static const tn_msg_t b_msgs[TN_B_NMSG] = TN_B_TABLE;

volatile uint32_t tn_is_node_a;
volatile uint32_t tn_ticks;
volatile uint32_t tn_tx_ok, tn_tx_busy, tn_tx_err;
volatile uint32_t tn_tec, tn_rec, tn_epvf, tn_boff, tn_boff_events;
volatile uint32_t tn_boff_restarts;                /* reinícios da bxCAN por bus-off longo (v2) */

static volatile uint32_t a_ctr;                    /* placa A */
static volatile uint32_t b_ctr[TN_B_NMSG];         /* placa B, por ID */
static volatile float    b_val[TN_B_NMSG];
static volatile uint32_t b_ms;                     /* ms desde o início do TIM3 */

/* STEP: o laço pede, a interrupção aplica no próximo ENGINE_STATUS e anota */
static volatile uint32_t step_req;
static volatile uint32_t step_done;
static volatile uint32_t step_ctr;
static volatile uint32_t step_ms;
static volatile float    step_val;

/* ------------------------------------------------------------- envio */
static void put_u32(uint8_t *d, uint32_t v)
{
    d[0] = (uint8_t)(v);
    d[1] = (uint8_t)(v >> 8);
    d[2] = (uint8_t)(v >> 16);
    d[3] = (uint8_t)(v >> 24);
}

static void tn_send(uint32_t id, const uint8_t *data)
{
    CAN_TxHeaderTypeDef h = {0};
    uint32_t mailbox;

    h.StdId = id;
    h.IDE   = CAN_ID_STD;
    h.RTR   = CAN_RTR_DATA;
    h.DLC   = 8;
    h.TransmitGlobalTime = DISABLE;

    if (HAL_CAN_GetTxMailboxesFreeLevel(&hcan) == 0) { tn_tx_busy++; return; }
    if (HAL_CAN_AddTxMessage(&hcan, &h, (uint8_t *)data, &mailbox) == HAL_OK)
        tn_tx_ok++;
    else
        tn_tx_err++;
}

static void tick_a(uint32_t cyc)
{
    uint8_t d[8];
    put_u32(&d[0], a_ctr);
    put_u32(&d[4], cyc);
    a_ctr++;
    tn_send(TN_A_ID, d);
}

static void tick_b(void)
{
    uint32_t ms = b_ms++;
    for (uint32_t i = 0; i < TN_B_NMSG; i++) {
        if ((ms % b_msgs[i].period_ms) != b_msgs[i].phase_ms)
            continue;
        if (i == 0 && step_req) {                      /* degrau no rpm */
            float v = (b_val[0] == TN_STEP_RPM) ? b_msgs[0].base : TN_STEP_RPM;
            b_val[0]  = v;
            step_val  = v;
            step_ctr  = b_ctr[0];                      /* contador DESTE quadro */
            step_ms   = ms;
            step_req  = 0;
            step_done = 1;
        }
        uint8_t d[8];
        float v = b_val[i];
        memcpy(&d[0], &v, 4);                          /* float32 LE (Cortex-M é LE) */
        put_u32(&d[4], b_ctr[i]);
        b_ctr[i]++;
        tn_send(b_msgs[i].id, d);
    }
}

void TIM3_IRQHandler(void)
{
    uint32_t cyc = DWT->CYCCNT;                        /* primeiro, para medir a origem */
    if ((TIM3->SR & TIM_SR_UIF) == 0)
        return;
    TIM3->SR = ~TIM_SR_UIF;                            /* rc_w0: zera só o UIF */
    tn_ticks++;
    if (tn_is_node_a) tick_a(cyc);
    else              tick_b();
}

/* ------------------------------------------------------------- serial */
static void tx_str(const char *s)
{
    HAL_UART_Transmit(&huart1, (uint8_t *)s, (uint16_t)strlen(s), 100);
}

/* imprime float com 3 casas sem depender de printf com %f (newlib-nano) */
static void fmt_milli(char *out, size_t n, float v)
{
    long m = (long)(v * 1000.0f + (v >= 0 ? 0.5f : -0.5f));
    const char *sg = (m < 0) ? "-" : "";
    if (m < 0) m = -m;
    snprintf(out, n, "%s%ld.%03ld", sg, m / 1000, m % 1000);
}

static void cmd_stat(void)
{
    char b[200], f[24];
    snprintf(b, sizeof b, "STAT placa=%s ms=%lu ticks=%lu ok=%lu busy=%lu err=%lu tec=%lu rec=%lu epvf=%lu boff=%lu boff_ev=%lu rst=%lu\r\n",
             tn_is_node_a ? "A" : "B", (unsigned long)HAL_GetTick(), (unsigned long)tn_ticks,
             (unsigned long)tn_tx_ok, (unsigned long)tn_tx_busy, (unsigned long)tn_tx_err,
             (unsigned long)tn_tec, (unsigned long)tn_rec, (unsigned long)tn_epvf,
             (unsigned long)tn_boff, (unsigned long)tn_boff_events, (unsigned long)tn_boff_restarts);
    tx_str(b);
    if (tn_is_node_a) {
        snprintf(b, sizeof b, "  id=0x%03X ctr=%lu\r\n", TN_A_ID, (unsigned long)a_ctr);
        tx_str(b);
        return;
    }
    for (uint32_t i = 0; i < TN_B_NMSG; i++) {
        fmt_milli(f, sizeof f, b_val[i]);
        snprintf(b, sizeof b, "  id=%u ctr=%lu valor=%s\r\n", b_msgs[i].id, (unsigned long)b_ctr[i], f);
        tx_str(b);
    }
}

static void cmd_help(void)
{
    tx_str("Comandos: STEP | SET <id 0-4> <valor> | AUTO | STAT | HELP\r\n");
}

static void handle_line(char *s)
{
    for (char *p = s; *p; p++)
        if (*p >= 'a' && *p <= 'z') *p = (char)(*p - 32);
    while (*s == ' ') s++;
    if (*s == '\0') return;

    if (strncmp(s, "STAT", 4) == 0)       { cmd_stat(); return; }
    if (strncmp(s, "HELP", 4) == 0)       { cmd_help(); return; }
    if (tn_is_node_a)                     { tx_str("ERR placa A so aceita STAT e HELP\r\n"); return; }
    if (strncmp(s, "STEP", 4) == 0)       { step_req = 1; return; }   /* resposta vem da interrupção */
    if (strncmp(s, "AUTO", 4) == 0) {
        for (uint32_t i = 0; i < TN_B_NMSG; i++) b_val[i] = b_msgs[i].base;
        tx_str("OK AUTO\r\n");
        return;
    }
    if (strncmp(s, "SET", 3) == 0) {
        char *end;
        long id = strtol(s + 3, &end, 10);
        if (end == s + 3 || id < 0 || id >= (long)TN_B_NMSG) { tx_str("ERR SET <id 0-4> <valor>\r\n"); return; }
        char *end2;
        float v = strtof(end, &end2);
        if (end2 == end) { tx_str("ERR SET <id 0-4> <valor>\r\n"); return; }
        b_val[id] = v;
        char b[64], f[24];
        fmt_milli(f, sizeof f, v);
        snprintf(b, sizeof b, "OK SET id=%ld valor=%s ctr=%lu\r\n", id, f, (unsigned long)b_ctr[id]);
        tx_str(b);
        return;
    }
    tx_str("ERR comando desconhecido; HELP\r\n");
}

static void poll_serial(void)
{
    static char line[48];
    static uint32_t n;
    USART_TypeDef *u = huart1.Instance;

    while (u->SR & (USART_SR_RXNE | USART_SR_ORE)) {
        char c = (char)(u->DR & 0xFF);                 /* ler DR também limpa ORE */
        if (c == '\r' || c == '\n') {
            line[n] = '\0';
            handle_line(line);
            n = 0;
        } else if (n < sizeof line - 1) {
            line[n++] = c;
        }
    }
}

/* ------------------------------------------------------------- pinos, LED, diag */
static void can_tx_open_drain(void)
{
    /* PB9 (CAN TX) em dreno aberto + 1 k para 5 V: mesmo esquema do firmware de bancada */
    GPIO_InitTypeDef g = {0};
    g.Pin   = GPIO_PIN_9;
    g.Mode  = GPIO_MODE_AF_OD;
    g.Pull  = GPIO_NOPULL;
    g.Speed = GPIO_SPEED_FREQ_HIGH;
    HAL_GPIO_Init(GPIOB, &g);
}

static void pins_init(void)
{
    GPIO_InitTypeDef g = {0};
    __HAL_RCC_GPIOA_CLK_ENABLE();
    g.Pin  = ROLE_PIN | STEP_PIN;
    g.Mode = GPIO_MODE_INPUT;
    g.Pull = GPIO_PULLUP;
    HAL_GPIO_Init(GPIOA, &g);
    HAL_Delay(2);
    tn_is_node_a = (HAL_GPIO_ReadPin(ROLE_PORT, ROLE_PIN) == GPIO_PIN_SET);
    can_tx_open_drain();
}

static void boot_signature(void)
{
    uint32_t flashes = tn_is_node_a ? 1u : 2u;
    LED_OFF(); HAL_Delay(300);
    for (uint32_t i = 0; i < flashes; i++) { LED_ON(); HAL_Delay(150); LED_OFF(); HAL_Delay(250); }
    HAL_Delay(300);
}

static void update_diag(void)
{
    static uint32_t prev;
    uint32_t esr = hcan.Instance->ESR;
    tn_tec  = (esr & CAN_ESR_TEC) >> CAN_ESR_TEC_Pos;
    tn_rec  = (esr & CAN_ESR_REC) >> CAN_ESR_REC_Pos;
    tn_epvf = (esr & CAN_ESR_EPVF) ? 1u : 0u;
    tn_boff = (esr & CAN_ESR_BOFF) ? 1u : 0u;
    if (tn_boff && !prev) tn_boff_events++;
    prev = tn_boff;
}

/*
 * Recuperação de bus-off por software (v2, TST-607). A bxCAN tem ABOM ligado e deveria sair do bus-off sozinha depois
 * de 128 x 11 bits recessivos; no curto CAN_H-GND de 02/12 a placa B ficou em bus-off por minutos e só voltou com reset.
 * Se o BOFF durar TN_BOFF_RESTART_MS, este laço faz o que o reset fazia, só na bxCAN: cancela as caixas de envio,
 * DeInit, reset da bxCAN pelo RCC (zera TEC/REC), Init e Start de novo. É a estratégia usual de nós automotivos (no AUTOSAR, o
 * CanSM reinicia o controlador após um tempo em bus-off). O TIM3 fica parado durante o reinício para nenhum envio
 * pegar a bxCAN no meio; os quadros agendados nesse intervalo não saem (o contador continua e mostra o buraco).
 */
#define TN_BOFF_RESTART_MS 500u

static void can_restart(void)
{
    NVIC_DisableIRQ(TIM3_IRQn);
    HAL_CAN_AbortTxRequest(&hcan, CAN_TX_MAILBOX0 | CAN_TX_MAILBOX1 | CAN_TX_MAILBOX2);
    (void)HAL_CAN_DeInit(&hcan);
    __HAL_RCC_CAN1_FORCE_RESET();                     /* o DeInit da HAL desliga o relógio ANTES de escrever */
    __HAL_RCC_CAN1_RELEASE_RESET();                   /* MCR.RESET (a escrita se perde); o reset do RCC zera TEC/REC */
    MX_CAN_Init();                                    /* Error_Handler se falhar: LED piscando rápido */
    can_tx_open_drain();                              /* o MspInit volta o PB9 para push-pull */
    if (HAL_CAN_Start(&hcan) != HAL_OK) Error_Handler();
    tn_boff_restarts++;
    NVIC_EnableIRQ(TIM3_IRQn);
}

static void poll_bus_off(uint32_t now)
{
    static uint32_t t_boff;                           /* 0 = não está em bus-off */
    if (!tn_boff) { t_boff = 0; return; }
    if (t_boff == 0) { t_boff = now ? now : 1u; return; }
    if (now - t_boff >= TN_BOFF_RESTART_MS) { can_restart(); t_boff = 0; }
}

static void update_led(uint32_t now)
{
    /* saudável: 1 Hz; error-warning/passive: 5 Hz; bus-off: aceso */
    static uint32_t last;
    if (tn_boff) { LED_ON(); return; }
    uint32_t half = (tn_epvf || tn_tec >= 96u) ? 100u : 500u;
    if (now - last >= half) { last = now; HAL_GPIO_TogglePin(LED_GPIO_Port, LED_Pin); }
}

static void poll_step_pin(uint32_t now)
{
    /* PA1 em GND (borda de descida, 50 ms de filtro) = STEP, só na placa B */
    static uint32_t prev = 1, t_low;
    uint32_t v = (HAL_GPIO_ReadPin(STEP_PORT, STEP_PIN) == GPIO_PIN_SET);
    if (prev && !v) t_low = now;
    if (!v && t_low && (now - t_low) >= 50u) { if (!tn_is_node_a) step_req = 1; t_low = 0; }
    prev = v;
}

static void timer_start(void)
{
    /* DWT: contador de ciclos (72 MHz) para a placa A carimbar a interrupção */
    CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk;
    DWT->CYCCNT = 0;
    DWT->CTRL  |= DWT_CTRL_CYCCNTENA_Msk;

    /* TIM3 em APB1; com APB1 dividido o relógio do temporizador é 2 x PCLK1 */
    uint32_t pclk1  = HAL_RCC_GetPCLK1Freq();
    uint32_t timclk = (RCC->CFGR & RCC_CFGR_PPRE1_2) ? 2u * pclk1 : pclk1;

    __HAL_RCC_TIM3_CLK_ENABLE();
    TIM3->CR1  = 0;
    TIM3->PSC  = (uint16_t)(timclk / 1000000u - 1u);                      /* 1 MHz */
    TIM3->ARR  = (uint16_t)((tn_is_node_a ? TN_A_PERIOD_US : 1000u) - 1u);
    TIM3->EGR  = TIM_EGR_UG;                                              /* carrega PSC/ARR */
    TIM3->SR   = 0;
    TIM3->DIER = TIM_DIER_UIE;
    NVIC_SetPriority(TIM3_IRQn, 0);                                       /* acima do SysTick (15) */
    NVIC_EnableIRQ(TIM3_IRQn);
    TIM3->CR1  = TIM_CR1_CEN;
}

/* ------------------------------------------------------------- API */
void test_node_init(void)
{
    pins_init();
    for (uint32_t i = 0; i < TN_B_NMSG; i++) b_val[i] = b_msgs[i].base;
    boot_signature();

    if (HAL_CAN_Start(&hcan) != HAL_OK) Error_Handler();   /* sem filtro: não lê nada, mas dá ACK */

    char b[96];
    snprintf(b, sizeof b, "\r\n%s placa=%s\r\n", TN_VERSION, tn_is_node_a ? "A" : "B");
    tx_str(b);
    cmd_help();

    timer_start();
}

void test_node_poll(void)
{
    uint32_t now = HAL_GetTick();

    poll_serial();
    poll_step_pin(now);

    if (step_done) {
        char b[96], f[24];
        fmt_milli(f, sizeof f, step_val);
        snprintf(b, sizeof b, "STEP id=0 ctr=%lu valor=%s ms=%lu\r\n",
                 (unsigned long)step_ctr, f, (unsigned long)step_ms);
        step_done = 0;
        tx_str(b);
    }

    update_diag();
    poll_bus_off(now);
    update_led(now);
}
