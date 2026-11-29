#ifndef FRONT_UPDATE_H
#define FRONT_UPDATE_H

#include <stddef.h>

/*
 * Private OpenBLAS experiment for one double-precision right-hand side.
 * Column-major inputs: unit lower L (n by n) and rectangular A (m by n).
 * On success replace x with L^-1 x and y with y - A x using the solved x.
 * x and y have unit stride and are disjoint from each other and the inputs.
 * A return of zero leaves both outputs untouched and requests the old calls.
 */
#ifdef __cplusplus
extern "C" {
#endif
int openblas_rvv_front_dtrsv_update(size_t n, size_t m, const double *lower,
                                    size_t ldl, const double *update,
                                    size_t lda, double *x, double *y);
#ifdef __cplusplus
}
#endif

#endif
