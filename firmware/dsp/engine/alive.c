#include "alive.h"

#include "socpuppet/regs/tensor_engine.h"

uint32_t next_sign_of_life;

/*
 * From the middle of a step, however deep: to start afresh is the short way
 * out, as there is nothing in the firmware's memory to keep.
 */
void stop_the_list(void)
{
	mailbox_write(DSP_ENGINE_MAILBOX_ENDED, TENSOR_ENGINE_FAULT_ABORTED);
	dsp_restart();
}
