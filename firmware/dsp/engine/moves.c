/* The operations that move numbers and never look at what they are. */
#include <hexagon_types.h>

#include "alive.h"
#include "operations.h"

/* Copies `bytes`, 128 at a time while there are as many. */
static void copy(void *to, const void *from, uint32_t bytes)
{
	HVX_UVector *vectors = to;
	const HVX_UVector *of = from;

	still_at_it();
	for (; bytes >= sizeof(HVX_Vector); bytes -= sizeof(HVX_Vector)) {
		still_at_number(bytes / sizeof(HVX_Vector));
		*vectors++ = *of++;
	}
	uint8_t *rest = (uint8_t *)vectors;
	const uint8_t *of_rest = (const uint8_t *)of;

	while (bytes--) {
		*rest++ = *of_rest++;
	}
}

/* As many of an operand of 32-bit numbers as it holds. */
static uint32_t numbers_in(const struct step *step, int index)
{
	return step->operand_length[index] / sizeof(uint32_t);
}

/*
 * Whether each number of the operand is an index of one of `rows` rows. A
 * number below 0 is, without its sign, past the last of any table there is.
 */
static bool are_indices(const struct step *step, int index, uint32_t rows)
{
	const uint32_t *indices = operand(step, index);

	for (uint32_t at = 0; at < numbers_in(step, index); ++at) {
		still_at_number(at);
		if (indices[at] >= rows) {
			return false;
		}
	}
	return true;
}

bool copy_tensor(const struct step *step)
{
	if (step->operands != 1 || step->operand_length[0] != step->result_length) {
		return false;
	}
	copy(result(step), operand(step, 0), step->result_length);
	return true;
}

/* rows, columns: a row of the table for each index, in their order. */
bool gather(const struct step *step)
{
	const uint32_t rows = step->parameter[0];
	const uint32_t columns = step->parameter[1];

	if (step->operands != 2 || step->operand_length[0] != bytes_of(rows, columns) ||
	    step->operand_length[1] % sizeof(uint32_t) != 0 ||
	    step->result_length != bytes_of(numbers_in(step, 1), columns)) {
		return false;
	}
	if (!are_indices(step, 1, rows)) {
		return false;
	}
	const uint32_t *table = operand(step, 0);
	const uint32_t *picked = operand(step, 1);
	uint32_t *out = result(step);

	for (uint32_t at = 0; at < numbers_in(step, 1); ++at) {
		copy(out, table + picked[at] * columns, columns * sizeof(uint32_t));
		out += columns;
	}
	return true;
}

/* rows, columns: the matrix, with a row put at each index. */
bool scatter(const struct step *step)
{
	const uint32_t rows = step->parameter[0];
	const uint32_t columns = step->parameter[1];

	if (step->operands != 3 || step->operand_length[0] != bytes_of(rows, columns) ||
	    step->operand_length[2] % sizeof(uint32_t) != 0 ||
	    step->operand_length[1] != bytes_of(numbers_in(step, 2), columns) ||
	    step->result_length != step->operand_length[0]) {
		return false;
	}
	if (!are_indices(step, 2, rows)) {
		return false;
	}
	const uint32_t *put = operand(step, 1);
	const uint32_t *at = operand(step, 2);
	uint32_t *out = result(step);

	/* A cache is kept in place, and then its other rows are there. */
	if (step->result != step->operand[0]) {
		copy(out, operand(step, 0), step->result_length);
	}
	for (uint32_t row = 0; row < numbers_in(step, 2); ++row) {
		copy(out + at[row] * columns, put + row * columns, columns * sizeof(uint32_t));
	}
	return true;
}

/* rows, first, second: each row of the one, and then of the other. */
bool concatenate(const struct step *step)
{
	const uint32_t rows = step->parameter[0];
	const uint32_t first = step->parameter[1];
	const uint32_t second = step->parameter[2];

	if (step->operands != 2 || step->operand_length[0] != bytes_of(rows, first) ||
	    step->operand_length[1] != bytes_of(rows, second) ||
	    step->result_length != (uint64_t)step->operand_length[0] + step->operand_length[1]) {
		return false;
	}
	/* Any number of rows of nothing, which there is no need to count. */
	if (step->result_length == 0) {
		return true;
	}
	const uint32_t *a = operand(step, 0);
	const uint32_t *b = operand(step, 1);
	uint32_t *out = result(step);

	for (uint32_t row = 0; row < rows; ++row) {
		copy(out, a + row * first, first * sizeof(uint32_t));
		copy(out + first, b + row * second, second * sizeof(uint32_t));
		out += first + second;
	}
	return true;
}

