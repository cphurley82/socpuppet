/* The firmware's side of the engine's mailbox: regs/dsp_engine_mailbox.rdl. */
#ifndef SOCPUPPET_FIRMWARE_DSP_ENGINE_MAILBOX_H_
#define SOCPUPPET_FIRMWARE_DSP_ENGINE_MAILBOX_H_

#include <stdint.h>

#include "socpuppet/regs/dsp_engine_mailbox.h"

/* DSP_ENGINE_MAILBOX, where the core finds it, comes from the build. */
static inline uint32_t mailbox_read(uint32_t offset)
{
	return *(volatile uint32_t *)(DSP_ENGINE_MAILBOX + offset);
}

static inline void mailbox_write(uint32_t offset, uint32_t value)
{
	*(volatile uint32_t *)(DSP_ENGINE_MAILBOX + offset) = value;
}

#endif /* SOCPUPPET_FIRMWARE_DSP_ENGINE_MAILBOX_H_ */
