#ifndef AHT20_TEST_STM32F1XX_HAL_H
#define AHT20_TEST_STM32F1XX_HAL_H

#include <stdint.h>
typedef struct { uint32_t CRL, ODR; } GPIO_TypeDef;
extern GPIO_TypeDef port;
extern struct clocks { uint32_t APB1ENR, APB2ENR; } clocks;
#define GPIOB (&port)
#define RCC (&clocks)
#define GPIO_PIN_6 (1u << 6)
#define GPIO_PIN_7 (1u << 7)
#define RCC_APB1ENR_I2C1EN (1u << 21)
#define RCC_APB2ENR_IOPBEN (1u << 3)
#define __HAL_RCC_GPIOB_CLK_ENABLE() (RCC->APB2ENR |= RCC_APB2ENR_IOPBEN)
#define __HAL_RCC_GPIOB_CLK_DISABLE() (RCC->APB2ENR &= ~RCC_APB2ENR_IOPBEN)
typedef enum { GPIO_PIN_RESET, GPIO_PIN_SET } GPIO_PinState;
void HAL_GPIO_WritePin(GPIO_TypeDef *gpio, uint16_t pins, GPIO_PinState state);
GPIO_PinState HAL_GPIO_ReadPin(GPIO_TypeDef *gpio, uint16_t pin);

#endif
