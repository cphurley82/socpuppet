/*
 * What the firmware may touch: its program, the engine's registers, and
 * the card's memory that the engine is given.
 */
#ifndef SOCPUPPET_FIRMWARE_DSP_ENGINE_MEMORY_H_
#define SOCPUPPET_FIRMWARE_DSP_ENGINE_MEMORY_H_

#include <stdbool.h>
#include <stdint.h>

/*
 * Switches the core's MMU on, with that mapped and nothing else. From here
 * on, a load, a store or a call to anywhere else is a fault (dsp_fault).
 */
void map_what_may_be_touched(void);

/*
 * Whether the `length` bytes at `address` are all in the card's memory that
 * the engine is given. The address is 64 bits, so that one past the end of
 * the 32-bit map is nowhere, and not at its start.
 */
bool is_in_the_cards_memory(uint64_t address, uint32_t length);

#endif /* SOCPUPPET_FIRMWARE_DSP_ENGINE_MEMORY_H_ */
