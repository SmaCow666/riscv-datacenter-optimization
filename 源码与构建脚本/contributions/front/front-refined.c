#define _GNU_SOURCE
#include "front-update.h"

#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

typedef long BLASLONG;
typedef double FLOAT;
#define RISCV64_ZVL256B
#define DOUBLE
#include "trsv_rvv_update.h"

enum { MAX_SEPARATOR = 64, MAX_UPDATE = 64, SERIAL_PRODUCT = 2048 };
enum update_path { M4, M8, TWO_M8, PATH_COUNT };

#ifdef FRONT_CENSUS
#include <stdatomic.h>
static _Atomic unsigned long attempts, paths[PATH_COUNT];

__attribute__((destructor)) static void report_paths(void) {
  printf("FRONT_ATTEMPTS %lu\n", atomic_load_explicit(&attempts, memory_order_relaxed));
  for (unsigned k = 0; k < PATH_COUNT; ++k)
    printf("FRONT_WIDTH_PATH %u %lu\n", k, atomic_load_explicit(&paths[k], memory_order_relaxed));
}

static inline void record_path(enum update_path path) {
  atomic_fetch_add_explicit(&paths[path], 1, memory_order_relaxed);
}
#else
#define record_path(path) ((void)0)
#endif

static inline double solve_column(size_t n, size_t col, const double *lower,
                                  size_t ldl, double *x) {
  double scale = -x[col];
  size_t remaining = n - col - 1;
  if (remaining)
    trsv_rvv_update((BLASLONG)remaining, scale, lower + col * ldl + col + 1,
                    x + col + 1);
  return scale;
}

/* Both widths implement the same rectangle recurrence for each row. */
#define DEFINE_ONE_GROUP(group)                                                \
  static inline void update_##group(                                           \
      size_t n, size_t vl, const double *lower, size_t ldl,                     \
      const double *update, size_t lda, double *x, double *y) {                 \
    vfloat64##group##_t acc = __riscv_vle64_v_f64##group(y, vl);                 \
    for (size_t col = 0; col < n; ++col) {                                      \
      double scale = solve_column(n, col, lower, ldl, x);                       \
      vfloat64##group##_t column = __riscv_vle64_v_f64##group(update + col * lda, vl); \
      acc = __riscv_vfmacc_vf_f64##group(acc, scale, column, vl);                \
    }                                                                          \
    __riscv_vse64_v_f64##group(y, acc, vl);                                     \
  }

DEFINE_ONE_GROUP(m4)
DEFINE_ONE_GROUP(m8)
#undef DEFINE_ONE_GROUP

static inline void update_two_m8(size_t n, size_t vl, int odd,
                                 const double *lower, size_t ldl,
                                 const double *update, size_t lda,
                                 double *x, double *y) {
  size_t paired = 2 * vl;
  vfloat64m8_t first = __riscv_vle64_v_f64m8(y, vl);
  vfloat64m8_t second = __riscv_vle64_v_f64m8(y + vl, vl);
  double last = odd ? y[paired] : 0.0;
  for (size_t col = 0; col < n; ++col) {
    const double *column = update + col * lda;
    double scale = solve_column(n, col, lower, ldl, x);
    vfloat64m8_t top = __riscv_vle64_v_f64m8(column, vl);
    first = __riscv_vfmacc_vf_f64m8(first, scale, top, vl);
    vfloat64m8_t bottom = __riscv_vle64_v_f64m8(column + vl, vl);
    second = __riscv_vfmacc_vf_f64m8(second, scale, bottom, vl);
    if (odd)
      last = __builtin_fma(scale, column[paired], last);
  }
  __riscv_vse64_v_f64m8(y, first, vl);
  __riscv_vse64_v_f64m8(y + vl, second, vl);
  if (odd)
    y[paired] = last;
}

/* Keep the wider group's register allocation and area check off the m4 path. */
__attribute__((noinline))
static int update_wider(size_t n, size_t m, const double *lower, size_t ldl,
                        const double *update, size_t lda, double *x, double *y) {
  /* n is already bounded. This leaf needs 2*m*n <= 64*64. */
  if (m > MAX_UPDATE || m * n > SERIAL_PRODUCT)
    return 0;
  size_t vl = __riscv_vsetvl_e64m8(m);
  if (vl == m) {
    record_path(M8);
    update_m8(n, vl, lower, ldl, update, lda, x, y);
    return 1;
  }
  /* Equal slices share vl. The optional last row is one scalar FMA per
   * column. Every rectangle row visits zeros as well as nonzero pivots. */
  size_t half = m / 2;
  vl = __riscv_vsetvl_e64m8(half);
  if (vl != half)
    return 0;
  record_path(TWO_M8);
  update_two_m8(n, vl, m & 1, lower, ldl, update, lda, x, y);
  return 1;
}

__attribute__((visibility("default")))
int openblas_rvv_front_dtrsv_update(size_t n, size_t m, const double *lower,
                                    size_t ldl, const double *update,
                                    size_t lda, double *x, double *y) {
#ifdef FRONT_CENSUS
  atomic_fetch_add_explicit(&attempts, 1, memory_order_relaxed);
#endif
  if (!n || n > MAX_SEPARATOR || !m || ldl < n || lda < m)
    return 0;
  const size_t max_ld = (size_t)PTRDIFF_MAX / sizeof(double) / MAX_SEPARATOR;
  if (ldl > max_ld || lda > max_ld)
    return 0;

  if (m <= SERIAL_PRODUCT / MAX_SEPARATOR) {
    size_t vl = __riscv_vsetvl_e64m4(m);
    if (vl == m) {
      record_path(M4);
      update_m4(n, vl, lower, ldl, update, lda, x, y);
      return 1;
    }
  }
  return update_wider(n, m, lower, ldl, update, lda, x, y);
}

__attribute__((constructor)) static void identify(void) {
  Dl_info info;
  if (!dladdr((void *)openblas_rvv_front_dtrsv_update, &info))
    abort();
  printf("FRONT_UPDATE_PROVIDER %s\n", info.dli_fname);
}
