/* The operations on each number, or on each row, of a matrix of floats. */
#include <math.h>

#include "alive.h"
#include "operations.h"
#include "vectors.h"

typedef HVX_Vector of_two_vectors(HVX_Vector a, HVX_Vector b);

/* rows, columns: a matrix with one of its shape, or with one row of it. */
static bool each_with(const struct step *step, of_two_vectors *of_two)
{
	const uint32_t rows = step->parameter[0];
	const uint32_t columns = step->parameter[1];
	const uint64_t whole = bytes_of(rows, columns);

	if (step->operands != 2 || step->operand_length[0] != whole ||
	    (step->operand_length[1] != whole && step->operand_length[1] != bytes_of(columns, 1)) ||
	    step->result_length != whole) {
		return false;
	}
	if (step->result_length == 0) {
		return true;
	}
	const uint32_t next_row = step->operand_length[1] == whole ? columns : 0;
	const float *a = operand(step, 0);
	const float *b = operand(step, 1);
	float *out = result(step);

	for (uint32_t row = 0; row < rows; ++row) {
		for (uint32_t at = 0; at < columns; at += LANES) {
			const uint32_t lanes = lanes_of(columns - at);

			still_at_number(at);
			store(out + at, of_two(load(a + at, lanes), load(b + at, lanes)), lanes);
		}
		a += columns;
		b += next_row;
		out += columns;
	}
	return true;
}

bool add_matrices(const struct step *step)
{
	return each_with(step, add);
}

bool multiply_numbers(const struct step *step)
{
	return each_with(step, multiply);
}

/* Whether the step has one operand of floats, and a result as long. */
static bool is_of_each_float(const struct step *step)
{
	return step->operands == 1 && step->operand_length[0] % sizeof(float) == 0 &&
	       step->result_length == step->operand_length[0];
}

bool relu(const struct step *step)
{
	if (!is_of_each_float(step)) {
		return false;
	}
	const uint32_t count = step->result_length / sizeof(float);
	const HVX_Vector zeros = Q6_V_vzero();
	const HVX_Vector minus_infinity = every_lane(-INFINITY);
	const float *x = operand(step, 0);
	float *out = result(step);

	for (uint32_t at = 0; at < count; at += LANES) {
		still_at_number(at);
		const uint32_t lanes = lanes_of(count - at);
		const HVX_Vector vector = load(x + at, lanes);
		HVX_VectorPred below_0 = Q6_Q_vcmp_gt_VsfVsf(zeros, vector);

		/*
		 * ⚠️ The comparison takes a NaN with a minus sign for a number
		 * below all others. It is to stay a NaN.
		 */
		below_0 = Q6_Q_and_QQn(below_0, Q6_Q_vcmp_gt_VsfVsf(minus_infinity, vector));
		store(out + at, Q6_V_vmux_QVV(below_0, zeros, vector), lanes);
	}
	return true;
}

/* UNARY's functions, as socpuppet.tensor_operations numbers them. */
enum function {
	UNARY_NEGATE = 1,
	UNARY_RSQRT,
	UNARY_SIGMOID,
};

static float sigmoid(float x)
{
	/* e to a number below 0 is never too big for a float. */
	const float small = expf(-fabsf(x));

	return x < 0 ? small / (1 + small) : 1 / (1 + small);
}

static float of_one(uint32_t function, float x)
{
	switch (function) {
	case UNARY_NEGATE:
		return -x;
	case UNARY_RSQRT:
		return 1 / sqrtf(x);
	default:
		return sigmoid(x);
	}
}

/* function */
bool unary(const struct step *step)
{
	const uint32_t function = step->parameter[0];

	if (!is_of_each_float(step) || function < UNARY_NEGATE || function > UNARY_SIGMOID) {
		return false;
	}
	const uint32_t count = step->result_length / sizeof(float);
	const float *x = operand(step, 0);
	float *out = result(step);

	for (uint32_t at = 0; at < count; ++at) {
		still_at_number(at);
		out[at] = of_one(function, x[at]);
	}
	return true;
}

/* rows, columns */
bool mean(const struct step *step)
{
	const uint32_t rows = step->parameter[0];
	const uint32_t columns = step->parameter[1];

	/* There is no mean of no numbers. */
	if (step->operands != 1 || columns == 0 ||
	    step->operand_length[0] != bytes_of(rows, columns) ||
	    step->result_length != bytes_of(rows, 1)) {
		return false;
	}
	const float *x = operand(step, 0);
	float *out = result(step);

	for (uint32_t row = 0; row < rows; ++row) {
		still_at_number(row);
		out[row] = sum_of(x + row * columns, columns) / columns;
	}
	return true;
}

/* socpuppet.tensor_operations.RMS_NORM_EPSILON */
#define RMS_NORM_EPSILON 1e-5f

/* Writes each of `count` floats, times its scale and times `by`. */
static void scale(float *out, const float *x, const float *scales, float by, uint32_t count)
{
	for (uint32_t at = 0; at < count; at += LANES) {
		still_at_number(at);
		const uint32_t lanes = lanes_of(count - at);
		const HVX_Vector scaled = multiply(load(x + at, lanes), every_lane(by));

		store(out + at, multiply(scaled, load(scales + at, lanes)), lanes);
	}
}

/* rows, columns: each row over its root mean square, times a row. */
bool rms_norm(const struct step *step)
{
	const uint32_t rows = step->parameter[0];
	const uint32_t columns = step->parameter[1];

	if (step->operands != 2 || step->operand_length[0] != bytes_of(rows, columns) ||
	    step->operand_length[1] != bytes_of(columns, 1) ||
	    step->result_length != step->operand_length[0]) {
		return false;
	}
	if (step->result_length == 0) {
		return true;
	}
	for (uint32_t row = 0; row < rows; ++row) {
		const float *x = (const float *)operand(step, 0) + row * columns;
		const float mean_square = dot(x, x, columns) / columns;

		scale((float *)result(step) + row * columns, x, operand(step, 1),
		      1 / sqrtf(mean_square + RMS_NORM_EPSILON), columns);
	}
	return true;
}
