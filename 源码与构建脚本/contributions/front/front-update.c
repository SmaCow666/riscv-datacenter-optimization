#define _GNU_SOURCE
#include "front-update.h"

#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

/* Reuse the shipped S01 triangular tail update. The build freezes its header
 * and license beside this source. */
typedef long BLASLONG;
typedef double FLOAT;
#define RISCV64_ZVL256B
#define DOUBLE
#include "trsv_rvv_update.h"

/* The bounds fit both serial leaf decisions in the STRUMPACK caller:
 * n*n <= 4096 and 2*m*n <= 4096. A one-vector update fits iff vl == m. */
enum { MAX_SEPARATOR = 64, MAX_UPDATE = 32 };

#ifdef FRONT_CENSUS
#include <stdatomic.h>
static _Atomic unsigned long attempts, hits[MAX_SEPARATOR + 1][MAX_UPDATE + 1];

__attribute__((destructor)) static void report_shapes(void) {
  printf("FRONT_ATTEMPTS %lu\n", atomic_load_explicit(&attempts, memory_order_relaxed));
  for (size_t n = 1; n <= MAX_SEPARATOR; ++n) {
    for (size_t m = 1; m <= MAX_UPDATE; ++m) {
      unsigned long count = atomic_load_explicit(&hits[n][m], memory_order_relaxed);
      if (count)
        printf("FRONT_SHAPE %zu %zu %lu\n", n, m, count);
    }
  }
}
#endif

__attribute__((visibility("default")))
int openblas_rvv_front_dtrsv_update(size_t n, size_t m, const double *lower,
                                    size_t ldl, const double *update,
                                    size_t lda, double *x, double *y) {
#ifdef FRONT_CENSUS
  atomic_fetch_add_explicit(&attempts, 1, memory_order_relaxed);
#endif
  if (!n || n > MAX_SEPARATOR || !m || m > MAX_UPDATE || ldl < n || lda < m)
    return 0;
  const size_t max_ld = (size_t)PTRDIFF_MAX / sizeof(double) / MAX_SEPARATOR;
  if (ldl > max_ld || lda > max_ld)
    return 0;

  size_t vl = __riscv_vsetvl_e64m4(m);
  if (vl != m)
    return 0;

#ifdef FRONT_CENSUS
  atomic_fetch_add_explicit(&hits[n][m], 1, memory_order_relaxed);
#endif
  vfloat64m4_t acc = __riscv_vle64_v_f64m4(y, vl);
  for (size_t col = 0; col < n; ++col) {
    double solved = x[col];
    size_t remaining = n - col - 1;
    if (remaining)
      trsv_rvv_update((BLASLONG)remaining, -solved,
                      lower + col * ldl + col + 1, x + col + 1);
    vfloat64m4_t column = __riscv_vle64_v_f64m4(update + col * lda, vl);
    /* The rectangular update visits even a zero pivot. 0*Inf has the same
     * behavior here as in P4 DGEMV. */
    acc = __riscv_vfmacc_vf_f64m4(acc, -1.0 * solved, column, vl);
  }
  __riscv_vse64_v_f64m4(y, acc, vl);
  return 1;
}

__attribute__((constructor)) static void identify(void) {
  Dl_info info;
  if (!dladdr((void *)openblas_rvv_front_dtrsv_update, &info))
    abort();
  printf("FRONT_UPDATE_PROVIDER %s\n", info.dli_fname);
}
