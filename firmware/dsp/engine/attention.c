/* Softmax, and the attention that is made of it. */
#include <math.h>

#include "alive.h"
#include "operations.h"
#include "vectors.h"

/* rows, columns: each row made weights that add up to one. */
bool softmax(const struct step *step)
{
	const uint32_t rows = step->parameter[0];
	const uint32_t columns = step->parameter[1];

	if (step->operands != 1 || step->operand_length[0] != bytes_of(rows, columns) ||
	    step->result_length != step->operand_length[0]) {
		return false;
	}
	if (step->result_length == 0) {
		return true;
	}
	const float *x = operand(step, 0);
	float *out = result(step);

	for (uint32_t row = 0; row < rows; ++row) {
		float largest = x[0];

		for (uint32_t column = 1; column < columns; ++column) {
			still_at_number(column);
			largest = x[column] > largest ? x[column] : largest;
		}
		for (uint32_t column = 0; column < columns; ++column) {
			still_at_number(column);
			out[column] = expf(x[column] - largest);
		}
		const float sum = sum_of(out, columns);

		for (uint32_t column = 0; column < columns; ++column) {
			still_at_number(column);
			out[column] /= sum;
		}
		x += columns;
		out += columns;
	}
	return true;
}

/* What one head of one position looks at. */
struct seen {
	const float *keys;
	const float *values;
	/* How many positions it sees, and from one's numbers to the next's. */
	uint32_t positions;
	uint32_t stride;
	/* How many numbers a head has. */
	uint32_t size;
};

/* `query` times the key at position `at`. */
static float score(const float *query, const struct seen *seen, uint32_t at)
{
	return dot(query, seen->keys + at * seen->stride, seen->size);
}

/*
 * Adds the `count` values from position `first` on to `out`, each times its
 * weight.
 */
static void add_weighted(float *out, const struct seen *seen, uint32_t first, const float *weights,
			 uint32_t count)
{
	for (uint32_t number = 0; number < seen->size; number += LANES) {
		const uint32_t lanes = lanes_of(seen->size - number);
		const float *value = seen->values + first * seen->stride + number;
		HVX_Vector some = Q6_V_vzero();

		still_at_number(number);
		for (uint32_t at = 0; at < count; ++at) {
			some = add(some, multiply(every_lane(weights[at]), load(value, lanes)));
			value += seen->stride;
		}
		store(out + number, add(load(out + number, lanes), some), lanes);
	}
}

/*
 * One head's mix of the values it sees, each weighted by the softmax of
 * `query` times its key, over the square root of the head's size.
 *
 * 💡 Each score is worked out twice, first to find the largest: there may
 * be more of them than there is room for.
 */
static void attend(const float *query, const struct seen *seen, float *out)
{
	const float over = 1 / sqrtf(seen->size);
	float largest = -INFINITY;
	float sum = 0;

	for (uint32_t at = 0; at < seen->positions; ++at) {
		still_at_number(at);
		const float each = score(query, seen, at);

		largest = each > largest ? each : largest;
	}
	for (uint32_t number = 0; number < seen->size; ++number) {
		still_at_number(number);
		out[number] = 0;
	}
	for (uint32_t at = 0; at < seen->positions;) {
		const uint32_t some = in_a_row(seen->positions - at);
		float weights[ADDED_IN_A_ROW];

		still_at_it();
		for (uint32_t each = 0; each < some; ++each) {
			weights[each] = expf((score(query, seen, at + each) - largest) * over);
		}
		add_weighted(out, seen, at, weights, some);
		sum += sum_of(weights, some);
		at += some;
	}
	for (uint32_t number = 0; number < seen->size; ++number) {
		still_at_number(number);
		out[number] /= sum;
	}
}

/*
 * The contract's limit, for engines that keep a head's scores, each
 * position's for each, in one tensor: with more they would be longer than
 * the longest. CACHED_ATTENTION has one position's, and no limit.
 */
#define MOST_POSITIONS 8192

/* positions, heads, head size: queries, keys and values, a row each. */
bool attention(const struct step *step)
{
	const uint32_t positions = step->parameter[0];
	const uint32_t heads = step->parameter[1];
	const uint32_t size = step->parameter[2];
	const uint64_t whole = bytes_of_3(positions, heads, size);

	if (step->operands != 3 || positions > MOST_POSITIONS || step->result_length != whole) {
		return false;
	}
	for (int each = 0; each < 3; ++each) {
		if (step->operand_length[each] != whole) {
			return false;
		}
	}
	if (step->result_length == 0) {
		return true;
	}
	const uint32_t width = heads * size;

	for (uint32_t position = 0; position < positions; ++position) {
		for (uint32_t head = 0; head < heads; ++head) {
			const struct seen seen = {
				.keys = (const float *)operand(step, 1) + head * size,
				.values = (const float *)operand(step, 2) + head * size,
				.positions = position + 1,
				.stride = width,
				.size = size,
			};
			const uint32_t at = position * width + head * size;

			attend((const float *)operand(step, 0) + at, &seen,
			       (float *)result(step) + at);
		}
	}
	return true;
}

/*
 * positions, heads, head size: one position's attention, of its queries, a
 * cache with a row of keys and values for each position, and which it is.
 */
bool cached_attention(const struct step *step)
{
	const uint32_t positions = step->parameter[0];
	const uint32_t heads = step->parameter[1];
	const uint32_t size = step->parameter[2];

	if (step->operands != 3 || step->operand_length[0] != bytes_of(heads, size) ||
	    step->operand_length[1] != 2 * bytes_of_3(positions, heads, size) ||
	    step->operand_length[2] != sizeof(uint32_t) ||
	    step->result_length != step->operand_length[0]) {
		return false;
	}
	/* One below 0 is, without its sign, past the last. */
	const uint32_t position = *(const uint32_t *)operand(step, 2);

	if (position >= positions) {
		return false;
	}
	if (step->result_length == 0) {
		return true;
	}
	const uint32_t width = heads * size;

	for (uint32_t head = 0; head < heads; ++head) {
		const uint32_t at = head * size;
		const struct seen seen = {
			.keys = (const float *)operand(step, 1) + at,
			.values = (const float *)operand(step, 1) + width + at,
			.positions = position + 1,
			.stride = 2 * width,
			.size = size,
		};

		attend((const float *)operand(step, 0) + at, &seen, (float *)result(step) + at);
	}
	return true;
}
