/* The matrix multiplies, which are nearly all of a model's work. */
#include "alive.h"
#include "operations.h"
#include "vectors.h"

/*
 * c = a times b, a being m by k and b k by n. Of each row of c, 32 columns
 * at a time: each of the row's k numbers in a, times its row of b.
 */
static void multiply_matrices(const float *a, const float *b, float *c, uint32_t m, uint32_t k,
			      uint32_t n)
{
	for (uint32_t row = 0; row < m; ++row) {
		for (uint32_t column = 0; column < n; column += LANES) {
			const uint32_t lanes = lanes_of(n - column);
			HVX_Vector sums = Q6_V_vzero();

			for (uint32_t inner = 0; inner < k;) {
				const uint32_t end = inner + in_a_row(k - inner);
				HVX_Vector some = Q6_V_vzero();

				still_at_it();
				for (; inner < end; ++inner) {
					some = add(some,
						   multiply(every_lane(a[inner]),
							    load(b + inner * n + column, lanes)));
				}
				sums = add(sums, some);
			}
			store(c + column, sums, lanes);
		}
		a += k;
		c += n;
	}
}

/* batch, m, k, n: each m by k matrix times the k by n one at its place. */
static bool matmul_each(const struct step *step, uint32_t batch, const uint32_t *shape)
{
	const uint32_t m = shape[0];
	const uint32_t k = shape[1];
	const uint32_t n = shape[2];

	if (step->operands != 2 || step->operand_length[0] != bytes_of_3(batch, m, k) ||
	    step->operand_length[1] != bytes_of_3(batch, k, n) ||
	    step->result_length != bytes_of_3(batch, m, n)) {
		return false;
	}
	if (step->result_length == 0) {
		return true;
	}
	const float *a = operand(step, 0);
	const float *b = operand(step, 1);
	float *c = result(step);

	for (uint32_t each = 0; each < batch; ++each) {
		multiply_matrices(a, b, c, m, k, n);
		a += m * k;
		b += k * n;
		c += m * n;
	}
	return true;
}

/* m, k, n */
bool matmul(const struct step *step)
{
	return matmul_each(step, 1, &step->parameter[0]);
}

/* batch, m, k, n */
bool batch_matmul(const struct step *step)
{
	return matmul_each(step, step->parameter[0], &step->parameter[1]);
}

/* m, k, n: the m by k matrix times the transpose of the n by k one. */
bool linear(const struct step *step)
{
	const uint32_t m = step->parameter[0];
	const uint32_t k = step->parameter[1];
	const uint32_t n = step->parameter[2];

	if (step->operands != 2 || step->operand_length[0] != bytes_of(m, k) ||
	    step->operand_length[1] != bytes_of(n, k) || step->result_length != bytes_of(m, n)) {
		return false;
	}
	if (step->result_length == 0) {
		return true;
	}
	const float *a = operand(step, 0);
	const float *weights = operand(step, 1);
	float *c = result(step);

	for (uint32_t row = 0; row < m; ++row) {
		for (uint32_t output = 0; output < n; ++output) {
			still_at_number(output);
			*c++ = dot(a + row * k, weights + output * k, k);
		}
	}
	return true;
}
