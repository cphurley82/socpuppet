/*
 * The engine's operations. Each checks the shapes of its step, as the
 * table in docs/models/tensor-engine.md has them, and only then writes:
 * it returns false, having written nothing, for a step it refuses. That
 * its tensors are in the card's memory was seen to before (step.c).
 */
#ifndef SOCPUPPET_FIRMWARE_DSP_ENGINE_OPERATIONS_H_
#define SOCPUPPET_FIRMWARE_DSP_ENGINE_OPERATIONS_H_

#include <stdbool.h>

#include "step.h"

/* Their numbers, which are socpuppet.tensor_operations'. */
#define COPY 4

/* What only moves numbers: moves.c. */
bool copy_tensor(const struct step *step);

#endif /* SOCPUPPET_FIRMWARE_DSP_ENGINE_OPERATIONS_H_ */
