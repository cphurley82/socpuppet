/*
 * How the firmware shows that it is alive in the middle of a long step.
 *
 * 🎓 A step may take seconds, and the card's CPU cannot tell one that is
 * long from a firmware that goes round in circles. So every loop that can be
 * long says, as it goes round, that it does. Nothing else beats for it: a
 * firmware that is stuck somewhere stops saying so, and that is how the CPU
 * finds it out.
 *
 * As often, it looks whether the CPU has asked for the list to be stopped.
 */
#ifndef SOCPUPPET_FIRMWARE_DSP_ENGINE_ALIVE_H_
#define SOCPUPPET_FIRMWARE_DSP_ENGINE_ALIVE_H_

#include <stdint.h>

#include "dsp.h"
#include "mailbox.h"

/*
 * The cycles from one sign to the next: 2 ms at most, where the contract
 * wants a new beat every 10. More signs than one a millisecond do no harm,
 * as the mailbox makes one beat of them.
 */
#define BETWEEN_SIGNS 2000000u

/* Has the compiler keep what follows out of a loop's way. */
#define SELDOM(condition) __builtin_expect(condition, 0)

/* Ends the list, as the CPU has asked, and has the firmware start afresh. */
_Noreturn void stop_the_list(void);

static inline void stop_if_asked(void)
{
	if (mailbox_read(DSP_ENGINE_MAILBOX_ASKED) & DSP_ENGINE_MAILBOX_ASKED_ABORT) {
		stop_the_list();
	}
}

/* When the next sign of life is due, by dsp_cycles(). */
extern uint32_t next_sign_of_life;

/*
 * From now. For the start of a list too: the count of cycles goes round, and
 * after a long sleep a time that is long past can look as if it is to come.
 */
static inline void put_off_the_next_sign(void)
{
	next_sign_of_life = dsp_cycles() + BETWEEN_SIGNS;
}

/*
 * The list is still being worked on. To be called at least every 3 ms or so.
 * It costs a few instructions: the sign itself is given only once it is due,
 * and only then does it look whether the CPU wants the list stopped.
 * 💡 It calls no function, so that one that calls it and no other need save
 * no registers.
 */
static inline void still_at_it(void)
{
	if (SELDOM((int32_t)(dsp_cycles() - next_sign_of_life) >= 0)) {
		put_off_the_next_sign();
		mailbox_write(DSP_ENGINE_MAILBOX_ALIVE, 1);
		stop_if_asked();
	}
}

/* The same, for a loop that goes number by number: at each 1024th. */
static inline void still_at_number(uint32_t number)
{
	if (SELDOM(number % 1024 == 0)) {
		still_at_it();
	}
}

#endif /* SOCPUPPET_FIRMWARE_DSP_ENGINE_ALIVE_H_ */
