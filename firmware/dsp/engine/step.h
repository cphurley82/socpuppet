/*
 * A step of the engine's list, what is checked of it whichever operation
 * it is, and how long the tensors of a shape are.
 */
#ifndef SOCPUPPET_FIRMWARE_DSP_ENGINE_STEP_H_
#define SOCPUPPET_FIRMWARE_DSP_ENGINE_STEP_H_

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "socpuppet/regs/tensor_descriptor.h"

#define MOST_OPERANDS   (TENSOR_DESCRIPTOR_OPERAND_ADDRESS_SIZE / 4u)
#define PARAMETERS      (TENSOR_DESCRIPTOR_PARAMETER_SIZE / 4u)
/*
 * The longest tensor there is, in bytes and in numbers of 4 bytes:
 * src/socpuppet/core/tensor_engine_logic.h's.
 */
#define LONGEST         (256u * 1024u * 1024u)
#define LONGEST_NUMBERS (LONGEST / 4u)

/* A descriptor, as the card's CPU left it in memory. */
struct step {
	uint32_t operation;
	uint32_t operands;
	uint32_t result;
	uint32_t result_length;
	uint32_t operand[MOST_OPERANDS];
	uint32_t operand_length[MOST_OPERANDS];
	uint32_t parameter[PARAMETERS];
	uint32_t remote;
	uint32_t reserved;
};
#define IS_WHERE_THE_REGISTER_MAP_SAYS(field, offset)                                              \
	_Static_assert(offsetof(struct step, field) == (offset), "see regs/tensor_descriptor.rdl")
IS_WHERE_THE_REGISTER_MAP_SAYS(operation, TENSOR_DESCRIPTOR_OPERATION);
IS_WHERE_THE_REGISTER_MAP_SAYS(operands, TENSOR_DESCRIPTOR_OPERANDS);
IS_WHERE_THE_REGISTER_MAP_SAYS(result, TENSOR_DESCRIPTOR_RESULT_ADDRESS);
IS_WHERE_THE_REGISTER_MAP_SAYS(result_length, TENSOR_DESCRIPTOR_RESULT_LENGTH);
IS_WHERE_THE_REGISTER_MAP_SAYS(operand, TENSOR_DESCRIPTOR_OPERAND_ADDRESS);
IS_WHERE_THE_REGISTER_MAP_SAYS(operand_length, TENSOR_DESCRIPTOR_OPERAND_LENGTH);
IS_WHERE_THE_REGISTER_MAP_SAYS(parameter, TENSOR_DESCRIPTOR_PARAMETER);
IS_WHERE_THE_REGISTER_MAP_SAYS(remote, TENSOR_DESCRIPTOR_REMOTE);
_Static_assert(sizeof(struct step) == TENSOR_DESCRIPTOR_SIZE, "see regs/tensor_descriptor.rdl");

/*
 * Carries `step` out. Returns what the card's CPU is to read in FAULT:
 * TENSOR_ENGINE_FAULT_NONE, or why it was refused, and then nothing of its
 * result is written.
 */
uint32_t carry_out(const struct step *step);

/*
 * An operation this firmware does not have. Returns false, to refuse it,
 * unless the program is linked with one that does more: a place for an
 * operation of your own. The step's tensors are in memory and no longer
 * than they may be, and nothing else of it has been looked at.
 */
bool other_operation(const struct step *step);

/*
 * How many bytes `a` by `b` numbers are. The shapes in a step are any 32
 * bits, so their product may be more than 64 bits hold: a tensor longer
 * than the longest comes out as a length that none has.
 */
uint64_t bytes_of(uint32_t a, uint32_t b);
uint64_t bytes_of_3(uint32_t a, uint32_t b, uint32_t c);

static inline const void *operand(const struct step *step, int index)
{
	return (const void *)step->operand[index];
}

static inline void *result(const struct step *step)
{
	return (void *)step->result;
}

#endif /* SOCPUPPET_FIRMWARE_DSP_ENGINE_STEP_H_ */
