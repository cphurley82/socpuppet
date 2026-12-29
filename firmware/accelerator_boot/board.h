/*
 * Where the accelerator card has what its boot programs use, the ROM and
 * the loader both. tests/python/test_rom_firmware.py holds them to the
 * board.
 *
 * All the memory they use is the SRAM beside the CPU:
 *
 *	SRAM_BASE      the firmware, once the loader has fetched it
 *	               (the loader, once the ROM has, is near the end of
 *	               it, where loader/loader.ld says)
 *	BOOT_RAM_BASE  the line that is being said, and from STACK_TOP down
 *	               the stack: the ROM's, and then the loader's
 *
 * 🎓 A real card's big memory is of no use to them either: DRAM answers
 * only once a program has set its controller up, and on such a card that
 * is the loader's first job.
 */
#ifndef SOCPUPPET_FIRMWARE_ACCELERATOR_BOOT_BOARD_H_
#define SOCPUPPET_FIRMWARE_ACCELERATOR_BOOT_BOARD_H_

/* The console: a 16550 UART, its registers a byte apart. */
#define UART_BASE     0x10000000
/* The frontend, the card's face to its host, and the DMA engine. */
#define FRONTEND_BASE 0x10010000
#define DMA_BASE      0x10020000

/* The interrupt controller, and which of its sources the frontend is. */
#define PLIC_BASE       0x0C000000
#define FRONTEND_SOURCE 0x1

/* The watchdog, a SiFive FE310's. Its configuration register, 0 of which is
 * off, and the register that takes a key before each write. */
#define WATCHDOG_BASE          0x00101000
#define WATCHDOG_CONFIGURATION 0x00
#define WATCHDOG_KEY           0x1C
#define WATCHDOG_UNLOCK        0x51F15E

#define SRAM_BASE     0x20000000
/* Not the board's to say, but these programs': the last 4 KiB. */
#define BOOT_RAM_BASE 0x2003F000
/* One byte past the end of the SRAM. */
#define STACK_TOP     0x20040000

#endif /* SOCPUPPET_FIRMWARE_ACCELERATOR_BOOT_BOARD_H_ */
