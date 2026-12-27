#include "kernels.h"

#include <hexagon_protos.h>
#include <hexagon_types.h>
#include <hvx_hexagon_protos.h>

/* Compiled with -ffp-contract=off: a product and a sum are two roundings,
 * in scalar code as on HVX, so that the two can be compared bit for bit. */

#define FLOATS 32u /* in an HVX vector of 128 bytes */

static uint32_t bits_of(float value) {
  union {
    float value;
    uint32_t bits;
  } both = {.value = value};
  return both.bits;
}

void int8_matmul_scalar(const int8_t* a, const int8_t* b, int32_t* c,
                        uint32_t k, uint32_t n, struct rows rows) {
  for (uint32_t row = rows.first; row < rows.last; ++row) {
    for (uint32_t column = 0; column < n; ++column) {
      int32_t sum = 0;
      for (uint32_t inner = 0; inner < k; ++inner) {
        sum += (int32_t)a[row * k + inner] * (int32_t)b[inner * n + column];
      }
      c[row * n + column] = sum;
    }
  }
}

void pack_int8(const int8_t* b, int8_t* packed, uint32_t k, uint32_t n) {
  /* A panel is 32 columns; within it, four rows at a time. */
  for (uint32_t panel = 0; panel < n; panel += FLOATS) {
    for (uint32_t row = 0; row < k; row += 4) {
      for (uint32_t column = 0; column < FLOATS; ++column) {
        for (uint32_t each = 0; each < 4; ++each) {
          *packed++ = row + each < k ? b[(row + each) * n + panel + column] : 0;
        }
      }
    }
  }
}

void int8_matmul_hvx(const int8_t* a, const int8_t* packed, int32_t* c,
                     uint32_t k, uint32_t n, struct rows rows) {
  const uint32_t fours = k / 4;
  for (uint32_t row = rows.first; row < rows.last; ++row) {
    const int32_t* a_row = (const int32_t*)(a + row * k);
    const HVX_Vector* b = (const HVX_Vector*)packed;
    HVX_UVector* out = (HVX_UVector*)(c + row * n);
    for (uint32_t panel = 0; panel < n; panel += FLOATS) {
      HVX_Vector sum = Q6_V_vzero();
      for (uint32_t inner = 0; inner < fours; ++inner) {
        sum = Q6_Vw_vrmpyacc_VwVbVb(sum, *b++, Q6_V_vsplat_R(a_row[inner]));
      }
      *out++ = sum;
    }
  }
}

void float_matmul_scalar(const float* a, const float* b, float* c, uint32_t k,
                         uint32_t n, struct rows rows) {
  for (uint32_t row = rows.first; row < rows.last; ++row) {
    for (uint32_t column = 0; column < n; ++column) {
      float sum = 0;
      for (uint32_t inner = 0; inner < k; ++inner) {
        sum += a[row * k + inner] * b[inner * n + column];
      }
      c[row * n + column] = sum;
    }
  }
}

void float_matmul_hvx_ieee(const float* a, const float* b, float* c, uint32_t k,
                           uint32_t n, struct rows rows) {
  for (uint32_t row = rows.first; row < rows.last; ++row) {
    for (uint32_t panel = 0; panel < n; panel += FLOATS) {
      HVX_Vector sum = Q6_V_vzero();
      for (uint32_t inner = 0; inner < k; ++inner) {
        const HVX_Vector of_a = Q6_V_vsplat_R(bits_of(a[row * k + inner]));
        const HVX_Vector of_b = *(const HVX_UVector*)(b + inner * n + panel);
        sum = Q6_Vsf_vadd_VsfVsf(sum, Q6_Vsf_vmpy_VsfVsf(of_a, of_b));
      }
      *(HVX_UVector*)(c + row * n + panel) = sum;
    }
  }
}

