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

#include <stdint.h>

#include <zephyr/device.h>

/*
 * Carries out the `steps` descriptors at `list`, one after the other, and
 * waits for them.
 *
 * Returns 0, or -EIO if a step could not be carried out, and then
 * `failed_at` says which, counted from 0: the steps before it were.
 * Returns -ETIMEDOUT if the engine never finished, and then `failed_at`
 * says what the engine says, which may be nothing to go by.
 */
int tensor_engine_run(const struct device *dev, const void *list, uint32_t steps,
		      uint32_t *failed_at);

#endif /* SOCPUPPET_DRIVERS_TENSOR_ENGINE_H_ */