#define MOST_DIMENSIONS 8

/* What a REARRANGE's second operand says of one dimension. */
struct dimension {
	int32_t size;
	int32_t stride;
};

/*
 * dimensions: the numbers that a layout picks out of the operand. The
 * layout is where to start, and then each dimension's size and stride.
 */
bool rearrange(const struct step *step)
{
	const uint32_t dimensions = step->parameter[0];

	if (step->operands != 2 || dimensions > MOST_DIMENSIONS ||
	    step->operand_length[0] % sizeof(uint32_t) != 0 ||
	    step->operand_length[1] != sizeof(uint32_t) * (1 + 2 * dimensions)) {
		return false;
	}
	const int32_t *layout = operand(step, 1);
	const struct dimension *of = (const struct dimension *)(layout + 1);
	const int32_t start = layout[0];

	if (start < 0) {
		return false;
	}
	uint64_t last = start;
	uint64_t length = sizeof(uint32_t);

	for (uint32_t each = 0; each < dimensions; ++each) {
		if (of[each].size < 1 || of[each].stride < 0) {
			return false;
		}
		/* No more than 62 bits, onto 28 at most. */
		last += (uint64_t)(of[each].size - 1) * (uint32_t)of[each].stride;
		length *= (uint32_t)of[each].size;
		if (last >= numbers_in(step, 0) || length > LONGEST) {
			return false;
		}
	}
	if (last >= numbers_in(step, 0) || length != step->result_length) {
		return false;
	}

	/* 🎓 As the wheels of an odometer turn: the last dimension's fastest. */
	const uint32_t *from = (const uint32_t *)operand(step, 0) + start;
	uint32_t *out = result(step);
	int32_t at[MOST_DIMENSIONS] = {0};

	for (uint32_t left = step->result_length / sizeof(uint32_t); left > 0; --left) {
		still_at_number(left);
		*out++ = *from;
		for (uint32_t wheel = dimensions; wheel-- > 0;) {
			from += of[wheel].stride;
			if (++at[wheel] < of[wheel].size) {
				break;
			}
			from -= (uint32_t)of[wheel].size * (uint32_t)of[wheel].stride;
			at[wheel] = 0;
		}
	}
	return true;
}

/* rows, columns: from the one where a truth is not 0, else the other. */
bool select_numbers(const struct step *step)
{
	const uint32_t rows = step->parameter[0];
	const uint32_t columns = step->parameter[1];
	const uint64_t whole = bytes_of(rows, columns);

	if (step->operands != 3 || step->result_length != whole ||
	    (step->operand_length[0] != whole && step->operand_length[0] != bytes_of(rows, 1))) {
		return false;
	}
	for (int each = 1; each < 3; ++each) {
		if (step->operand_length[each] != whole &&
		    step->operand_length[each] != sizeof(uint32_t)) {
			return false;
		}
	}
	if (step->result_length == 0) {
		return true;
	}
	const bool a_truth_for_each = step->operand_length[0] == whole;
	/* How far on the next number is: nowhere, where one is for all. */
	const uint32_t next_yes = step->operand_length[1] == whole;
	const uint32_t next_no = step->operand_length[2] == whole;
	const uint32_t *truths = operand(step, 0);
	const uint32_t *yes = operand(step, 1);
	const uint32_t *no = operand(step, 2);
	uint32_t *out = result(step);

	for (uint32_t row = 0; row < rows; ++row) {
		for (uint32_t column = 0; column < columns; ++column) {
			still_at_number(column);
			*out++ = truths[a_truth_for_each ? column : 0] ? *yes : *no;
			yes += next_yes;
			no += next_no;
		}
		truths += a_truth_for_each ? columns : 1;
	}
	return true;
}
