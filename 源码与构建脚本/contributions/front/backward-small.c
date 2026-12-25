/* Private double-precision serial leaf, using the existing OpenBLAS update.
 * F12 (n x m), U (n x n) and the two unit-stride vectors do not overlap.
 * Return zero before any access if the original two calls must take over. */
#include <stddef.h>
#include <stdint.h>

typedef long BLASLONG;
typedef double FLOAT;
#define DOUBLE
#define RISCV64_ZVL256B
#include "trsv_rvv_update.h"

#ifdef STORE_INTERMEDIATE
#define ENTRY rectangle_then_solve
#else
#define ENTRY openblas_rvv_front_update_dtrsv
#endif

__attribute__((visibility("default")))
int ENTRY(size_t n, size_t m, const double *upper, size_t ldu,
          const double *a, size_t lda, const double *x, double *y) {
  if (n < 2 || n > 8 || !m || m > 64 || lda < n || ldu < n ||
      lda > PTRDIFF_MAX / sizeof(double) / 64 ||
      ldu > PTRDIFF_MAX / sizeof(double) / 8)
    return 0;

  size_t last = n - 1, vl = __riscv_vsetvl_e64m2(last);
  if (vl != last) return 0;
  vfloat64m2_t prefix = __riscv_vle64_v_f64m2(y, vl);
  double pivot = y[last];
  for (size_t col = 0; col < m; ++col) {
    const double *column = a + col * lda;
    double scale = -x[col];
    vfloat64m2_t v = __riscv_vle64_v_f64m2(column, vl);
    prefix = __riscv_vfmacc_vf_f64m2(prefix, scale, v, vl);
    pivot = __builtin_fma(scale, column[last], pivot);
  }

#ifdef STORE_INTERMEDIATE
  /* Control: force the same rectangle to publish its entire intermediate. */
  y[last] = pivot;
  __riscv_vse64_v_f64m2(y, prefix, vl);
  __asm__ volatile("" ::: "memory");
  size_t remaining = n;
#else
  /* One scalar division feeds the active prefix, with no lane extraction. */
  const double *column = upper + last * ldu;
  pivot /= column[last];
  if (pivot != 0.0) {
    vfloat64m2_t v = __riscv_vle64_v_f64m2(column, vl);
    prefix = __riscv_vfmacc_vf_f64m2(prefix, -pivot, v, vl);
  }
  y[last] = pivot;
  __riscv_vse64_v_f64m2(y, prefix, vl);
  size_t remaining = last;
#endif
  while (remaining) {
    const size_t i = --remaining;
    const double *u = upper + i * ldu;
    y[i] /= u[i];
    if (i) trsv_rvv_update((long)i, -y[i], u, y);
  }
  return 1;
}
