#define _GNU_SOURCE
#include "p4-pair.h"

#include <float.h>
#include <math.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

struct guarded {
  void *mapping;
  double *data;
  size_t bytes;
};

static unsigned read_flags(void) {
  unsigned value;
  __asm__ volatile("csrr %0,fflags" : "=r"(value) : : "memory");
  return value;
}

static void clear_flags(void) {
  __asm__ volatile("csrw fflags,zero" : : : "memory");
}

static void set_rounding(unsigned mode) {
  __asm__ volatile("csrw frm,%0" : : "r"(mode) : "memory");
}

static struct guarded guarded(size_t count) {
  size_t page = (size_t)sysconf(_SC_PAGESIZE);
  size_t pages = (count * sizeof(double) + page - 1) / page;
  struct guarded buffer = {.bytes = (pages + 2) * page};
  buffer.mapping = mmap(NULL, buffer.bytes, PROT_NONE,
                        MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
  if (buffer.mapping == MAP_FAILED ||
      mprotect((char *)buffer.mapping + page, pages * page, PROT_READ | PROT_WRITE))
    abort();
  buffer.data = (double *)((char *)buffer.mapping + (pages + 1) * page) - count;
  return buffer;
}

static void readonly(struct guarded buffer) {
  size_t page = (size_t)sysconf(_SC_PAGESIZE);
  if (mprotect((char *)buffer.mapping + page, buffer.bytes - 2 * page, PROT_READ))
    abort();
}

static void release(struct guarded buffer) {
  if (munmap(buffer.mapping, buffer.bytes))
    abort();
}

static void oracle(int n, int m, const double *l, int ldl,
                   const double *a, int lda, double *x, double *y) {
  for (int col = 0; col + 1 < n; ++col) {
    const double t = -x[col];
    if (t != 0.0)
      for (int row = col + 1; row < n; ++row)
        x[row] = fma(t, l[(size_t)col * ldl + row], x[row]);
  }
  for (int col = 0; col < n; ++col) {
    volatile double t = -1.0 * x[col];
    for (int row = 0; row < m; ++row)
      y[row] = fma(t, a[(size_t)col * lda + row], y[row]);
  }
}

static const uint64_t sentinel = UINT64_C(0x7ff0000000000001); /* signaling NaN */
static unsigned checked, declined, extremes, failures;

static void test_case(struct p4_pair p4, front_update_fn fuse, int n, int m,
                      int vlenb, int padding, unsigned rounding, int pattern) {
  const int ldl = n + padding, lda = m + padding;
  struct guarded lower = guarded((size_t)ldl * n);
  struct guarded update = guarded((size_t)lda * n);
  struct guarded xs[4], ys[4];
  double x0[65], y0[65];
  x0[0] = y0[0] = 0x1.23p+9;
  for (int j = 0; j < n; ++j) {
    for (int i = 0; i < ldl; ++i) {
      double *cell = lower.data + (size_t)j * ldl + i;
      if (i <= j || i >= n)
        memcpy(cell, &sentinel, sizeof(sentinel));
      else
        *cell = ((j * 5 + i) % 11 - 5) * 0x1.0123456789abcp-6;
    }
    for (int i = 0; i < lda; ++i) {
      double *cell = update.data + (size_t)j * lda + i;
      if (i >= m)
        memcpy(cell, &sentinel, sizeof(sentinel));
      else
        *cell = ((j * 3 + i) % 13 - 6) * 0x1.07654321p-6;
    }
    x0[j + 1] = (j % 7 - 3) * 0x1.14fabcdp-3;
  }
  for (int i = 0; i < m; ++i)
    y0[i + 1] = (i % 9 - 4) * 0x1.014cfp-3;

  if (pattern) {
    x0[1] = pattern == 1 ? -0.0 : 2.0;
    update.data[m - 1] = pattern == 1 ? INFINITY : DBL_MAX;
    y0[m] = pattern == 1 ? 1.0 : -DBL_MAX;
    if (n > 1)
      lower.data[1] = pattern == 1 ? INFINITY : DBL_MIN;
    if (pattern == 4) {
      x0[1] = 0x1p-53;
      update.data[m - 1] = DBL_MIN;
      y0[m] = 0.0;
    }
    if (pattern == 3) {
      memcpy(&x0[1], &sentinel, sizeof(sentinel));
      if (n > 1)
        update.data[lda] = -0x0.0000000000001p-1022;
    }
    ++extremes;
  }
  for (int role = 0; role < 4; ++role) {
    xs[role] = guarded(n + 1);
    ys[role] = guarded(m + 1);
    memcpy(xs[role].data, x0, (n + 1) * sizeof(double));
    memcpy(ys[role].data, y0, (m + 1) * sizeof(double));
  }
  readonly(lower);
  readonly(update);

  set_rounding(rounding);
  clear_flags();
  public_pair(p4, n, m, lower.data, ldl, update.data, lda,
              xs[0].data + 1, ys[0].data + 1);
  unsigned expected_flags = read_flags();
  clear_flags();
  internal_pair(p4, n, m, lower.data, ldl, update.data, lda,
                xs[1].data + 1, ys[1].data + 1);
  unsigned internal_flags = read_flags();
  clear_flags();
  int used = fuse(n, m, lower.data, ldl, update.data, lda,
                  xs[2].data + 1, ys[2].data + 1);
  unsigned fused_flags = read_flags();
  clear_flags();
  oracle(n, m, lower.data, ldl, update.data, lda,
         xs[3].data + 1, ys[3].data + 1);
  unsigned oracle_flags = read_flags();
  set_rounding(0);

  int expect_use = m <= 2 * vlenb && n * m <= 2048;
  int bad = used != expect_use || internal_flags != expected_flags ||
            oracle_flags != expected_flags;
  if (used) {
    ++checked;
    bad |= fused_flags != expected_flags;
  } else {
    ++declined;
    bad |= fused_flags != 0 ||
           memcmp(xs[2].data, x0, (n + 1) * sizeof(double)) != 0 ||
           memcmp(ys[2].data, y0, (m + 1) * sizeof(double)) != 0;
  }
  for (int role = 1; role < 4; ++role) {
    if (role == 2 && !used)
      continue;
    bad |= memcmp(xs[0].data, xs[role].data, (n + 1) * sizeof(double)) != 0 ||
           memcmp(ys[0].data, ys[role].data, (m + 1) * sizeof(double)) != 0;
  }
  if (bad && failures < 8)
    printf("FRONT_FAIL n=%d m=%d pad=%d frm=%u pattern=%d used=%d flags=%u/%u/%u/%u\n",
           n, m, padding, rounding, pattern, used, expected_flags, internal_flags,
           fused_flags, oracle_flags);
  failures += !!bad;
  release(lower);
  release(update);
  for (int role = 0; role < 4; ++role) {
    release(xs[role]);
    release(ys[role]);
  }
}

int main(int argc, char **argv) {
  if (argc != 4)
    return 2;
  alarm(180);
  setvbuf(stdout, NULL, _IONBF, 0);
  struct p4_pair p4 = load_p4(argv[1]);
  front_update_fn fuse = load_fusion(argv[2]);
  int vlenb = atoi(argv[3]);
  unsigned long actual_vlenb;
  __asm__ volatile("csrr %0,0xc22" : "=r"(actual_vlenb)); /* vlenb */
  if (vlenb != (int)actual_vlenb)
    return 2;
  const int ns[] = {1, 2, 3, 4, 7, 8, 9, 10, 12, 16, 17, 21, 31, 32, 33, 63, 64};
  const int ms[] = {1, 2, 3, 4, 6, 8, 12, 15, 16, 17, 18, 20, 28, 31, 32, 33, 34, 37, 44, 47, 62, 63, 64};
  for (unsigned mode = 0; mode < 5; ++mode)
    for (size_t ni = 0; ni < sizeof(ns) / sizeof(ns[0]); ++ni)
      for (size_t mi = 0; mi < sizeof(ms) / sizeof(ms[0]); ++mi)
        for (int pad = 0; pad <= 3; pad += 3)
          test_case(p4, fuse, ns[ni], ms[mi], vlenb, pad, mode, 0);
  const int edge[][2] = {{1,1}, {3,8}, {8,3}, {3,17}, {3,33}, {7,44}, {15,47}, {31,63}, {32,64}, {64,32}};
  for (unsigned mode = 0; mode < 5; ++mode)
    for (size_t k = 0; k < sizeof(edge) / sizeof(edge[0]); ++k)
      for (int pattern = 1; pattern <= 4; ++pattern)
        test_case(p4, fuse, edge[k][0], edge[k][1], vlenb, 1, mode, pattern);
  const size_t invalid[][4] = {
    {0, 4, 1, 4}, {4, 0, 4, 1}, {65, 4, 65, 4}, {4, 65, 4, 65}, {64, 33, 64, 33},
    {4, 4, 3, 4}, {4, 4, 4, 3}, {4, 4, SIZE_MAX, 4}, {4, 4, 4, SIZE_MAX},
  };
  for (size_t i = 0; i < sizeof(invalid) / sizeof(invalid[0]); ++i)
    failures += fuse(invalid[i][0], invalid[i][1], NULL, invalid[i][2],
                     NULL, invalid[i][3], NULL, NULL) != 0;
  printf("FRONT_CHECK {\"vlenb\":%d,\"accepted\":%u,\"declined\":%u,"
         "\"extreme_cases\":%u,\"invalid_controls\":9,\"rounding_modes\":5,"
         "\"failures\":%u}\n", vlenb, checked, declined, extremes, failures);
  return failures != 0;
}
