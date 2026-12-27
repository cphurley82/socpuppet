/*
 * The loader of an accelerator card with no flash: a small program whose
 * one job is to fetch a bigger one. The card's ROM copied it in from the
 * host's memory and jumped to it. It asks the host for the card's
 * firmware, a piece at a time, checks it, says what became of it, and
 * jumps to it. A firmware it cannot start leaves it here: the host has
 * read why, and resets the card to try again.
 */
#include <stdint.h>

#include "../../boot/image.h"
#include "../../boot/say.h"
#include "../host.h"

/*
 * The most it asks for at once, and where in the image each piece ends: at
 * a multiple of this. 💡 It is the size of a page, the unit an operating
 * system hands memory out in. The pages of a host's file may be anywhere
 * in its memory, and it answers with one address, so a piece must not
 * cross from one page into the next.
 */
#define PIECE 4096U

const char program_name[] = "loader: ";

/* Asks the host for something, and returns its answer. */
static uint32_t ask(uint32_t what)
{
	frontend_set(ACCELERATOR_FRONTEND_IMAGE_ASK, what);
	host_wait_for(ACCELERATOR_FRONTEND_STATUS_IMAGE_ANSWERED);
	return frontend_get(ACCELERATOR_FRONTEND_IMAGE_ANSWER);
}

static uint32_t a_piece(uint32_t offset, uint32_t length, uintptr_t to)
{
	frontend_set(ACCELERATOR_FRONTEND_IMAGE_OFFSET, offset);
	frontend_set(ACCELERATOR_FRONTEND_IMAGE_LENGTH, length);
	switch (ask(ACCELERATOR_FRONTEND_IMAGE_ASK_READ)) {
	case ACCELERATOR_FRONTEND_IMAGE_ANSWER_OK:
		return host_copy_in(ACCELERATOR_FRONTEND_IMAGE_ADDRESS_LOW, 0, length, to);
	case ACCELERATOR_FRONTEND_IMAGE_ANSWER_NOT_IN_IMAGE:
		return host_refuse_cut_short();
	default:
		say_who();
		say("the host has no image ");
		say_decimal(frontend_get(ACCELERATOR_FRONTEND_IMAGE_NUMBER));
		say("\n");
		return ACCELERATOR_FRONTEND_IMAGE_RESULT_MISSING;
	}
}

static uint32_t by_asking(uint32_t offset, uint32_t length, uintptr_t to)
{
	uint32_t refused = ACCELERATOR_FRONTEND_IMAGE_RESULT_NONE;

	while (length != 0 && refused == ACCELERATOR_FRONTEND_IMAGE_RESULT_NONE) {
		uint32_t to_the_pages_end = PIECE - offset % PIECE;
		uint32_t piece = length < to_the_pages_end ? length : to_the_pages_end;

		refused = a_piece(offset, piece, to);
		offset += piece;
		length -= piece;
		to += piece;
	}
	return refused;
}

/* Returns only if there is no firmware to jump to, and the CPU then stops. */
void boot_main(void)
{
	/* The loader's first instruction, in start.S. */
	extern const char _start[];
	uint32_t header[BOOT_IMAGE_HEADER_SIZE / sizeof(uint32_t)];
	uint32_t result;

	host_start(ACCELERATOR_FRONTEND_BOOT_STAGE_LOADER);
	frontend_set(ACCELERATOR_FRONTEND_IMAGE_NUMBER, ACCELERATOR_FRONTEND_IMAGE_NUMBER_FIRMWARE);
	result = host_take_image((uintptr_t)header, (uintptr_t)_start, by_asking);
	frontend_set(ACCELERATOR_FRONTEND_IMAGE_RESULT, result);
	ask(ACCELERATOR_FRONTEND_IMAGE_ASK_END);
	ask(ACCELERATOR_FRONTEND_IMAGE_ASK_DONE);
	if (result == ACCELERATOR_FRONTEND_IMAGE_RESULT_ACCEPTED) {
		image_start((uintptr_t)header);
	}
}
