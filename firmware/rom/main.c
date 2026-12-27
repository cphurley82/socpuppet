/*
 * socpuppet's boot ROM: what a CPU runs first when it boots as silicon
 * does. It asks the system controller where its image is, finds the image
 * in the flash, copies it into RAM and jumps to it.
 *
 * It is a zero-stage bootloader, the smallest thing that can start a
 * bigger one, and it has no Zephyr in it: a ROM is written when the chip
 * is made, and has to do with what is there at power-on. That is a UART it
 * can write to without setting anything up, a flash that reads like
 * memory, and no memory of its own but a stack.
 *
 * What it knows of an image, and how it says things, it shares with
 * socpuppet's other boot programs: firmware/boot. Where the UART, the
 * system controller and the top of RAM are comes from board_rv64.h or
 * board_rv32.h, which the build includes ahead of this.
 */
#include <stdint.h>

#include <socpuppet/regs/system_controller.h>

#include "../boot/image.h"
#include "../boot/say.h"
#include "../boot/uart.h"

void put(char character)
{
	uart_put(character);
}

void say_who(void)
{
	say("rom: ");
}

/*
 * A register's width at a time, and what is left a byte at a time. The
 * flash is read through volatile pointers because it is a device: each
 * read is one access of that size, and the compiler may not make a call
 * to memcpy of the loop, which a ROM does not have.
 */
static void copy(uintptr_t to, uintptr_t from, uint32_t length)
{
	uint32_t done = 0;

	for (; length - done >= sizeof(uintptr_t); done += sizeof(uintptr_t)) {
		*(volatile uintptr_t *)(to + done) = *(const volatile uintptr_t *)(from + done);
	}
	for (; done < length; done++) {
		*(volatile uint8_t *)(to + done) = *(const volatile uint8_t *)(from + done);
	}
}

/* Returns only if there is nothing to jump to, and the CPU then stops. */
void boot_main(void)
{
	uintptr_t header =
		*(const volatile uint32_t *)(SYSCON_BASE + SYSTEM_CONTROLLER_BOOT_ADDRESS);

	if (!image_is_one(header)) {
		say_who();
		say("no image at ");
		say_hex(header);
		say("\n");
		return;
	}
	if (!image_is_for_this_cpu(header)) {
		return;
	}
	copy(image_load_address(header), header + BOOT_IMAGE_HEADER_SIZE, image_length(header));
	if (!image_is_whole(header)) {
		return;
	}
	image_say_it_starts(header);
	image_start(header);
}
