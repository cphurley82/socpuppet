/* One step: what is wrong with it, or else which operation it is. */
#include "step.h"

#include "memory.h"
#include "operations.h"
#include "socpuppet/regs/tensor_engine.h"

/* How many of `numbers` times `by` there are, or one more than fit. */
static uint64_t times(uint64_t numbers, uint32_t by)
{
	const uint64_t product = numbers * by;

	return product > LONGEST_NUMBERS ? LONGEST_NUMBERS + 1 : product;
}

uint64_t bytes_of(uint32_t a, uint32_t b)
{
	return bytes_of_3(a, b, 1);
}

uint64_t bytes_of_3(uint32_t a, uint32_t b, uint32_t c)
{
	return times(times(times(1, a), b), c) * sizeof(uint32_t);
}

static bool is_a_tensor(uint32_t address, uint32_t length)
{
	return address % sizeof(uint32_t) == 0 && length <= LONGEST &&
	       is_in_the_cards_memory(address, length);
}

/* Whether any of the step's tensors is said to be another card's. */
static bool is_for_another_card(const struct step *step)
{
	const uint32_t operands = (step->remote & TENSOR_DESCRIPTOR_REMOTE_OPERANDS_MASK) >>
				  TENSOR_DESCRIPTOR_REMOTE_OPERANDS_SHIFT;

	return (step->remote & TENSOR_DESCRIPTOR_REMOTE_RESULT) ||
	       (operands & ((1u << step->operands) - 1));
}

__attribute__((weak)) bool other_operation(const struct step *step)
{
	(void)step;
	return false;
}

static bool perform(const struct step *step)
{
	switch (step->operation) {
	case MATMUL:
		return matmul(step);
	case ADD:
		return add_matrices(step);
	case RELU:
		return relu(step);
	case COPY:
		return copy_tensor(step);
	case GATHER:
		return gather(step);
	case RMS_NORM:
		return rms_norm(step);
	case ATTENTION:
		return attention(step);
	case MULTIPLY:
		return multiply_numbers(step);
	case LINEAR:
		return linear(step);
	case BATCH_MATMUL:
		return batch_matmul(step);
	case UNARY:
		return unary(step);
	case MEAN:
		return mean(step);
	case SOFTMAX:
		return softmax(step);
	case REARRANGE:
		return rearrange(step);
	case CONCATENATE:
		return concatenate(step);
	case INTEGER:
		return integers(step);
	case SELECT:
		return select_numbers(step);
	case SCATTER:
		return scatter(step);
	case CACHED_ATTENTION:
		return cached_attention(step);
	default:
		return other_operation(step);
	}
}

uint32_t carry_out(const struct step *step)
{
	if (step->operands > MOST_OPERANDS) {
		return TENSOR_ENGINE_FAULT_STEP;
	}
	/* 🚧 There is no way to another card yet. */
	if (is_for_another_card(step)) {
		return TENSOR_ENGINE_FAULT_OUTSIDE_WINDOW;
	}
	for (uint32_t index = 0; index < step->operands; ++index) {
		if (!is_a_tensor(step->operand[index], step->operand_length[index])) {
			return TENSOR_ENGINE_FAULT_STEP;
		}
	}
	if (!is_a_tensor(step->result, step->result_length)) {
		return TENSOR_ENGINE_FAULT_STEP;
	}
	return perform(step) ? TENSOR_ENGINE_FAULT_NONE : TENSOR_ENGINE_FAULT_STEP;
}
