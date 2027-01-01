/* INTEGER: 32-bit whole numbers, and truths, which are 1 and 0. */
#include "alive.h"
#include "operations.h"

/* Its kinds, as socpuppet.tensor_operations numbers them. */
enum kind {
	INTEGER_ADD = 1,
	INTEGER_SUBTRACT,
	INTEGER_MULTIPLY,
	INTEGER_AND,
	INTEGER_OR,
	INTEGER_AT_LEAST,
	INTEGER_BELOW,
};

/* Sums and products are of numbers with no sign: those wrap, by C's rules. */
static uint32_t of_two(uint32_t kind, uint32_t a, uint32_t b)
{
	switch (kind) {
	case INTEGER_ADD:
		return a + b;
	case INTEGER_SUBTRACT:
		return a - b;
	case INTEGER_MULTIPLY:
		return a * b;
	case INTEGER_AND:
		return a && b;
	case INTEGER_OR:
		return a || b;
	case INTEGER_AT_LEAST:
		return (int32_t)a >= (int32_t)b;
	default:
		return (int32_t)a < (int32_t)b;
	}
}

/* count, kind: each number of the one, with the other's or its only one. */
bool integers(const struct step *step)
{
	const uint32_t count = step->parameter[0];
	const uint32_t kind = step->parameter[1];
	const uint64_t whole = bytes_of(count, 1);

	if (step->operands != 2 || kind < INTEGER_ADD || kind > INTEGER_BELOW ||
	    step->operand_length[0] != whole || step->result_length != whole ||
	    (step->operand_length[1] != whole && step->operand_length[1] != sizeof(uint32_t))) {
		return false;
	}
	const uint32_t next = step->operand_length[1] == whole;
	const uint32_t *a = operand(step, 0);
	const uint32_t *b = operand(step, 1);
	uint32_t *out = result(step);

	for (uint32_t at = 0; at < count; ++at) {
		still_at_number(at);
		out[at] = of_two(kind, a[at], b[at * next]);
	}
	return true;
}
