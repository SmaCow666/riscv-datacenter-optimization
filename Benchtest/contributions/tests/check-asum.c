#define _GNU_SOURCE
#include <dlfcn.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <unistd.h>

static int cases, failures, sparse_failures, mutations;
static const char *names[] = {"sasum", "dasum", "scasum", "dzasum"};
static int is_double(int p) { return p == 1 || p == 3; }
static int components(int p) { return p >= 2 ? 2 : 1; }
static size_t width(int p) { return is_double(p) ? sizeof(double) : sizeof(float); }
static void put(void *x, int p, size_t i, double v) {
    if (is_double(p)) ((double *)x)[i] = v;
    else ((float *)x)[i] = (float)v;
}
static double get(const void *x, int p, size_t i) {
    return is_double(p) ? ((const double *)x)[i] : ((const float *)x)[i];
}
static double invoke(void *f, int p, int api, int n, void *x, int inc) {
    if (api) {
        if (p == 0) return ((float (*)(int, float *, int))f)(n, x, inc);
        if (p == 1) return ((double (*)(int, double *, int))f)(n, x, inc);
        if (p == 2) return ((float (*)(int, void *, int))f)(n, x, inc);
        return ((double (*)(int, void *, int))f)(n, x, inc);
    }
    if (is_double(p)) return ((double (*)(int *, double *, int *))f)(&n, x, &inc);
    return ((float (*)(int *, float *, int *))f)(&n, x, &inc);
}
static void check(void *f, int p, int api, int n, void *x, int inc,
                  double expected, int sparse, const char *tag) {
    double actual = invoke(f, p, api, n, x, inc);
    int bad = actual != expected;
    cases++;
    failures += bad;
    sparse_failures += bad && sparse;
    if (sparse || bad)
        printf("CASE,%s,%s,%s,%d,%d,%.17g,%.17g,%d\n", tag, names[p],
               api ? "CBLAS" : "Fortran", n, inc, expected, actual, bad);
}
int main(int argc, char **argv) {
    if (argc != 5) return 2;
    const char *label = argv[2];
    int real_only = atoi(argv[3]), allow_failure = atoi(argv[4]);
    void *lib = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!lib) { fprintf(stderr, "dlopen: %s\n", dlerror()); return 2; }
    const int sizes[] = {-1, 0, 1, 2, 3, 4, 7, 8, 9, 15, 16, 17, 31, 32, 33,
                         63, 64, 65, 127, 128, 129, 257};
    const int increments[] = {-1, 0, 1, 2, 3, 7, 31};
    size_t page = (size_t)sysconf(_SC_PAGESIZE);
    for (int p = 0; p < (real_only ? 2 : 4); p++) {
        for (int api = 0; api < 2; api++) {
            char symbol[64];
            snprintf(symbol, sizeof(symbol), api ? "cblas_%s" : "%s_", names[p]);
            void *f = dlsym(lib, symbol);
            if (!f) { fprintf(stderr, "dlsym: %s\n", symbol); return 2; }
            for (size_t a = 0; a < sizeof(sizes)/sizeof(sizes[0]); a++) {
                for (size_t b = 0; b < sizeof(increments)/sizeof(increments[0]); b++) {
                    int n = sizes[a], inc = increments[b], comp = components(p);
                    size_t count = n > 0 && inc > 0 ? ((size_t)(n-1)*inc+1)*comp : 1;
                    size_t bytes = count * width(p);
                    void *x = malloc(bytes), *copy = malloc(bytes);
                    if (!x || !copy) return 2;
                    for (size_t k = 0; k < count; k++) put(x, p, k, -37);
                    double expected = 0;
                    if (inc > 0) for (int i = 0; i < n; i++) {
                        for (int c = 0; c < comp; c++) {
                            double value = (i & 1 ? -1 : 1) * (i+1+c);
                            put(x, p, ((size_t)i*inc)*comp+c, value);
                            expected += fabs(value);
                        }
                    }
                    memcpy(copy, x, bytes);
                    check(f, p, api, n, x, inc, expected, 0, "ordinary");
                    mutations += memcmp(copy, x, bytes) != 0;
                    free(copy); free(x);
                }
            }
            // Every legal element lies immediately before an inaccessible page.
            // Wrong element counts or overreads fault instead of being hidden by malloc.
            for (int n = 1; n <= 65; n++) {
                size_t used = (size_t)n * components(p) * width(p);
                void *area = mmap(NULL, 2*page, PROT_READ|PROT_WRITE,
                                  MAP_PRIVATE|MAP_ANONYMOUS, -1, 0);
                if (area == MAP_FAILED || mprotect((char *)area+page, page, PROT_NONE)) return 2;
                void *x = (char *)area + page - used;
                for (int i = 0; i < n*components(p); i++) put(x, p, i, -1);
                check(f, p, api, n, x, 1, n*components(p), 0, "guard-page");
                if (munmap(area, 2*page)) return 2;
            }
            const int large_sizes[] = {2, 3, 5, 9, 17};
            for (int delta = -1; delta <= 1; delta++) {
                int comp = components(p);
                int inc = (int)((UINT64_C(1)<<32)/(width(p)*comp)) + delta;
                for (size_t k = 0; k < sizeof(large_sizes)/sizeof(large_sizes[0]); k++) {
                    int n = large_sizes[k];
                    uint64_t last = (uint64_t)(n-1)*(unsigned)inc*comp;
                    size_t bytes = (last+comp)*width(p);
                    size_t mapped = (bytes + page-1)/page*page;
                    void *area = mmap(NULL, mapped+2*page, PROT_NONE,
                                      MAP_PRIVATE|MAP_ANONYMOUS|MAP_NORESERVE, -1, 0);
                    if (area == MAP_FAILED) { perror("sparse mmap"); return 2; }
                    void *x = (char *)area+page;
                    if (mprotect(x, mapped, PROT_READ|PROT_WRITE)) return 2;
                    double expected = 0;
                    for (int i = 0; i < n; i++) for (int c = 0; c < comp; c++) {
                        double value = -(i+1+c);
                        put(x, p, (uint64_t)i*(unsigned)inc*comp+c, value);
                        expected += fabs(value);
                    }
                    check(f, p, api, n, x, inc, expected, 1, label);
                    for (int i = 0; i < n; i++) for (int c = 0; c < comp; c++)
                        mutations += get(x, p, (uint64_t)i*(unsigned)inc*comp+c) != -(i+1+c);
                    if (munmap(area, mapped+2*page)) return 2;
                }
            }
        }
    }
    struct rusage usage;
    if (getrusage(RUSAGE_SELF, &usage)) return 2;
    printf("SUMMARY,%s,cases=%d,failures=%d,sparse_failures=%d,mutations=%d,maxrss_kib=%ld\n",
           label, cases, failures, sparse_failures, mutations, usage.ru_maxrss);
    dlclose(lib);
    return mutations || (!allow_failure && failures) || (allow_failure && !failures);
}
