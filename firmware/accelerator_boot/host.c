/* The card's host, as its boot programs deal with it. */
#include "host.h"

#include <stdbool.h>

#include <socpuppet/regs/dma_engine.h>

#include "../boot/image.h"
#include "../boot/say.h"
#include "../boot/uart.h"

/* The most of a line that goes to the host at once: longer than any here. */
#define LINE_ROOM 128

/* The PLIC's registers, as every PLIC has them, for its first context. */
#define PLIC_PRIORITY(source) (4U * (source))
#define PLIC_ENABLE           0x002000U
#define PLIC_CLAIM            0x200004U
/* The CPU's: which interrupts wake it, and the external one's bit there. */
#define MIE_MEIE              (1U << 11)

static volatile uint32_t *reg(uintptr_t base, uint32_t offset)
{
	return (volatile uint32_t *)(base + offset);
}

uint32_t frontend_get(uint32_t offset)
{
	return *reg(FRONTEND_BASE, offset);
}

void frontend_set(uint32_t offset, uint32_t value)
{
	*reg(FRONTEND_BASE, offset) = value;
}

/*
 * Has the frontend's interrupt wake the CPU, or not. A PLIC, which is
 * RISC-V's usual interrupt controller, wants a priority for the source and
 * a bit that enables it, and the CPU a bit in its `mie` register. The CPU
 * takes no interrupt here, since it is never told to (mstatus.MIE): one
 * that is pending ends its `wfi`, and it goes on from there.
 */
static void listen(uint32_t happened)
{
	uint32_t external = MIE_MEIE;

	frontend_set(ACCELERATOR_FRONTEND_INTERRUPT_ENABLE, happened);
	*reg(PLIC_BASE, PLIC_PRIORITY(FRONTEND_SOURCE)) = happened != 0;
	*reg(PLIC_BASE, PLIC_ENABLE) = happened != 0 ? 1U << FRONTEND_SOURCE : 0;
	if (happened != 0) {
		__asm__ volatile("csrs mie, %0" ::"r"(external));
	} else {
		__asm__ volatile("csrc mie, %0" ::"r"(external));
	}
}

void host_wait_for(uint32_t happened)
{
	listen(happened);
	while ((frontend_get(ACCELERATOR_FRONTEND_STATUS) & happened) == 0) {
		__asm__ volatile("wfi");
		/*
		 * Claimed and completed, or the PLIC would go on saying that
		 * something is pending. If nothing is, the claim is 0, and
		 * completing that does nothing.
		 */
		*reg(PLIC_BASE, PLIC_CLAIM) = *reg(PLIC_BASE, PLIC_CLAIM);
	}
	frontend_set(ACCELERATOR_FRONTEND_STATUS, happened);
	/* The next program finds the interrupts as they are at power-on. */
	listen(0);
}

/*
 * Has the DMA engine copy between the host's memory, from `there` on, and
 * the card's, and waits for it. The fences are for the compiler and the
 * CPU both: the engine reads and writes the memory behind their backs.
 */
static bool dma(uint32_t command, uint64_t there, uintptr_t here, uint32_t length)
{
	uint32_t status;

	*reg(DMA_BASE, DMA_ENGINE_HOST_ADDRESS_LOW) = (uint32_t)there;
	*reg(DMA_BASE, DMA_ENGINE_HOST_ADDRESS_HIGH) = (uint32_t)(there >> 32);
	*reg(DMA_BASE, DMA_ENGINE_LOCAL_ADDRESS) = here;
	*reg(DMA_BASE, DMA_ENGINE_LENGTH) = length;
	__asm__ volatile("fence" ::: "memory");
	*reg(DMA_BASE, DMA_ENGINE_COMMAND) = command;
	do {
		status = *reg(DMA_BASE, DMA_ENGINE_STATUS);
	} while ((status & DMA_ENGINE_STATUS_BUSY) != 0);
	__asm__ volatile("fence" ::: "memory");
	return (status & DMA_ENGINE_STATUS_ERROR) == 0;
}

/* An address in the host's memory, from a pair of the frontend's registers. */
static uint64_t host_address(uint32_t address_low)
{
	return (uint64_t)frontend_get(address_low + 4) << 32 | frontend_get(address_low);
}

/*
 * It is said in two halves, 0x1_80040000, because it has 64 bits and the
 * card's CPU 32.
 */
static void say_host_address(uint64_t address)
{
	say_hex(address >> 32);
	put('_');
	for (int shift = 28; shift >= 0; shift -= 4) {
		put("0123456789abcdef"[((uint32_t)address >> shift) & 0xF]);
	}
}

