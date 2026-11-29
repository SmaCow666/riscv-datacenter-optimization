"""Report A–D crossed with the two measured fusion stages on both QEMU builds."""

KERNEL_CHECK_TIMEOUT = 1200
FUSION_GATE_TIMEOUT = 1500

ARMS = {
    "A": {"qemu": "baseline", "profile": "P0"},
    "B": {"qemu": "baseline", "profile": "P4"},
    "C": {"qemu": "composite", "profile": "P0"},
    "D": {"qemu": "composite", "profile": "P4"},
    "E": {"qemu": "baseline", "profile": "m4"},
    "F": {"qemu": "composite", "profile": "m4"},
    "G": {"qemu": "baseline", "profile": "wide"},
    "H": {"qemu": "composite", "profile": "wide"},
}

GUEST_METRICS = ("wall_ns", "ksp_ns", "reuse_ns", "child_cpu_ns")
HOST_METRICS = ("host_boot_wall_ns", "host_boot_cpu_ns", "host_region_wall_ns",
                "host_region_cpu_ns", "host_slot_cpu_ns", "host_rss_peak_kb")

COMPARISONS = (
    ("A", "B", "基础库优化，官方 QEMU"),
    ("A", "C", "替换 QEMU，P0"),
    ("A", "D", "原报告三组件组合"),
    ("B", "D", "替换 QEMU，P4"),
    ("C", "D", "基础库优化，优化 QEMU"),
    ("B", "E", "P4 上增加 m4，官方 QEMU"),
    ("E", "G", "m4 到宽块，官方 QEMU"),
    ("B", "G", "P4 到宽块，官方 QEMU"),
    ("A", "G", "P0 到宽块，官方 QEMU"),
    ("D", "F", "P4 上增加 m4，优化 QEMU"),
    ("F", "H", "m4 到宽块，优化 QEMU"),
    ("D", "H", "P4 到宽块，优化 QEMU"),
    ("C", "H", "P0 到宽块，优化 QEMU"),
    ("E", "F", "替换 QEMU，m4"),
    ("G", "H", "替换 QEMU，宽块"),
    ("A", "H", "从原报告起点到新联合端点"),
)

# Each tuple is official-before, official-after, optimized-before, optimized-after.
INTERACTIONS = {
    "P0-to-P4": ("A", "B", "C", "D"),
    "P4-to-m4": ("B", "E", "D", "F"),
    "m4-to-wide": ("E", "G", "F", "H"),
    "P4-to-wide": ("B", "G", "D", "H"),
    "P0-to-wide": ("A", "G", "C", "H"),
}


def orders():
    # Williams square for eight configurations. Each directed adjacent pair
    # occurs exactly once, and every pair has four occurrences in each order.
    names = tuple(ARMS)
    first = (0, 1, 7, 2, 6, 3, 5, 4)
    return ["".join(names[(position + block) % len(names)] for position in first)
            for block in range(len(names))]


def slots():
    yield from ({"tag": "gate-" + arm, "arm": arm, "gate": True} for arm in ARMS)
    for block, order in enumerate(orders()):
        for position, arm in enumerate(order):
            yield dict(tag=f"b{block}-p{position}-{arm}", arm=arm, block=block, position=position, gate=False)


def calibration_slots():
    for block in range(4):
        for arm in ("B", "D"):
            for position, role in enumerate(("AB", "BA", "BA", "AB")[block]):
                yield dict(tag=f"cal-{arm}-b{block}-p{position}", arm=arm, block=block, position=position,
                           gate=False, calibration_role=role)


def auxiliary_slots():
    for variant in ("baseline", "composite"):
        for kind in ("replay", "asum"):
            yield dict(tag=f"{variant}-{kind}", variant=variant, kind=kind)


def protocol(original, replay_slots):
    return dict(schema="competition-qemu-report-aligned-v3", arms=ARMS, boot=original["boot"],
                memory=original["memory"], handoff_ras=original["handoff_ras"], orders=orders(),
                slots=list(slots()), guest_metrics=list(GUEST_METRICS), host_metrics=list(HOST_METRICS),
                calibration_slots=list(calibration_slots()), auxiliary_slots=list(auxiliary_slots()),
                replay_slots=list(replay_slots), auxiliary_timeout_seconds=1200,
                workflows_per_gate=1, warmups_per_slot=1, formal_per_slot=3, slot_timeout_seconds=480,
                fusion_gate_timeout_seconds=FUSION_GATE_TIMEOUT, kernel_check_timeout_seconds=KERNEL_CHECK_TIMEOUT,
                guest_console_loglevel=1,
                grid=64, steps=100, precision="double", rhs=1, omp_cpus=[0, 1], blas_threads=1, vlenb=32,
                comparisons=[list(c) for c in COMPARISONS], interactions={k: list(v) for k, v in INTERACTIONS.items()},
                interval="10000 matched block bootstrap resamples, seed 20261029; both order-group medians reported",
                host_duration_scope="fresh QEMU start, SLOT_BEGIN, SLOT_END and process reap",
                host_affinity_policy="inherit host affinity as in the original report")
