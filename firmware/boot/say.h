/*
 * How a boot program says things: text and numbers, a character at a
 * time, with no C library under it.
 */
#ifndef SOCPUPPET_FIRMWARE_BOOT_SAY_H_
#define SOCPUPPET_FIRMWARE_BOOT_SAY_H_

#include <stdint.h>

/*
 * Two that each program has its own of: where a character goes, and the
 * name of the program, "rom: ", which every line starts with.
 */
void put(char character);
void say_who(void);

void say(const char *text);

/* A number as "0x" and its hex digits, with no zeros in front. */
void say_hex(uintptr_t number);

/* A CRC, which is always written with all eight of its digits. */
void say_crc(uint32_t crc);

void say_decimal(uint32_t number);

#endif /* SOCPUPPET_FIRMWARE_BOOT_SAY_H_ */