uint32_t host_copy_in(uint32_t address_low, uint32_t offset, uint32_t length, uintptr_t to)
{
	uint64_t from = host_address(address_low) + offset;

	if (dma(DMA_ENGINE_COMMAND_FROM_HOST, from, to, length)) {
		return ACCELERATOR_FRONTEND_IMAGE_RESULT_NONE;
	}
	say_who();
	say("the host's memory could not be read at ");
	say_host_address(from);
	say("\n");
	return ACCELERATOR_FRONTEND_IMAGE_RESULT_HOST_MEMORY;
}

/*
 * The line that is being said, on its way to the host. It is at an address
 * of its own and not a variable, since a ROM has no memory for variables.
 */
struct line {
	uint32_t length;
	char text[LINE_ROOM];
};
#define LINE ((struct line *)BOOT_RAM_BASE)

/*
 * Puts the line at the end of the boot log in the host's memory, or as
 * much of it as there is room for. A log the host has no memory for is
 * left as it is: there is nobody to tell.
 */
static void send_the_line(void)
{
	uint32_t logged = frontend_get(ACCELERATOR_FRONTEND_BOOT_LOG_LENGTH);
	uint32_t size = frontend_get(ACCELERATOR_FRONTEND_BOOT_LOG_SIZE);
	uint32_t room = size > logged ? size - logged : 0;
	uint32_t length = LINE->length < room ? LINE->length : room;
	uint64_t log = host_address(ACCELERATOR_FRONTEND_BOOT_LOG_ADDRESS_LOW);

	LINE->length = 0;
	if (length != 0 &&
	    dma(DMA_ENGINE_COMMAND_TO_HOST, log + logged, (uintptr_t)LINE->text, length)) {
		frontend_set(ACCELERATOR_FRONTEND_BOOT_LOG_LENGTH, logged + length);
	}
}

/* To the console at once, and to the host a line at a time. */
void put(char character)
{
	uart_put(character);
	LINE->text[LINE->length++] = character;
	if (character == '\n' || LINE->length == LINE_ROOM) {
		send_the_line();
	}
}

/*
 * Every line starts here, and starts afresh. What is in memory may not be
 * the end of the last line: after a jump the memory is the next program's
 * to write in, and if that traps with no handler of its own, start.S has
 * this program say so.
 */
void say_who(void)
{
	LINE->length = 0;
	say(program_name);
}

void host_start(uint32_t stage)
{
	frontend_set(ACCELERATOR_FRONTEND_BOOT_STAGE, stage);
}

/* Whether the program goes in the SRAM, and before `end`. */
static bool there_is_room(uintptr_t header, uintptr_t end)
{
	uintptr_t to = image_load_address(header);
	uint32_t length = image_length(header);

	if (to >= SRAM_BASE && to <= end && length <= end - to) {
		return true;
	}
	image_say_name(header);
	say(": no room for ");
	say_decimal(length);
	say(" bytes at ");
	say_hex(to);
	say("\n");
	return false;
}

uint32_t host_take_image(uintptr_t header, uintptr_t end, fetch_t fetch)
{
	uint32_t refused = fetch(0, BOOT_IMAGE_HEADER_SIZE, header);

	if (refused != ACCELERATOR_FRONTEND_IMAGE_RESULT_NONE) {
		return refused;
	}
	if (!image_is_one(header)) {
		say_who();
		say("what the host has is not an image\n");
		return ACCELERATOR_FRONTEND_IMAGE_RESULT_NOT_AN_IMAGE;
	}
	if (!image_is_for_this_cpu(header)) {
		return ACCELERATOR_FRONTEND_IMAGE_RESULT_WRONG_WIDTH;
	}
	if (!there_is_room(header, end)) {
		return ACCELERATOR_FRONTEND_IMAGE_RESULT_TOO_BIG;
	}
	refused = fetch(BOOT_IMAGE_HEADER_SIZE, image_length(header), image_load_address(header));
	if (refused != ACCELERATOR_FRONTEND_IMAGE_RESULT_NONE) {
		return refused;
	}
	if (!image_is_whole(header)) {
		return ACCELERATOR_FRONTEND_IMAGE_RESULT_BAD_CRC;
	}
	image_say_it_starts(header);
	return ACCELERATOR_FRONTEND_IMAGE_RESULT_ACCEPTED;
}

uint32_t host_image_is_cut_short(void)
{
	say_who();
	say("the host has less of the image than there is\n");
	return ACCELERATOR_FRONTEND_IMAGE_RESULT_CUT_SHORT;
}
