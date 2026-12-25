"""Recompute paired heat-solve timings from the Jupiter runs."""
from collections import defaultdict
import csv
import math
from pathlib import Path
import random
from statistics import median

DATA = Path(__file__).resolve().parent / "data/performance/native-stack"
METRICS = {
    "完整进程": "wall_ns", "KSP 建立与求解": "ksp_ns", "99 次复用求解": "reuse_ns",
    "子进程累计 CPU 时间": "child_cpu_ns", "分解": "factor_ns", "首次求解": "first_ns",
}
BLOCKS = range(24)


def read_runs():
    slots = defaultdict(list)
    fields = set()
    with (DATA / "runs.csv").open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if int(row["field_points"]) != 4096 or len(row["field_sha256"]) != 64:
                raise ValueError("Incomplete temperature field")
            fields.add(row["field_sha256"])
            for name in METRICS.values():
                row[name] = float(row[name])
                if not math.isfinite(row[name]) or row[name] <= 0:
                    raise ValueError(f"Invalid timer {name}")
            slots[int(row["block"]), row["profile"]].append(row)
    profiles = {p for _, p in slots}
    if len(fields) != 1 or len(profiles) != 8 or len(slots) != 8 * len(BLOCKS):
        raise ValueError("Unexpected profiles, blocks or final fields")
    for block in BLOCKS:
        positions = set()
        for profile in profiles:
            rows = slots[block, profile]
            if [int(r["round"]) for r in rows] != [-1, 0, 1, 2]:
                raise ValueError(f"Incomplete slot {block}, {profile}")
            position, = {int(r["position"]) for r in rows}
            positions.add(position)
        if positions != set(range(8)):
            raise ValueError(f"Invalid run order in block {block}")
    return slots


def compare(slots, left, right, metric, draws):
    samples = [[], []]
    orders = [[], []]
    for block in BLOCKS:
        rows = (slots[block, left], slots[block, right])
        times = [[r[metric] for r in group[1:]] for group in rows]
        for pool, group in zip(samples, times):
            pool.extend(group)
        first, second = map(median, times)
        order = int(rows[0][0]["position"]) > int(rows[1][0]["position"])
        orders[order].append(100 * (1 - second / first))
    if any(len(group) != 12 for group in orders):
        raise ValueError(f"Unbalanced order for {left} and {right}")
    values = orders[0] + orders[1]
    boot = sorted(median([values[i] for i in draw]) for draw in draws)
    low, high = boot[249], boot[9749]
    a, b = map(median, orders)
    direction = "未分辨"
    if min(low, a, b) > 0:
        direction = "改善"
    elif max(high, a, b) < 0:
        direction = "退化"
    stats = [*(median(pool) / 1e6 for pool in samples), median(values), low, high]
    return [*(f"{n:.4f}" for n in stats), str(sum(x > 0 for x in values)), "24", direction]


def verify():
    slots = read_runs()
    rng = random.Random(20261029)
    draws = [rng.choices(range(12), k=12) + rng.choices(range(12, 24), k=12)
             for _ in range(10000)]
    pairs = defaultdict(set)
    with (DATA / "comparisons.csv").open(encoding="utf-8-sig", newline="") as stream:
        table = csv.reader(stream)
        next(table)
        for left, right, label, *expected in table:
            seen = pairs[left, right]
            actual = compare(slots, left, right, METRICS[label], draws)
            if label in seen or actual != expected:
                raise ValueError(f"{left} / {right} / {label}: {actual} != {expected}")
            seen.add(label)
            if label == "完整进程":
                print(f"{left} → {right}  {actual[0]} → {actual[1]} ms  {actual[2]}%")
    if len(pairs) != 17 or any(labels != METRICS.keys() for labels in pairs.values()):
        raise ValueError("Incomplete comparison table")
    print("Verified native-stack: 24 blocks, 576 measured runs, 102 comparisons, 1 field digest")


if __name__ == "__main__":
    verify()
