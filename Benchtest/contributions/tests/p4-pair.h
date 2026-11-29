#ifndef P4_PAIR_H
#define P4_PAIR_H

#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>

typedef int (*front_update_fn)(size_t, size_t, const double *, size_t,
                               const double *, size_t, double *, double *);

struct p4_pair {
  void (*trsv)(const char *, const char *, const char *, const int *,
               const double *, const int *, double *, const int *);
  void (*gemv)(const char *, const int *, const int *, const double *,
               const double *, const int *, const double *, const int *,
               const double *, double *, const int *);
  int (*lower)(long, const double *, long, double *, long, void *);
  int (*update)(long, long, long, double, const double *, long,
                const double *, long, double *, long, double *);
};

static void *symbol(void *lib, const char *name) {
  void *address = dlsym(lib, name);
  if (!address) {
    fprintf(stderr, "Cannot resolve %s: %s\n", name, dlerror());
    exit(2);
  }
  return address;
}

static struct p4_pair load_p4(const char *path) {
  void *lib = dlopen(path, RTLD_NOW | RTLD_LOCAL);
  if (!lib) {
    fprintf(stderr, "%s\n", dlerror());
    exit(2);
  }
  return (struct p4_pair){
    .trsv = symbol(lib, "dtrsv_"),
    .gemv = symbol(lib, "dgemv_"),
    .lower = symbol(lib, "dtrsv_NLU"),
    .update = symbol(lib, "dgemv_n"),
  };
}

static front_update_fn load_fusion(const char *path) {
  void *lib = dlopen(path, RTLD_NOW | RTLD_LOCAL);
  if (!lib) {
    fprintf(stderr, "%s\n", dlerror());
    exit(2);
  }
  return symbol(lib, "openblas_rvv_front_dtrsv_update");
}

static inline void public_pair(struct p4_pair p4, int n, int m,
                               const double *lower, int ldl,
                               const double *update, int lda,
                               double *x, double *y) {
  const char l = 'L', nt = 'N', u = 'U';
  const int inc = 1;
  const double minus_one = -1.0, one = 1.0;
  p4.trsv(&l, &nt, &u, &n, lower, &ldl, x, &inc);
  p4.gemv(&nt, &m, &n, &minus_one, update, &lda, x, &inc, &one, y, &inc);
}

static inline void internal_pair(struct p4_pair p4, int n, int m,
                                 const double *lower, int ldl,
                                 const double *update, int lda,
                                 double *x, double *y) {
  p4.lower(n, lower, ldl, x, 1, NULL);
  p4.update(m, n, 0, -1.0, update, lda, x, 1, y, 1, NULL);
}

#endif
