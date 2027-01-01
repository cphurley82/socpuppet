/*
 * The tensor engine of socpuppet's accelerator card, as the card's
 * firmware uses it: a stand-in for an NPU. It carries out a list of steps,
 * each a descriptor (<socpuppet/regs/tensor_descriptor.h>) that names an
 * operation, its operands and where its result goes, all in the card's
 * memory. What each operation does is not the engine's to say: the
 * simulation is given a table of them.
 */

#ifndef SOCPUPPET_DRIVERS_TENSOR_ENGINE_H_
#define SOCPUPPET_DRIVERS_TENSOR_ENGINE_H_

#include <stdbool.h>
#include <stdint.h>

#include <zephyr/device.h>

#include <socpuppet/regs/tensor_engine.h>

/*
 * Starts carrying out the `steps` descriptors at `list`, one after the
 * other. tensor_engine_ask() says when they have been.
 */
void tensor_engine_start(const struct device *dev, const void *list, uint32_t steps);

/*
 * What an engine says of the list last started, as its registers have it.
 *
 * `status` is TENSOR_ENGINE_STATUS_BUSY while the list is being carried out,
 * _DONE once every step has been, or _ERROR if a step could not be. Then
 * `failed_at` is which, counted from 0, the steps before it were, and `fault` is
 * why: TENSOR_ENGINE_FAULT_*, such as a step for another card that the scale-up
 * link refused.
 *
 * An engine may crash, and then nothing of this need make sense.
 */
struct tensor_engine_word {
	uint32_t status;
	uint32_t failed_at;
	uint32_t fault;
};

/*
 * Asks the engine for its word.
 *
 * A step that waits for another card waits as long as that card takes, so
 * the caller asks until it is not busy, and stops the list with
 * tensor_engine_abort() if it has a reason to.
 */
void tensor_engine_ask(const struct device *dev, struct tensor_engine_word *word);

/*
 * Stops the list being carried out: a step that waits stops waiting, and
 * the list ends there, its fault TENSOR_ENGINE_FAULT_ABORTED. With no list
 * being carried out it does nothing.
 */
void tensor_engine_abort(const struct device *dev);

/*
 * The engine's sign of life, while it is on a list: a number that changes at
 * least every 10 ms, and takes at least 200 ms to come round to where it was.
 * TENSOR_ENGINE_PROGRESS_STEP_MASK has the step it is at.
 */
uint32_t tensor_engine_progress(const struct device *dev);

/* How many registers an engine has, each of 32 bits. */
#define TENSOR_ENGINE_REGISTERS (TENSOR_ENGINE_RESET / sizeof(uint32_t) + 1)

/* Copies them all to `registers`, the first first, and returns where the first
 * is in the address map. */
uint32_t tensor_engine_read_registers(const struct device *dev,
				      uint32_t registers[TENSOR_ENGINE_REGISTERS]);

/*
 * Resets the engine, and no other part of the card, and asks it whether it is
 * well: gives it a list with no steps, which an engine that is well refuses
 * soon. tensor_engine_is_well() says whether it has.
 */
void tensor_engine_reset(const struct device *dev);
bool tensor_engine_is_well(const struct device *dev);

/* Resets the engine and does not let go: it does nothing more. */
void tensor_engine_hold_in_reset(const struct device *dev);

#endif /* SOCPUPPET_DRIVERS_TENSOR_ENGINE_H_ */
