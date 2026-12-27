/* A boot image, as a boot program looks at one. */
#include "image.h"

#include "crc32.h"
#include "say.h"

static uint32_t word(uintptr_t address)
{
	return *(const volatile uint32_t *)address;
}

/*
 * An address from its two words in the header. A 32-bit CPU has no use
 * for the high one.
 */
static uintptr_t address_at(uintptr_t low_word)
{
	uintptr_t address = word(low_word);

#if __riscv_xlen == 64
	address |= (uintptr_t)word(low_word + 4) << 32;
#endif
	return address;
}

/* The image's name, which has no zero after it when it fills its place. */
void image_say_name(uintptr_t header)
{
	const volatile char *name = (const volatile char *)(header + BOOT_IMAGE_HEADER_NAME);

	say_who();
	for (unsigned int at = 0; at < BOOT_IMAGE_HEADER_NAME_SIZE && name[at] != '\0'; at++) {
		put(name[at]);
	}
}

bool image_is_one(uintptr_t header)
{
	return word(header + BOOT_IMAGE_HEADER_MAGIC) == BOOT_IMAGE_HEADER_MAGIC_NUMBER;
}

bool image_is_for_this_cpu(uintptr_t header)
{
	uint32_t xlen = word(header + BOOT_IMAGE_HEADER_XLEN);

	if (xlen == __riscv_xlen) {
		return true;
	}
	image_say_name(header);
	say(" is a ");
	say_decimal(xlen);
	say("-bit image, and this is a ");
	say_decimal(__riscv_xlen);
	say("-bit CPU\n");
	return false;
}

uint32_t image_length(uintptr_t header)
{
	return word(header + BOOT_IMAGE_HEADER_LENGTH);
}

uintptr_t image_load_address(uintptr_t header)
{
	return address_at(header + BOOT_IMAGE_HEADER_LOAD_ADDRESS_LOW);
}

static uintptr_t image_entry(uintptr_t header)
{
	return address_at(header + BOOT_IMAGE_HEADER_ENTRY_LOW);
}

/*
 * The sum is of what is now in RAM, which is what would run: a byte that
 * went wrong on the way is caught as one that was wrong to begin with is.
 */
bool image_is_whole(uintptr_t header)
{
	uint32_t expected = word(header + BOOT_IMAGE_HEADER_CRC);
	uint32_t found = crc32(image_load_address(header), image_length(header));

	if (found == expected) {
		return true;
	}
	image_say_name(header);
	say(": bad CRC: its header says ");
	say_crc(expected);
	say(", and its bytes come to ");
	say_crc(found);
	say("\n");
	return false;
}

void image_say_it_starts(uintptr_t header)
{
	image_say_name(header);
	say(": ");
	say_decimal(image_length(header));
	say(" bytes to ");
	say_hex(image_load_address(header));
	say(", jumping to ");
	say_hex(image_entry(header));
	say("\n");
}

/*
 * As every RISC-V stage of a boot starts the next: the hart's number in
 * a0 and, in a1, what the image's header says to pass on, which for
 * OpenSBI is the address of its devicetree.
 */
void image_start(uintptr_t header)
{
	uintptr_t hart;

	__asm__ volatile("csrr %0, mhartid" : "=r"(hart));
	/*
	 * The program's bytes were written as data, and a CPU with an
	 * instruction cache may hold what was there before: this has it look
	 * again. Every CPU here has it, which the assembler has to be told.
	 */
	__asm__ volatile(".option push\n"
			 ".option arch, +zifencei\n"
			 "fence.i\n"
			 ".option pop");
	((void (*)(uintptr_t, uintptr_t))image_entry(header))(
		hart, address_at(header + BOOT_IMAGE_HEADER_ARGUMENT_LOW));
}
