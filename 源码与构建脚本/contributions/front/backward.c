/* Private OpenBLAS companion for a single double RHS on RV64GCV_Zvl256b.
 * The caller supplies disjoint valid buffers, column-major matrices and
 * unit-stride vectors.  No access before the serial-leaf checks succeed. */
#include <stddef.h>
#include <stdint.h>
typedef long BLASLONG;
typedef double FLOAT;
#define DOUBLE
#define RISCV64_ZVL256B
#include "trsv_rvv_update.h"

/* Each row keeps the exact column order of y[i] = fma(-x[j], a[i,j], y[i]).
 * Negate the product inside the fused operation.  A single group holds all
 * rows, even the final row about to be used in the first diagonal division. */
#define RECTANGLE(group) do {                                                \
    const size_t vl = __riscv_vsetvl_e64##group(n);                           \
    if (vl != n) return 0;                                                    \
    vfloat64##group##_t acc = __riscv_vle64_v_f64##group(y, vl);              \
    for (size_t j = 0; j < m; ++j) {                                         \
      vfloat64##group##_t col = __riscv_vle64_v_f64##group(a + j * lda, vl);  \
      acc = __riscv_vfnmsac_vf_f64##group(acc, x[j], col, vl);                \
    }                                                                         \
    __riscv_vse64_v_f64##group(y, acc, vl);                                    \
  } while (0)

__attribute__((visibility("default")))
int rectangle_then_solve(size_t n, size_t m, const double *upper, size_t ldu,
                         const double *a, size_t lda, const double *x, double *y) {
  if (n < 2 || n > 32 || !m || m > 80 || m * n > 2048 ||
      ldu < n || lda < n || ldu > PTRDIFF_MAX / sizeof(double) / 32 ||
      lda > PTRDIFF_MAX / sizeof(double) / 80)
    return 0;

  if (n <= 8 && m <= 64) {
#ifdef KEEP_SMALL
    /* Ablation only. Keep the predecessor's split for the original domain. */
    const size_t last = n - 1, vl = __riscv_vsetvl_e64m2(last);
    if (vl != last) return 0;
    vfloat64m2_t prefix = __riscv_vle64_v_f64m2(y, vl);
    double pivot = y[last];
    for (size_t j = 0; j < m; ++j) {
      const double *column = a + j * lda;
      vfloat64m2_t v = __riscv_vle64_v_f64m2(column, vl);
      prefix = __riscv_vfmacc_vf_f64m2(prefix, -x[j], v, vl);
      pivot = __builtin_fma(-x[j], column[last], pivot);
    }
    y[last] = pivot;
    __riscv_vse64_v_f64m2(y, prefix, vl);
#else
    if (n <= 4) RECTANGLE(m1);
    else RECTANGLE(m2);
#endif
  } else {
#ifdef SMALL_ONLY
    return 0;
#else
    if (n <= 16) RECTANGLE(m4);
    else RECTANGLE(m8);
#endif
  }
  /* Keep the same materialization point and zero-pivot policy in every arm. */
  __asm__ volatile("" ::: "memory");
  while (n) {
    size_t i = --n;
    const double *u = upper + i * ldu;
    y[i] /= u[i];
    if (i) trsv_rvv_update((long)i, -y[i], u, y);
  }
  return 1;
}
