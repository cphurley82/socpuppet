/*
 * What the start-up code (start.S) gives a program for the DSP core, and
 * what it wants of one.
 *
 * A program is bare metal: there is no operating system, and with the MMU
 * off an address is the bus's.
 */
#ifndef SOCPUPPET_FIRMWARE_DSP_H_
#define SOCPUPPET_FIRMWARE_DSP_H_

#include <stdint.h>

/*
 * The interrupt controller, in front of the core's own few interrupts.
 * DSP_INTERRUPT_CONTROLLER, where the core finds it, is the platform's, and
 * comes from the build. Each register is a bit for each input.
 */
#define DSP_INTERRUPT_ENABLE_SET 0x200u

/* The program: called once the core is ready to run C. */
void dsp_main(void);

/*
 * Called if the program faults, on a stack of its own. `cause` is the
 * architecture's number for what went wrong, `at` the instruction, and
 * `address`, for an access that failed, where it was to. A program that
 * does not define it goes quiet instead. Once it returns, the core sleeps
 * until it is reset.
 */
void dsp_fault(uint32_t cause, uint32_t at, uint32_t address);

/*
 * Starts the program afresh, from anywhere in it, dsp_fault too: as after a
 * reset, but for the interrupt inputs, which stay armed or not as they are.
 */
_Noreturn void dsp_restart(void);

/*
 * Lets one interrupt come from `input`, 0 to 31. The controller switches an
 * input off as it delivers its interrupt, so each is asked for again. A
 * rise while the input is off is kept, and comes as soon as it is armed.
 */
static inline void dsp_arm_interrupt(unsigned int input)
{
	*(volatile uint32_t *)(DSP_INTERRUPT_CONTROLLER + DSP_INTERRUPT_ENABLE_SET) = 1u << input;
}

/* Sleeps until the interrupt armed at `input` has come, if it has not. */
void dsp_wait_for_interrupt(unsigned int input);

#endif /* SOCPUPPET_FIRMWARE_DSP_H_ */
