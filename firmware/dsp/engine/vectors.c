#include "vectors.h"

#include "alive.h"

/*
 * Where to stop adding in a row, of `count` numbers of which `at` are done:
 * after so many vectors, the last of which may be past the last number.
 */
static uint32_t end_of_the_row(uint32_t at, uint32_t count)
{
	return at + in_a_row((count - at + LANES - 1) / LANES) * LANES;
}

float sum_of(const float *x, uint32_t count)
{
	HVX_Vector sums = Q6_V_vzero();

	for (uint32_t at = 0; at < count;) {
		const uint32_t end = end_of_the_row(at, count);
		HVX_Vector some = Q6_V_vzero();

		for (; at < end; at += LANES) {
			some = add(some, load(x + at, lanes_of(count - at)));
		}
		sums = add(sums, some);
		if (at < count) {
			still_at_it();
		}
	}
	return total(sums);
}

float dot(const float *a, const float *b, uint32_t count)
{
	HVX_Vector sums = Q6_V_vzero();

	for (uint32_t at = 0; at < count;) {
		const uint32_t end = end_of_the_row(at, count);
		HVX_Vector some = Q6_V_vzero();

		for (; at < end; at += LANES) {
			const uint32_t lanes = lanes_of(count - at);

			some = add(some, multiply(load(a + at, lanes), load(b + at, lanes)));
		}
		sums = add(sums, some);
		if (at < count) {
			still_at_it();
		}
	}
	return total(sums);
}
