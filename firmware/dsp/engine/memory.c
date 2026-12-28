#include "memory.h"

#include "mailbox.h"

/*
 * 🎓 An MMU (memory management unit) stands between a core and its bus, and
 * lets through only the addresses it has been told of, a page of them at a
 * time. This core's keeps its pages in a list of 128 entries, the TLB, that
 * the program writes itself. An entry can send a page somewhere else, as an
 * operating system has it do. Each here sends a page to its own address.
 */
#define TLB_ENTRIES 128u

/* Of an entry's upper half: it is there, in every address space. */
#define VALID  (1u << 31)
#define GLOBAL (1u << 30)

/*
 * Of its lower half: what may be done with the page. ⚠️ All of it, as the
 * core asks that only of a program that another is in charge of. This one
 * is in charge itself, so what keeps it off a page is that it is not there.
 */
#define ANYTHING 0xF0000000u

#define SMALLEST_PAGE_SHIFT 12
/* A page is 4 KiB, or 4 times that, and so on, up to 256 MiB. */
#define LARGEST_SIZE        8u

#define SYSCFG_MMU_ON (1u << 0)

/* Where the program is and how long, by its linker script. */
extern char dsp_memory_base[], dsp_memory_size[];

static void write_tlb(uint32_t entry, uint32_t upper, uint32_t lower)
{
	const uint64_t both = ((uint64_t)upper << 32) | lower;

	__asm__ volatile("tlbw(%0, %1)" : : "r"(both), "r"(entry));
}

static uint32_t page_of(uint32_t size)
{
	return 1u << (SMALLEST_PAGE_SHIFT + 2 * size);
}

/*
 * Maps the whole pages from `address`, `length` bytes of them, from entry
 * `entry` on. Returns the next entry that is free.
 *
 * 💡 Each page is the largest that may start there, at a multiple of its
 * size, and has no more than is left: there are three of a size at most
 * before the larger ones and three after, and 16 of the largest, so any
 * stretch of the map takes fewer entries than there are.
 */
static uint32_t map(uint32_t entry, uint32_t address, uint32_t length)
{
	while (length > 0) {
		uint32_t size = LARGEST_SIZE;

		while (address % page_of(size) != 0 || page_of(size) > length) {
			--size;
		}
		const uint32_t page = address >> SMALLEST_PAGE_SHIFT;

		/* The size is which bit is the lowest set, below the page. */
		write_tlb(entry++, VALID | GLOBAL | page, ANYTHING | (page << 1) | (1u << size));
		address += page_of(size);
		length -= page_of(size);
	}
	return entry;
}

void map_what_may_be_touched(void)
{
	uint32_t entry = 0;
	uint32_t syscfg;

	entry = map(entry, (uint32_t)dsp_memory_base, (uint32_t)dsp_memory_size);
	entry = map(entry, DSP_ENGINE_MAILBOX, page_of(0));
	entry = map(entry, DSP_INTERRUPT_CONTROLLER, page_of(0));
	entry = map(entry, mailbox_read(DSP_ENGINE_MAILBOX_MEMORY_ADDRESS),
		    mailbox_read(DSP_ENGINE_MAILBOX_MEMORY_LENGTH));
	while (entry < TLB_ENTRIES) {
		write_tlb(entry++, 0, 0);
	}
	__asm__ volatile("%0 = syscfg" : "=r"(syscfg));
	syscfg |= SYSCFG_MMU_ON;
	__asm__ volatile("syscfg = %0\n\tisync" : : "r"(syscfg));
}

bool is_in_the_cards_memory(uint64_t address, uint32_t length)
{
	const uint64_t start = mailbox_read(DSP_ENGINE_MAILBOX_MEMORY_ADDRESS);
	const uint64_t end = start + mailbox_read(DSP_ENGINE_MAILBOX_MEMORY_LENGTH);

	return address >= start && address + length <= end;
}
