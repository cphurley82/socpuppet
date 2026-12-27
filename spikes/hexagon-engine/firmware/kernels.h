/*
 * The matrix multiplies the spike times, each on the core's scalar unit and
 * on HVX, its vector unit (32 floats, or 128 bytes, at once).
 */
#ifndef SPIKES_HEXAGON_ENGINE_FIRMWARE_KERNELS_H_
#define SPIKES_HEXAGON_ENGINE_FIRMWARE_KERNELS_H_

#include <stdint.h>

/* The rows of the result a kernel works out: from `first` up to `last`. */
struct rows {
  uint32_t first;
  uint32_t last;
};

/* c = a x b: a is m by k and b k by n, 8-bit integers; c is m by n, 32-bit. */
void int8_matmul_scalar(const int8_t* a, const int8_t* b, int32_t* c,
                        uint32_t k, uint32_t n, struct rows rows);
/* The same. `packed` is b as pack_int8() laid it out; n is a multiple of 32. */
void int8_matmul_hvx(const int8_t* a, const int8_t* packed, int32_t* c,
                     uint32_t k, uint32_t n, struct rows rows);
/* b four rows at a time, so that each 32-bit lane has the four numbers of a
 * column that one HVX instruction multiplies and adds up. */
void pack_int8(const int8_t* b, int8_t* packed, uint32_t k, uint32_t n);

/* c = a x b, 32-bit floats. */
void float_matmul_scalar(const float* a, const float* b, float* c, uint32_t k,
                         uint32_t n, struct rows rows);
/* In IEEE 754 single precision: every product and every sum rounded. */
void float_matmul_hvx_ieee(const float* a, const float* b, float* c, uint32_t k,
                           uint32_t n, struct rows rows);
/* In qf32, Qualcomm's own format, rounded to IEEE's once, at the end. */
void float_matmul_hvx_qf32(const float* a, const float* b, float* c, uint32_t k,
                           uint32_t n, struct rows rows);

/* c = a x bT, b being n by k: a row of weights for each output, as the
 * tensor engine's LINEAR has them. */
void float_linear_scalar(const float* a, const float* b, float* c, uint32_t k,
                         uint32_t n, struct rows outputs, uint32_t m);
void float_linear_hvx_ieee(const float* a, const float* b, float* c, uint32_t k,
                           uint32_t n, struct rows outputs, uint32_t m);
void float_linear_hvx_qf32(const float* a, const float* b, float* c, uint32_t k,
                           uint32_t n, struct rows outputs, uint32_t m);

#endif  // SPIKES_HEXAGON_ENGINE_FIRMWARE_KERNELS_H_
