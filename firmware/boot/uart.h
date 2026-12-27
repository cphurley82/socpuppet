/*
 * The console: a 16550 UART, which can be written to at power-on without
 * setting anything up. UART_BASE is the board's.
 */
#ifndef SOCPUPPET_FIRMWARE_BOOT_UART_H_
#define SOCPUPPET_FIRMWARE_BOOT_UART_H_

#include <stdint.h>

/* A 16550's transmit register, and the bit that says it has room. */
#define UART_THR (*(volatile uint8_t *)(UART_BASE + 0))
#define UART_LSR (*(volatile uint8_t *)(UART_BASE + 5))
#define LSR_THRE 0x20

static inline void uart_put(char character)
{
	while ((UART_LSR & LSR_THRE) == 0) {
	}
	UART_THR = (uint8_t)character;
}

#endif /* SOCPUPPET_FIRMWARE_BOOT_UART_H_ */
