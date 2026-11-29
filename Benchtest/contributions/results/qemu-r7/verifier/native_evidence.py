"""Parse the frozen workload's native output and compute paired comparisons."""

import hashlib
import json
import math
import random
import re
from collections import defaultdict
from pathlib import Path, PurePosixPath
from statistics import median

from plan import COMPARISONS, METRICS, PROFILES, WARMUP_AND_FORMAL, local_slots, protocol, thermal_slots


COMPANION = "libopenblas-front-update.so.1"
STRUMPACK = "libstrumpack.so.8.0"
BLAS = "libopenblas.so.0"
LIMIT = 1e-10
GAIN = 1 / (1 + 0.001 * 8 * 65 ** 2 * math.sin(math.pi / 130) ** 2)
SINES = [math.sin(math.pi * (i + 1) / 65) for i in range(64)]
KERNEL_FIELDS = ("accepted", "declined", "invalid_controls", "extreme_cases")
KERNEL_COUNTS = {"m4": (1515, 480, 8, 75), "wide": (3930, 180, 9, 200)}
ASUM_CASES = {
    "before": (1872, 80), "after": (1872, 0), "production-before": (936, 40),
    "production-after": (936, 0), "scalar": (936, 0),
}


def need(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    path = Path(path)
    pending = path.with_name(path.name + ".part")
    pending.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    pending.replace(path)


def sha(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def lines_checksum(directory, names):
    return "".join(f"{sha(directory / name)}  {name}\n" for name in sorted(names))


def read_log(path):
    return Path(path).read_text(encoding="utf-8")


def events(text, prefix):
    return [json.loads(line[len(prefix):]) for line in text.splitlines() if line.startswith(prefix)]


def one(text, prefix):
    found = events(text, prefix)
    need(len(found) == 1, f"expected one {prefix.strip()}, received {len(found)}")
    return found[0]


def model_error(value):
    return math.isfinite(value) and 0 <= value < LIMIT


def indexed(records, key):
    mapping = {row[key]: row for row in records}
    need(len(records) == len(mapping), f"duplicate log key {key}")
    return mapping


def check_workflow(text, root, profile):
    root = PurePosixPath(str(root))
    blas, runtime, consumer, companion = PROFILES[profile]
    blas_path = str(root / blas / BLAS)
    omp_path = str(root / runtime / "libomp.so")
    consumer_path = str(root / consumer / STRUMPACK)
    companions = [line for line in text.splitlines() if line.startswith("FRONT_UPDATE_PROVIDER ")]
    chosen = [f"FRONT_UPDATE_PROVIDER {root / companion / COMPANION}"] if companion else []
    need(companions == chosen, f"{profile}: wrong fusion companion {companions}")

    providers = indexed(events(text, "HOTSPOT_PROVIDER "), "symbol")
    for symbol, path in {"dgemv_": blas_path, "dgemv_n": blas_path, "__kmpc_omp_task": omp_path,
                         "STRUMPACK_solve": consumer_path, "KSPSolve": str(root / "libpetsc.so.3.26")}.items():
        need(providers[symbol]["path"] == path, f"{profile}: unexpected {symbol} provider")
    kits = indexed(events(text, "TRSV_IDENTITY "), "symbol")
    need(set(kits) == {"dtrsv_NLU", "dtrsv_NUN", "daxpy_k"}
         and all(row["provider"] == blas_path for row in kits.values()), f"{profile}: wrong BLAS kernel provider")

    environment = one(text, "PETSC_HEAT_ENV ")
    need(environment["team"] == 2 and environment["cpus"] == [0, 1] and environment["vlenb"] == 32
         and environment["builtin_lu"] is False, f"{profile}: worker placement, solver or VLEN mismatch")
    metadata = one(text, "HOTSPOT_META ")
    need(not metadata["shapes"] and not metadata["per_call_timers"] and not metadata["overflow"],
         f"{profile}: unexpected instrumentation")
    counters = ("FRONT_ATTEMPTS ", "FRONT_SHAPE ", "FRONT_WIDTH_PATH ")
    if not profile.endswith("-count"):
        need(not any(line.startswith(counters) for line in text.splitlines()), f"{profile}: counted companion in timed path")

    result = one(text, "PETSC_HEAT_RESULT ")
    life = ("grid", "steps", "setups", "applies", "destroys")
    need([result[key] for key in life] == [64, 100, 1, 100, 1] and result["operator_unchanged"]
         and "PETSC_HEAT_EXIT=0" in text.splitlines(), f"{profile}: incomplete heat workflow")
    need(model_error(result["max_discrete_error"]) and model_error(result["max_residual"]),
         f"{profile}: residual or analytical error")
    step_rows = events(text, "PETSC_HEAT_STEP ")
    need([row["step"] for row in step_rows] == list(range(1, 101)), f"{profile}: missing or repeated step")
    for step, row in enumerate(step_rows, 1):
        need(abs(row["time"] - 0.001 * step) < 1e-12
             and abs(row["energy"] - 0.25 * GAIN ** (2 * step)) < LIMIT
             and model_error(row["discrete_relative_error"]) and model_error(row["relative_residual"]),
             f"{profile}: invalid step {step}")

    fields = {}
    for line in text.splitlines():
        if line.startswith("PETSC_HEAT_FIELD "):
            _, row, col, value = line.split()
            y, x = int(row), int(col)
            need(0 <= x < 64 and 0 <= y < 64 and (y, x) not in fields, f"{profile}: invalid field coordinate")
            expected = GAIN ** 100 * SINES[y] * SINES[x]
            need(abs(float(value) - expected) < LIMIT, f"{profile}: analytical field mismatch at {y},{x}")
            fields[y, x] = value
    need(len(fields) == 4096, f"{profile}: incomplete final field")
    ksp = one(text, "HOTSPOT_KSP ")
    stages = indexed(events(text, "HOTSPOT_STAGE "), "phase")
    need([stages[index]["calls"] for index in (2, 3, 4)] == [1, 1, 99]
         and ksp["setup_calls"] == 1 and ksp["solve_calls"] == 100, f"{profile}: wrong solver call counts")
    timings = dict(ksp_ns=(ksp["setup_wall"] + ksp["solve_wall"]) * 1e9,
                   reuse_ns=stages[4]["wall"] * 1e9)
    need(all(math.isfinite(value) and value > 0 for value in timings.values()), f"{profile}: invalid solver timer")
    return {**timings, "max_error": result["max_discrete_error"], "max_residual": result["max_residual"],
            "field_points": 4096, "blas_provider": blas_path, "omp_provider": omp_path,
            "strumpack_provider": consumer_path}, fields


def check_census(text, profile):
    attempts, = (int(value) for value in re.findall(r"^FRONT_ATTEMPTS (\d+)$", text, re.M))
    if profile == "m4-count":
        seen = [(int(n), int(m), int(count)) for n, m, count in
                re.findall(r"^FRONT_SHAPE (\d+) (\d+) (\d+)$", text, re.M)]
        need(bool(seen) and len({(n, m) for n, m, _ in seen}) == len(seen)
             and all(1 <= n <= 64 and 1 <= m <= 16 and count > 0 for n, m, count in seen), "m4 shape census")
        counts = {"m4": sum(row[2] for row in seen)}
    else:
        seen = [(int(code), int(count)) for code, count in re.findall(r"^FRONT_WIDTH_PATH (\d+) (\d+)$", text, re.M)]
        need(len(seen) == 3 and set(dict(seen)) == {0, 1, 2} and all(count > 0 for _, count in seen), "wide shape census")
        counts = {name: dict(seen)[index] for index, name in enumerate(("m4", "m8", "two_m8"))}
    hits = sum(counts.values())
    need(0 < hits <= attempts, "invalid fusion counts")
    return dict(attempts=attempts, hits=hits, misses=attempts - hits, paths=counts,
                hit_percent=100 * hits / attempts, detail=[list(row) for row in seen])


def check_kernel(text, profile, payload):
    header = f"FRONT_UPDATE_PROVIDER {PurePosixPath(str(payload)) / profile / COMPANION}"
    need(header in text.splitlines(), f"{profile}: kernel test loaded an unexpected library")
    record = one(text, "FRONT_CHECK ")
    need(record["vlenb"] == 32 and record["rounding_modes"] == 5 and record["failures"] == 0
         and tuple(record[key] for key in KERNEL_FIELDS) == KERNEL_COUNTS[profile], f"{profile}: incorrect native kernel result")
    return record


def check_cell(directory, slot, payload):
    timer = read_log(directory / f"{slot['id']}.timer.log")
    rounds = events(timer, "TIMER_ROUND ")
    need([row["round"] for row in rounds] == list(WARMUP_AND_FORMAL)
         and "TIMER_EXIT=0" in timer.splitlines(), f"{slot['id']}: incomplete timer rounds")
    output = []
    for observation in rounds:
        need(observation["exit_code"] == 0 and observation["reaped"] and observation["wall_ns"] > 0,
             f"{slot['id']}: child exit/reap or timing")
        raw = read_log(directory / f"{slot['id']}.{observation['round']}.log")
        timings, _ = check_workflow(raw, payload, slot["profile"])
        cpu_time = observation["user_cpu_ns"] + observation["system_cpu_ns"]
        need(cpu_time > 0, f"{slot['id']}: missing child CPU time")
        output.append({**slot, **observation, **timings, "child_cpu_ns": cpu_time})
    return output


def check_replay(text, slot, payload):
    role, family = slot["role"], slot["family"]
    root = PurePosixPath(str(payload))
    blas = root / "blas/p4" / BLAS
    need(f"FRONT_PILOT_P4 {blas} {blas}" in text.splitlines(), f"{slot['id']}: replay BLAS provider")
    companions = [line for line in text.splitlines() if line.startswith("FRONT_UPDATE_PROVIDER ")]
    if family == "wide" or role == "C":
        chosen = "wide" if family == "wide" and role == "C" else "m4"
        need(companions == [f"FRONT_UPDATE_PROVIDER {root / chosen / COMPANION}"], f"{slot['id']}: replay fusion provider")
    else:
        need(not companions, f"{slot['id']}: unexpected fusion provider")
    observed = events(text, "FRONT_PILOT ")
    need([row["round"] for row in observed] == list(WARMUP_AND_FORMAL), f"{slot['id']}: incomplete replay rounds")
    for row in observed:
        calls = 257600 if family == "m4" else 347600
        need(row["role"] == role and row["calls"] == calls and row["wall_ns"] > 0
             and re.fullmatch(r"[0-9a-f]{16}", row["checksum"]), f"{slot['id']}: replay input, timer or checksum")
        if family == "wide":
            expected_hits = 257600 if role == "B" else 346000
            windows = ("original_ns", "m8_ns", "two_m8_ns", "fallback_ns")
            need(row["hits"] == expected_hits and all(row[key] > 0 for key in windows)
                 and row["wall_ns"] == sum(row[key] for key in windows), f"{slot['id']}: replay hits/window timing")
    return [{**slot, **row} for row in observed]


def check_asum(text, label):
    pattern = (rf"^SUMMARY,{label},cases=(\d+),failures=(\d+),sparse_failures=(\d+),"
               r"mutations=(\d+),maxrss_kib=(\d+)$")
    matches = re.findall(pattern, text, re.M)
    need(len(matches) == 1, f"ASUM {label}: sparse-map suite did not complete")
    count, failures, sparse, mutations, rss = map(int, matches[0])
    need((count, failures) == ASUM_CASES[label] and failures == sparse and mutations == 0, f"ASUM {label}: mismatched result")
    return dict(calls=count, failures=failures, sparse_failures=sparse, input_mutations=mutations, max_rss_kib=rss)


def check_cblat(text, precision):
    names = [f"{precision}{name}" for name in ("DOT", "AXPY", "ROTG", "ROT", "COPY", "SWAP", "NRM2", "ASUM", "SCAL")]
    names += [f"I{precision}AMAX", f"{precision}ROTM"]
    matches = re.findall(r"Test of subprogram number\s+(\d+)\s+CBLAS_([A-Z0-9]+).*?-----\s+PASS\s+-----", text, re.S)
    need(matches == [(str(number), name) for number, name in enumerate(names, 1)]
         and not re.search(r"\b(?:FAIL|FAILED)\b", text), f"CBLAS {precision}: expected eleven named passes")
    return [name for _, name in matches]


def paired(rows, base, candidate, metric, expected_blocks, label="profile"):
    groups = defaultdict(lambda: defaultdict(list))
    arm_samples = defaultdict(list)
    for row in rows:
        if row["round"] >= 0 and row[label] in (base, candidate):
            groups[row["block"]][row[label]].append(row)
            arm_samples[row[label]].append(row[metric])
    need(len(groups) == expected_blocks, f"wrong block count for {base}/{candidate}")
    effects, orders = [], {"baseline_first": [], "candidate_first": []}
    for _, block in sorted(groups.items()):
        b, c = block[base], block[candidate]
        need([row["round"] for row in b] == [0, 1, 2] == [row["round"] for row in c], "incomplete formal slot")
        point = 100 * (1 - median(row[metric] for row in c) / median(row[metric] for row in b))
        effects.append(point)
        order = "baseline_first" if b[0]["position"] < c[0]["position"] else "candidate_first"
        orders[order].append(point)
    need(all(len(group) == expected_blocks // 2 for group in orders.values()), "unbalanced pair order")
    rng = random.Random(20261029)
    resampled = sorted(median(rng.choices(effects, k=len(effects))) for _ in range(10000))
    lower, upper = resampled[249], resampled[9749]
    order_effects = {key: median(group) for key, group in orders.items()}
    stability = {key: dict(median_ns=median(values),
                           mad_ns=median(abs(sample - median(values)) for sample in values))
                 for key, values in arm_samples.items()}
    return dict(independent_blocks=expected_blocks, formal_per_arm=3 * expected_blocks,
                paired_median_reduction_percent=median(effects), paired_bootstrap_95_percent=[lower, upper],
                order_reduction_percent=order_effects, gains_admitted=min(lower, *order_effects.values()) > 0,
                slowdown_supported=max(upper, *order_effects.values()) < 0,
                block_reduction_percent=effects, arms=stability)


def calibration_rows(rows, label):
    return [{**row, label: row["arm"], "block": row["slot"] // 2, "position": row["slot"] % 2}
            for row in rows if "arm" in row]


def summarize(thermal_rows, replay_rows):
    report = {"thermal": {}, "same_p4": {}, "local": {}}
    if thermal_rows:
        compare = [row for row in thermal_rows if "block" in row]
        repeat = calibration_rows(thermal_rows, "profile")
        for metric in METRICS:
            report["same_p4"][metric] = paired(repeat, "A", "B", metric, 8)
        for before, after in COMPARISONS:
            report["thermal"][f"{before}->{after}"] = {metric: paired(compare, before, after, metric, 16)
                                                        for metric in METRICS}
    if replay_rows:
        for family in ("m4", "wide"):
            samples = [row for row in replay_rows if row["family"] == family and "block" in row]
            need(len({row["checksum"] for row in samples}) == 1, f"local {family}: divergent output checksum")
            if family == "m4":
                report["local"]["m4_vs_p4_public"] = paired(samples, "B", "C", "wall_ns", 6, "role")
                report["local"]["m4_vs_p4_direct"] = paired(samples, "E", "C", "wall_ns", 6, "role")
            else:
                windows = ("wall_ns", "original_ns", "m8_ns", "two_m8_ns", "fallback_ns")
                report["local"]["wide_vs_m4"] = {key: paired(samples, "B", "C", key, 4, "role") for key in windows}
                controls = calibration_rows([row for row in replay_rows if row["family"] == family], "role")
                report["local"]["wide_same_m4"] = {key: paired(controls, "A", "B", key, 4, "role") for key in windows}
    return report


def audit(directory, expected_payload):
    recorded = read_json(directory / "identity.json")
    payload = recorded["payload_root"]
    need(recorded["payload_sha256"] == expected_payload, "result used a different board payload")
    need(read_json(directory / "protocol.json") == protocol(), "returned protocol differs from the frozen plan")
    status = read_json(directory / "status.json")
    logs = directory / "logs"
    thermal = audit_thermal(directory, payload) if status["thermal"] == "PASS" else []
    local = []
    if status["local"] == "PASS":
        local = [row for slot in local_slots() for row in check_replay(read_log(logs / f"{slot['id']}.log"), slot, payload)]
        need(read_json(directory / "local-rounds.json") == local, "recorded replay rounds do not replay")
    if status["asum"] == "PASS":
        checks = {label: check_asum(read_log(logs / f"asum-{label}.log"), label) for label in ASUM_CASES}
        checks["official"] = {p: check_cblat(read_log(logs / f"asum-cblas-{p}.log"), p) for p in ("S", "D")}
        need(read_json(directory / "asum.json") == checks, "recorded ASUM checks do not replay")
    if thermal or local:
        need(read_json(directory / "analysis.json") == summarize(thermal, local), "recorded comparisons do not replay")
    return status


def audit_thermal(directory, payload):
    logs = directory / "logs"
    capabilities = one(read_log(logs / "capability.log"), "S01_CAPABILITY ")
    need(capabilities["machine"] == "riscv64" and capabilities["vlenb"] == 32
         and read_json(directory / "capability.json") == capabilities, "board capability record differs")
    kernel = {profile: check_kernel(read_log(logs / f"kernel-{profile}.log"), profile, payload)
              for profile in ("m4", "wide")}
    gates, reference = {}, None
    for profile in PROFILES:
        text = read_log(logs / f"gate-{profile}.-1.log")
        summary, fields = check_workflow(text, payload, profile)
        if reference is None:
            reference = fields
        summary["max_delta_to_p0"] = max(abs(float(value) - float(reference[key])) for key, value in fields.items())
        summary["exact_printed_field_match"] = fields == reference
        if profile.endswith("-count"):
            summary["census"] = check_census(text, profile)
        gates[profile] = summary
    need(read_json(directory / "kernels.json") == kernel and read_json(directory / "preflight.json") == gates,
         "recorded native preflight does not replay")
    thermal = [row for slot in thermal_slots() for row in check_cell(logs, slot, payload)]
    need(read_json(directory / "thermal-rounds.json") == thermal, "recorded thermal rounds do not replay")
    return thermal
