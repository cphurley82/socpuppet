#include "memory.h"

#include "mailbox.h"

bool is_in_the_cards_memory(uint64_t address, uint32_t length)
{
	const uint64_t start = mailbox_read(DSP_ENGINE_MAILBOX_MEMORY_ADDRESS);
	const uint64_t end = start + mailbox_read(DSP_ENGINE_MAILBOX_MEMORY_LENGTH);

	return address >= start && address + length <= end;
}
