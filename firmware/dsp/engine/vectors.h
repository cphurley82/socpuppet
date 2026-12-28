/*
 * Rows of floats, 32 at a time: what the engine's arithmetic is made of.
 *
 * 🎓 HVX is the core's vector unit. One of its instructions works on a
 * vector of 128 bytes, which is 32 floats, as an ordinary one does on a
 * number. The names that start with Q6_ are the compiler's: each is one
 * instruction. `Vsf` in one says that the vectors hold ordinary (IEEE)
 * floats.
 */
#ifndef SOCPUPPET_FIRMWARE_DSP_ENGINE_VECTORS_H_
#define SOCPUPPET_FIRMWARE_DSP_ENGINE_VECTORS_H_

#include <stdint.h>

#include <hexagon_types.h>
#include <hvx_hexagon_protos.h>

/* How many floats a vector holds. */
#define LANES (sizeof(HVX_Vector) / sizeof(float))

/*
 * How many numbers, or vectors of them, are added up one after the other.
 * Their sum is then added to the sum of the others like it.
 *
 * 🎓 A sum of floats is rounded at each number that is added, and the
 * larger it has grown the more is lost. In two levels no number goes
 * through more than a few hundred roundings, however many there are.
 */
#define ADDED_IN_A_ROW 128u

/* How many of `left` numbers are the next to be added in a row. */
static inline uint32_t in_a_row(uint32_t left)
{
	return left < ADDED_IN_A_ROW ? left : ADDED_IN_A_ROW;
}

/* How many of `left` numbers the next vector has. */
static inline uint32_t lanes_of(uint32_t left)
{
	return left < LANES ? left : LANES;
}

/*
 * The `count` floats at `from`, any multiple of 4, and zeros after them.
 * Nothing past them is read: it may be past the end of the memory.
 */
static inline HVX_Vector load(const float *from, uint32_t count)
{
	if (count == LANES) {
		return *(const HVX_UVector *)from;
	}
	HVX_Vector vector = Q6_V_vzero();

	for (uint32_t lane = 0; lane < count; ++lane) {
		((float *)&vector)[lane] = from[lane];
	}
	return vector;
}

/* Writes the first `count` floats of `vector`, and nothing past them. */
static inline void store(float *to, HVX_Vector vector, uint32_t count)
{
	if (count == LANES) {
		*(HVX_UVector *)to = vector;
		return;
	}
	for (uint32_t lane = 0; lane < count; ++lane) {
		to[lane] = ((const float *)&vector)[lane];
	}
}

/* A vector with `value` in every lane. */
static inline HVX_Vector every_lane(float value)
{
	const union {
		float value;
		int32_t bits;
	} both = {.value = value};

	return Q6_V_vsplat_R(both.bits);
}

static inline HVX_Vector add(HVX_Vector a, HVX_Vector b)
{
	return Q6_Vsf_vadd_VsfVsf(a, b);
}

static inline HVX_Vector multiply(HVX_Vector a, HVX_Vector b)
{
	return Q6_Vsf_vmpy_VsfVsf(a, b);
}

/* The sum of a vector's floats: one half onto the other, five times. */
static inline float total(HVX_Vector sums)
{
	for (uint32_t bytes = sizeof(HVX_Vector) / 2; bytes >= sizeof(float); bytes /= 2) {
		sums = add(sums, Q6_V_vror_VR(sums, bytes));
	}
	return *(const float *)&sums;
}

/* The sum of `count` floats. */
float sum_of(const float *x, uint32_t count);

/* The sum of the products of `count` pairs of floats. */
float dot(const float *a, const float *b, uint32_t count);

#endif /* SOCPUPPET_FIRMWARE_DSP_ENGINE_VECTORS_H_ */
