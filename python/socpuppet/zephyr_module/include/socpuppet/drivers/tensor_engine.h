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
 * Starts carrying out the `steps` descriptors at `list`, one after the
 * other. tensor_engine_finished() says when they have been.
 */
void tensor_engine_start(const struct device *dev, const void *list, uint32_t steps);

/*
 * Whether the list last started has been carried out: -EBUSY while it is
 * being, 0 once every step has been, or -EIO if a step could not be, and
 * then `failed_at` says which, counted from 0: the steps before it were.
 *
 * A step that waits for another card waits as long as that card takes, so
 * the caller asks until it is not busy, and stops the list with
 * tensor_engine_abort() if it has a reason to.
 */
int tensor_engine_finished(const struct device *dev, uint32_t *failed_at);

/*
 * Stops the list being carried out: a step that waits stops waiting, and
 * the list ends there, its fault TENSOR_ENGINE_FAULT_ABORTED. With no list
 * being carried out it does nothing.
 */
void tensor_engine_abort(const struct device *dev);

/*
 * Why the last step that could not be carried out could not: one of
 * TENSOR_ENGINE_FAULT_* in <socpuppet/regs/tensor_engine.h>, such as a
 * step for another card that the scale-up link refused. It is _NONE if the
 * last list was carried out whole.
 */
uint32_t tensor_engine_fault(const struct device *dev);

#endif /* SOCPUPPET_DRIVERS_TENSOR_ENGINE_H_ */
