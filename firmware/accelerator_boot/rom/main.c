/*
 * The ROM of an accelerator card with no flash: what its CPU runs first,
 * at power-on and after every reset. It says it is there, waits for the
 * card's host to offer it a loader, copies that in, checks it, and jumps
 * to it. A loader it cannot start it refuses, with the reason, and waits
 * for another.
 *
 * firmware/rom is the same for a CPU with a flash, and both share
 * firmware/boot. This one is a program of its own because a ROM is made
 * for its chip: that one runs on the SSD's controller too, which has
 * another device where this card has its frontend.
 */
#include <stdint.h>

#include "../../boot/image.h"
#include "../host.h"

const char program_name[] = "rom: ";

static uint32_t from_the_offer(uint32_t offset, uint32_t length, uintptr_t to)
{
	if (offset + length > frontend_get(ACCELERATOR_FRONTEND_LOADER_LENGTH)) {
		return host_refuse_cut_short();
	}
	return host_copy_in(ACCELERATOR_FRONTEND_LOADER_ADDRESS_LOW, offset, length, to);
}

/*
 * Switches the card's watchdog off. The host's reset of the card does not reach
 * it, so what the last firmware left of it is still counting, and the ROM waits
 * for its host as long as that takes. The firmware switches it on again.
 */
static void stop_the_watchdog(void)
{
	*(volatile uint32_t *)(WATCHDOG_BASE + WATCHDOG_KEY) = WATCHDOG_UNLOCK;
	*(volatile uint32_t *)(WATCHDOG_BASE + WATCHDOG_CONFIGURATION) = 0;
}

void boot_main(void)
{
	uint32_t header[BOOT_IMAGE_HEADER_SIZE / sizeof(uint32_t)];
	uint32_t result;

	stop_the_watchdog();
	host_start(ACCELERATOR_FRONTEND_BOOT_STAGE_ROM);
	do {
		host_wait_for(ACCELERATOR_FRONTEND_STATUS_LOADER_OFFERED);
		result = host_take_image((uintptr_t)header, BOOT_RAM_BASE, from_the_offer);
		frontend_set(ACCELERATOR_FRONTEND_LOADER_RESULT, result);
	} while (result != ACCELERATOR_FRONTEND_LOADER_RESULT_ACCEPTED);
	image_start((uintptr_t)header);
}
