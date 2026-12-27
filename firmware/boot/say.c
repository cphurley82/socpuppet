/* What a boot program says, made of characters. */
#include "say.h"

void say(const char *text)
{
	for (; *text != '\0'; text++) {
		put(*text);
	}
}

/* "0x" and a number's hex digits, from the one `shift` bits up, down. */
static void say_digits(uintptr_t number, int shift)
{
	say("0x");
	for (; shift >= 0; shift -= 4) {
		put("0123456789abcdef"[(number >> shift) & 0xF]);
	}
}

void say_hex(uintptr_t number)
{
	int shift = 8 * sizeof(number) - 4;

	while (shift > 0 && ((number >> shift) & 0xF) == 0) {
		shift -= 4;
	}
	say_digits(number, shift);
}

void say_crc(uint32_t crc)
{
	say_digits(crc, 28);
}

void say_decimal(uint32_t number)
{
	char digits[10];
	int count = 0;

	do {
		digits[count++] = '0' + number % 10;
		number /= 10;
	} while (number != 0);
	while (count > 0) {
		put(digits[--count]);
	}
}
