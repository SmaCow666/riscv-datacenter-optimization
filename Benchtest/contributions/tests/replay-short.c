#define _GNU_SOURCE
#include "p4-pair.h"

#include <inttypes.h>
#include <stdint.h>
#include <string.h>
#include <time.h>

enum { MAX_N = 64, MAX_M = 128, REPEATS = 1 };

struct shape {
  int n, m;
  unsigned count, window;
};

static const struct shape shapes[] = {
#include "pilot-shapes.h"
};

struct input {
  double lower[MAX_N * MAX_N], update[MAX_M * MAX_N];
  double x0[MAX_N], y0[MAX_M];
};

static struct input inputs[sizeof(shapes) / sizeof(shapes[0])];

static uint64_t time_ns(void) {
  struct timespec now;
  if (clock_gettime(CLOCK_MONOTONIC, &now))
    abort();
  return (uint64_t)now.tv_sec * UINT64_C(1000000000) + now.tv_nsec;
}

static uint64_t hash_values(uint64_t hash, const double *data, int n) {
  for (int i = 0; i < n; ++i) {
    uint64_t bits;
    memcpy(&bits, data + i, sizeof(bits));
    hash = (hash ^ bits) * UINT64_C(1099511628211);
  }
  return hash;
}

static void initialize(void) {
  for (size_t i = 0; i < sizeof(shapes) / sizeof(shapes[0]); ++i) {
    const int n = shapes[i].n, m = shapes[i].m;
    struct input *input = inputs + i;
    for (int col = 0; col < n; ++col) {
      for (int row = col + 1; row < n; ++row)
        input->lower[col * n + row] = ((col * 13 + row) % 21 - 10) * 0x1.0765p-8;
      for (int row = 0; row < m; ++row)
        input->update[col * m + row] = ((col + row * 7) % 17 - 8) * 0x1.0123p-6;
      input->x0[col] = ((col * 3 + 2) % 11 - 5) * 0x1.0543p-4;
    }
    for (int row = 0; row < m; ++row)
      input->y0[row] = ((row * 13 + 4) % 19 - 9) * 0x1.0876p-5;
  }
}

int main(int argc, char **argv) {
  if (argc != 4 || strlen(argv[1]) != 1 || !strchr("BC", argv[1][0]))
    return 2;
  const char role = argv[1][0];
  struct p4_pair p4 = load_p4(argv[2]);
  front_update_fn fuse = load_fusion(argv[3]);
  Dl_info lower_info, update_info;
  if (!dladdr((void *)p4.lower, &lower_info) || !dladdr((void *)p4.update, &update_info))
    return 2;
  printf("FRONT_PILOT_P4 %s %s\n", lower_info.dli_fname, update_info.dli_fname);
  initialize();

  for (int round = -1; round < 2; ++round) {
    uint64_t hash = UINT64_C(14695981039346656037);
    uint64_t calls = 0;
    uint64_t elapsed[4] = {0}, hits = 0;
    for (size_t i = 0; i < sizeof(shapes) / sizeof(shapes[0]); ++i) {
      const int n = shapes[i].n, m = shapes[i].m;
      const struct input *input = inputs + i;
      double x[MAX_N], y[MAX_M];
      unsigned count = shapes[i].count * REPEATS;
      uint64_t start = time_ns();
      for (unsigned k = 0; k < count; ++k) {
        memcpy(x, input->x0, n * sizeof(double));
        memcpy(y, input->y0, m * sizeof(double));
        if (fuse(n, m, input->lower, n, input->update, m, x, y))
          ++hits;
        else
          public_pair(p4, n, m, input->lower, n, input->update, m, x, y);
      }
      elapsed[shapes[i].window] += time_ns() - start;
      calls += count;
      hash = hash_values(hash_values(hash, x, n), y, m);
    }
    printf("FRONT_PILOT {\"role\":\"%c\",\"round\":%d,\"wall_ns\":%" PRIu64
           ",\"original_ns\":%" PRIu64 ",\"m8_ns\":%" PRIu64 ",\"two_m8_ns\":%" PRIu64
           ",\"fallback_ns\":%" PRIu64 ",\"calls\":%" PRIu64 ",\"hits\":%" PRIu64
           ",\"checksum\":\"%016" PRIx64 "\"}\n", role, round,
           elapsed[0] + elapsed[1] + elapsed[2] + elapsed[3], elapsed[0], elapsed[1], elapsed[2],
           elapsed[3], calls, hits, hash);
  }
  return 0;
}
