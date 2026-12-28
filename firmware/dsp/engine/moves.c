/* The operations that move numbers and never look at what they are. */
#include <hexagon_types.h>

#include "operations.h"

/* Copies `bytes`, 128 at a time while there are as many. */
static void copy(void *to, const void *from, uint32_t bytes)
{
	HVX_UVector *vectors = to;
	const HVX_UVector *of = from;

	for (; bytes >= sizeof(HVX_Vector); bytes -= sizeof(HVX_Vector)) {
		*vectors++ = *of++;
	}
	uint8_t *rest = (uint8_t *)vectors;
	const uint8_t *of_rest = (const uint8_t *)of;

	while (bytes--) {
		*rest++ = *of_rest++;
	}
}

bool copy_tensor(const struct step *step)
{
	if (step->operands != 1 || step->operand_length[0] != step->result_length) {
		return false;
	}
	copy(result(step), operand(step, 0), step->result_length);
	return true;
}
