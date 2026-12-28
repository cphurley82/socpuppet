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
#define COPY        4
#define GATHER      5
#define REARRANGE   14
#define CONCATENATE 15
#define INTEGER     16
#define SELECT      17
#define SCATTER     18

/* What only moves numbers: moves.c. */
bool copy_tensor(const struct step *step);
bool gather(const struct step *step);
bool scatter(const struct step *step);
bool concatenate(const struct step *step);
bool rearrange(const struct step *step);
bool select_numbers(const struct step *step);

/* Whole numbers: integers.c. */
bool integers(const struct step *step);

#endif /* SOCPUPPET_FIRMWARE_DSP_ENGINE_OPERATIONS_H_ */
