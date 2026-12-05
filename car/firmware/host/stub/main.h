/* stub/main.h -- just enough of the STM32 HAL for baja_node.c to compile and
 * run on the PC inside node_sim.c. Values match the real CMSIS/HAL where the
 * code depends on them (ESR bit positions, filter register layout). */
#ifndef STUB_MAIN_H
#define STUB_MAIN_H
#include <stdint.h>

typedef enum { HAL_OK = 0, HAL_ERROR = 1 } HAL_StatusTypeDef;
typedef enum { GPIO_PIN_RESET = 0, GPIO_PIN_SET = 1 } GPIO_PinState;
#define DISABLE 0u
#define ENABLE  1u

typedef struct { int unused; } GPIO_TypeDef;
typedef struct { uint32_t Pin, Mode, Pull, Speed; } GPIO_InitTypeDef;
extern GPIO_TypeDef stub_gpioa, stub_gpiob, stub_gpioc;
#define GPIOA (&stub_gpioa)
#define GPIOB (&stub_gpiob)
#define GPIOC (&stub_gpioc)
#define GPIO_PIN_0  0x0001u
#define GPIO_PIN_9  0x0200u
#define GPIO_PIN_13 0x2000u
#define GPIO_MODE_INPUT       0x00u
#define GPIO_MODE_AF_OD       0x12u
#define GPIO_PULLUP           0x01u
#define GPIO_SPEED_FREQ_HIGH  0x03u
#define LED_Pin       GPIO_PIN_13
#define LED_GPIO_Port GPIOC
#define __HAL_RCC_GPIOA_CLK_ENABLE() do { } while (0)

void HAL_GPIO_Init(GPIO_TypeDef *port, GPIO_InitTypeDef *init);
GPIO_PinState HAL_GPIO_ReadPin(GPIO_TypeDef *port, uint16_t pin);
void HAL_GPIO_WritePin(GPIO_TypeDef *port, uint16_t pin, GPIO_PinState s);
void HAL_GPIO_TogglePin(GPIO_TypeDef *port, uint16_t pin);
uint32_t HAL_GetTick(void);
void HAL_Delay(uint32_t ms);
void Error_Handler(void);

#define CAN_ID_STD             0x0u
#define CAN_RTR_DATA           0x0u
#define CAN_RX_FIFO0           0x0u
#define CAN_FILTERMODE_IDMASK  0x0u
#define CAN_FILTERSCALE_32BIT  0x1u
#define CAN_MODE_NORMAL        0x0u
#define CAN_ESR_EPVF      0x00000002u
#define CAN_ESR_BOFF      0x00000004u
#define CAN_ESR_LEC_Pos   4u
#define CAN_ESR_LEC       0x00000070u
#define CAN_ESR_TEC_Pos   16u
#define CAN_ESR_TEC       0x00FF0000u
#define CAN_ESR_REC_Pos   24u
#define CAN_ESR_REC       0xFF000000u

typedef struct { uint32_t StdId, ExtId, IDE, RTR, DLC, TransmitGlobalTime; } CAN_TxHeaderTypeDef;
typedef struct { uint32_t StdId, ExtId, IDE, RTR, DLC, Timestamp, FilterMatchIndex; } CAN_RxHeaderTypeDef;
typedef struct {
    uint32_t FilterIdHigh, FilterIdLow, FilterMaskIdHigh, FilterMaskIdLow;
    uint32_t FilterFIFOAssignment, FilterBank, FilterMode, FilterScale;
    uint32_t FilterActivation, SlaveStartFilterBank;
} CAN_FilterTypeDef;
typedef struct { volatile uint32_t ESR; } CAN_TypeDef;
typedef struct { uint32_t Mode; } CAN_InitTypeDef;
typedef struct { CAN_TypeDef *Instance; CAN_InitTypeDef Init; } CAN_HandleTypeDef;

HAL_StatusTypeDef HAL_CAN_ConfigFilter(CAN_HandleTypeDef *h, CAN_FilterTypeDef *f);
HAL_StatusTypeDef HAL_CAN_Start(CAN_HandleTypeDef *h);
uint32_t HAL_CAN_GetTxMailboxesFreeLevel(CAN_HandleTypeDef *h);
HAL_StatusTypeDef HAL_CAN_AddTxMessage(CAN_HandleTypeDef *h, CAN_TxHeaderTypeDef *hdr,
                                       uint8_t data[], uint32_t *mailbox);
uint32_t HAL_CAN_GetRxFifoFillLevel(CAN_HandleTypeDef *h, uint32_t fifo);
HAL_StatusTypeDef HAL_CAN_GetRxMessage(CAN_HandleTypeDef *h, uint32_t fifo,
                                       CAN_RxHeaderTypeDef *hdr, uint8_t data[]);
#endif
