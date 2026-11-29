"""Fixed experimental plan for the Jupiter native supplement."""

from itertools import permutations


PROFILES = {
    "P0": ("blas/p0", "core", "", ""),
    "P4": ("blas/p4", "batch", "", ""),
    "m4": ("blas/p4", "batch", "fused", "m4"),
    "wide": ("blas/p4", "batch", "fused", "wide"),
    "m4-count": ("blas/p4", "batch", "fused", "m4-count"),
    "wide-count": ("blas/p4", "batch", "fused", "wide-count"),
}
ORDERS = ((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1))
COMPARISONS = (("P0", "P4"), ("P4", "m4"), ("m4", "wide"),
               ("P4", "wide"), ("P0", "wide"))
METRICS = ("wall_ns", "ksp_ns", "reuse_ns", "child_cpu_ns")
WARMUP_AND_FORMAL = (-1, 0, 1, 2)
CALIBRATION_ORDER = "ABBABAAB" * 2


def thermal_slots():
    profiles = tuple(PROFILES)[:4]
    for epoch in range(4):
        for index in range(2):
            slot = 4 * epoch + index
            yield dict(id=f"cal-{slot:02d}", profile="P4", epoch=epoch,
                       arm=CALIBRATION_ORDER[slot], slot=slot)
        for index in range(4):
            order = ORDERS[(index + epoch) % 4]
            for position, role in enumerate(order):
                block = 4 * epoch + index
                yield dict(id=f"block-{block:02d}-{position}", profile=profiles[role],
                           block=block, position=position, epoch=epoch)
        for index in range(2, 4):
            slot = 4 * epoch + index
            yield dict(id=f"cal-{slot:02d}", profile="P4", epoch=epoch,
                       arm=CALIBRATION_ORDER[slot], slot=slot)


def local_slots():
    # Each of the six orders for P4 public, P4 direct, and m4 occurs once.
    for block, order in enumerate(permutations("BEC")):
        for position, role in enumerate(order):
            yield dict(id=f"local-m4-{block}-{position}", family="m4", role=role,
                       block=block, position=position)
    for slot, arm in enumerate("ABBABAAB"):
        yield dict(id=f"local-wide-cal-{slot}", family="wide", role="B", arm=arm, slot=slot)
    for slot, arm in enumerate("ABBABAAB"):
        yield dict(id=f"local-wide-{slot}", family="wide", role="C" if arm == "B" else "B",
                   block=slot // 2, position=slot % 2)


def protocol():
    return {
        "schema": "rvv-front-native-supplement-v1", "grid": 64, "steps": 100, "rhs": 1,
        "vlenb": 32, "cpu_affinity": [0, 1], "omp_threads": 2, "blas_threads": 1,
        "epochs": 4, "blocks": 16, "thermal_slots": list(thermal_slots()),
        "preflight_profiles": list(PROFILES), "local_slots": list(local_slots()),
        "rounds_per_timed_slot": list(WARMUP_AND_FORMAL),
        "thermal_comparisons": [list(pair) for pair in COMPARISONS],
        "comparison_unit": "median of three formal fresh child runs within one slot",
        "interval": "10000 bootstrap resamples of paired blocks (seed 20261029)",
        "gain_criterion": "positive 95% paired lower bound and positive medians in both execution orders",
        "counter_free_app_timing": True,
    }
