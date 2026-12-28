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
#define MATMUL           1
#define ADD              2
#define RELU             3
#define COPY             4
#define GATHER           5
#define RMS_NORM         6
#define ATTENTION        7
#define MULTIPLY         8
#define LINEAR           9
#define BATCH_MATMUL     10
#define UNARY            11
#define MEAN             12
#define SOFTMAX          13
#define REARRANGE        14
#define CONCATENATE      15
#define INTEGER          16
#define SELECT           17
#define SCATTER          18
#define CACHED_ATTENTION 19

/* What only moves numbers: moves.c. */
bool copy_tensor(const struct step *step);
bool gather(const struct step *step);
bool scatter(const struct step *step);
bool concatenate(const struct step *step);
bool rearrange(const struct step *step);
bool select_numbers(const struct step *step);

/* Whole numbers: integers.c. */
bool integers(const struct step *step);

/* Matrices of floats, multiplied: matrices.c. */
bool matmul(const struct step *step);
bool linear(const struct step *step);
bool batch_matmul(const struct step *step);

/* Each number of a matrix of floats, or each row: elementwise.c. */
bool add_matrices(const struct step *step);
bool multiply_numbers(const struct step *step);
bool relu(const struct step *step);
bool unary(const struct step *step);
bool mean(const struct step *step);
bool rms_norm(const struct step *step);

/* Each row made weights, and what is weighted by them: attention.c. */
bool softmax(const struct step *step);
bool attention(const struct step *step);
bool cached_attention(const struct step *step);

#endif /* SOCPUPPET_FIRMWARE_DSP_ENGINE_OPERATIONS_H_ */
