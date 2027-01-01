/*
 * How the firmware notices that a tensor engine has crashed, and has it work
 * again.
 *
 * A crashed engine is one that can no longer be believed: it hangs, it is deaf,
 * it says that it has trapped, or what it says is nonsense. All that there is to
 * tell it by is the engine's registers. A well engine may be on its list for as
 * long as other cards make it, but it shows a sign of life all the while.
 *
 * Nothing here waits. The loop in main.c comes by, and each look compares what
 * it finds with the time. What becomes of the run, and of whoever it was, is for
 * runs.c. docs/models/card-crashes.md in socpuppet has the whole of it.
 */

#include <stdbool.h>

#include <zephyr/kernel.h>
#include <zephyr/sys/util.h>
#include <zephyr/toolchain.h>

#include <socpuppet/drivers/tensor_engine.h>
#include <socpuppet/regs/accelerator_event.h>
#include <socpuppet/regs/tensor_engine.h>

#include "card.h"

/* How long an engine may show no sign of life, go on after it was told to
 * stop, or leave a question unanswered, before it is taken to have crashed. */
#define PATIENCE      k_ms_to_ticks_ceil64(100)
/* How soon its sign of life may come round to where it was. Two looks that far
 * apart cannot tell an engine that is alive from one that hangs. */
#define A_BEATS_ROUND k_ms_to_ticks_ceil64(200)
/* How often an engine is reset before it is given up. */
#define MOST_TRIES    3

/* Whether `fault` is one that an engine has a name for, but for the one that
 * says that it has crashed. */
static bool is_a_refusal(uint32_t fault)
{
	switch (fault) {
	case TENSOR_ENGINE_FAULT_STEP:
	case TENSOR_ENGINE_FAULT_OUTSIDE_WINDOW:
	case TENSOR_ENGINE_FAULT_NO_ROUTE:
	case TENSOR_ENGINE_FAULT_LINK_DOWN:
	case TENSOR_ENGINE_FAULT_ABORTED:
		return true;
	default:
		return false;
	}
}

/* How an engine has crashed, if that is plain from its `word` on a list of so
 * many `steps`. */
static uint32_t what_it_says_of_itself(const struct tensor_engine_word *word, uint32_t steps)
{
	switch (word->status) {
	case TENSOR_ENGINE_STATUS_BUSY:
	case TENSOR_ENGINE_STATUS_DONE:
		return ACCELERATOR_EVENT_ENGINE_CRASH_NONE;
	case TENSOR_ENGINE_STATUS_ERROR:
		break;
	default:
		/* None of them, or two at once. */
		return ACCELERATOR_EVENT_ENGINE_CRASH_NONSENSE;
	}
	if (word->failed_at >= steps) {
		return ACCELERATOR_EVENT_ENGINE_CRASH_NONSENSE;
	}
	if (word->fault == TENSOR_ENGINE_FAULT_TRAPPED) {
		return ACCELERATOR_EVENT_ENGINE_CRASH_TRAPPED;
	}
	return is_a_refusal(word->fault) ? ACCELERATOR_EVENT_ENGINE_CRASH_NONE
					 : ACCELERATOR_EVENT_ENGINE_CRASH_NONSENSE;
}

/*
 * How an engine has crashed that is on its list, and shows `progress`.
 *
 * One look is never enough. Whatever held the firmware up, an engine hangs only
 * if two looks that are PATIENCE apart find it where it was.
 */
static uint32_t what_its_silence_says(struct watch *watch, uint32_t progress)
{
	int64_t now = k_uptime_ticks();

	if (!watch->has_looked || progress != watch->progress ||
	    now - watch->last_look >= A_BEATS_ROUND) {
		watch->has_looked = true;
		watch->progress = progress;
		watch->since = now;
	}
	watch->last_look = now;
	if (now - watch->since >= PATIENCE) {
		return ACCELERATOR_EVENT_ENGINE_CRASH_HUNG;
	}
	if (watch->is_to_stop && now - watch->told_to_stop >= PATIENCE) {
		return ACCELERATOR_EVENT_ENGINE_CRASH_DEAF;
	}
	return ACCELERATOR_EVENT_ENGINE_CRASH_NONE;
}

void crashes_tell_to_stop(const struct device *engine, struct watch *watch)
{
	tensor_engine_abort(engine);
	watch->is_to_stop = true;
	watch->told_to_stop = k_uptime_ticks();
}

uint32_t crashes_look(const struct device *engine, struct watch *watch, uint32_t steps,
		      struct tensor_engine_word *word)
{
	tensor_engine_ask(engine, word);

	uint32_t reason = what_it_says_of_itself(word, steps);

	if (reason == ACCELERATOR_EVENT_ENGINE_CRASH_NONE &&
	    word->status == TENSOR_ENGINE_STATUS_BUSY) {
		reason = what_its_silence_says(watch, tensor_engine_progress(engine));
	}
	return reason;
}

/* The step that an engine with the registers of `crash` had got to. It is not
 * believed if the list has no such step. */
static uint32_t where_it_crashed(const struct crash *crash)
{
	uint32_t step = crash->registers[TENSOR_ENGINE_PROGRESS / sizeof(uint32_t)] &
			TENSOR_ENGINE_PROGRESS_STEP_MASK;

	if (crash->reason == ACCELERATOR_EVENT_ENGINE_CRASH_NONSENSE) {
		return ACCELERATOR_EVENT_WHERE_UNKNOWN;
	}
	if (crash->reason == ACCELERATOR_EVENT_ENGINE_CRASH_TRAPPED) {
		step = crash->registers[TENSOR_ENGINE_FAILED_AT / sizeof(uint32_t)];
	}
	return step < crash->steps ? step : ACCELERATOR_EVENT_WHERE_UNKNOWN;
}

void crashes_examine(const struct device *engine, struct crash *crash)
{
	crash->time = k_ticks_to_us_floor64(k_uptime_ticks());
	crash->registers_at = tensor_engine_read_registers(engine, crash->registers);
	crash->step = where_it_crashed(crash);
}

/* Resets `engine` once more, and asks it whether it is well. */
static void try_to_mend(const struct device *engine, struct mending *mending)
{
	tensor_engine_reset(engine);
	mending->tries++;
	mending->asked = k_uptime_ticks();
}

void crashes_start_mending(const struct device *engine, struct mending *mending)
{
	*mending = (struct mending){0};
	try_to_mend(engine, mending);
}

bool crashes_are_mending(const struct mending *mending)
{
	return mending->tries != 0;
}

bool crashes_mend(const struct device *engine, struct mending *mending)
{
	if (tensor_engine_is_well(engine)) {
		mending->tries = 0;
	} else if (k_uptime_ticks() - mending->asked < PATIENCE) {
		/* It may answer yet. */
	} else if (mending->tries < MOST_TRIES) {
		try_to_mend(engine, mending);
	} else {
		tensor_engine_hold_in_reset(engine);
		mending->tries = 0;
		return false;
	}
	return true;
}