void float_matmul_hvx_qf32(const float* a, const float* b, float* c, uint32_t k,
                           uint32_t n, struct rows rows) {
  for (uint32_t row = rows.first; row < rows.last; ++row) {
    for (uint32_t panel = 0; panel < n; panel += FLOATS) {
      HVX_Vector sum = Q6_V_vzero();
      for (uint32_t inner = 0; inner < k; ++inner) {
        const HVX_Vector of_a = Q6_V_vsplat_R(bits_of(a[row * k + inner]));
        const HVX_Vector of_b = *(const HVX_UVector*)(b + inner * n + panel);
        sum = Q6_Vqf32_vadd_Vqf32Vqf32(sum, Q6_Vqf32_vmpy_VsfVsf(of_a, of_b));
      }
      *(HVX_UVector*)(c + row * n + panel) = Q6_Vsf_equals_Vqf32(sum);
    }
  }
}

void float_linear_scalar(const float* a, const float* b, float* c, uint32_t k,
                         uint32_t n, struct rows outputs, uint32_t m) {
  for (uint32_t row = 0; row < m; ++row) {
    for (uint32_t output = outputs.first; output < outputs.last; ++output) {
      float sum = 0;
      for (uint32_t inner = 0; inner < k; ++inner) {
        sum += a[row * k + inner] * b[output * k + inner];
      }
      c[row * n + output] = sum;
    }
  }
}

/* The sum of a vector's 32 floats: halves onto halves, five times. */
static float total_ieee(HVX_Vector sums) {
  for (uint32_t bytes = 64; bytes >= 4; bytes /= 2) {
    sums = Q6_Vsf_vadd_VsfVsf(sums, Q6_V_vror_VR(sums, bytes));
  }
  float all[FLOATS] __attribute__((aligned(128)));
  *(HVX_Vector*)all = sums;
  return all[0];
}

static float total_qf32(HVX_Vector sums) {
  for (uint32_t bytes = 64; bytes >= 4; bytes /= 2) {
    sums = Q6_Vqf32_vadd_Vqf32Vqf32(sums, Q6_V_vror_VR(sums, bytes));
  }
  float all[FLOATS] __attribute__((aligned(128)));
  *(HVX_Vector*)all = Q6_Vsf_equals_Vqf32(sums);
  return all[0];
}

void float_linear_hvx_ieee(const float* a, const float* b, float* c, uint32_t k,
                           uint32_t n, struct rows outputs, uint32_t m) {
  for (uint32_t row = 0; row < m; ++row) {
    for (uint32_t output = outputs.first; output < outputs.last; ++output) {
      const HVX_UVector* of_a = (const HVX_UVector*)(a + row * k);
      const HVX_UVector* of_b = (const HVX_UVector*)(b + output * k);
      HVX_Vector sums = Q6_V_vzero();
      for (uint32_t inner = 0; inner < k; inner += FLOATS) {
        sums = Q6_Vsf_vadd_VsfVsf(sums, Q6_Vsf_vmpy_VsfVsf(*of_a++, *of_b++));
      }
      c[row * n + output] = total_ieee(sums);
    }
  }
}

void float_linear_hvx_qf32(const float* a, const float* b, float* c, uint32_t k,
                           uint32_t n, struct rows outputs, uint32_t m) {
  for (uint32_t row = 0; row < m; ++row) {
    for (uint32_t output = outputs.first; output < outputs.last; ++output) {
      const HVX_UVector* of_a = (const HVX_UVector*)(a + row * k);
      const HVX_UVector* of_b = (const HVX_UVector*)(b + output * k);
      HVX_Vector sums = Q6_V_vzero();
      for (uint32_t inner = 0; inner < k; inner += FLOATS) {
        sums = Q6_Vqf32_vadd_Vqf32Vqf32(sums,
                                        Q6_Vqf32_vmpy_VsfVsf(*of_a++, *of_b++));
      }
      c[row * n + output] = total_qf32(sums);
    }
  }
}
