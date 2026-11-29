"""Check QEMU slot logs and settle matched eight-arm comparisons."""

import math
import random
import re
from statistics import median

from legacy.analysis import SEED, bootstrap_median, medmad
from native_evidence import (ASUM_CASES, BLAS, COMPANION, KERNEL_COUNTS, KERNEL_FIELDS, check_asum,
                             check_cblat, check_census, check_kernel, check_replay, check_workflow,
                             events, lines_checksum, need, one, paired, read_json, read_log, sha,
                             summarize as native_summarize, write_json)
from plan import PROFILES, local_slots
from qemu_plan import (ARMS, COMPARISONS, GUEST_METRICS, HOST_METRICS, INTERACTIONS, auxiliary_slots,
                       calibration_slots, protocol, slots)


PAYLOAD = "/mnt/cost/payload"
ALL_METRICS = GUEST_METRICS + HOST_METRICS
SCHEDULER_CONSOLE_LINE = re.compile(r"\[[ \t]*\d+\.\d{6}\] sched: DL replenish lagged too much$", re.M)


def segment(text, begin, end):
    expression = rf"^{re.escape(begin)}\n(.*?)^{re.escape(end)}$"
    matches = re.findall(expression, text, re.M | re.S)
    need(len(matches) == 1, f"missing or repeated console region {begin}")
    return matches[0]


def tag_value(text, key):
    values = [line[len(key) + 1:] for line in text.splitlines() if line.startswith(key + "=")]
    need(len(values) == 1, f"missing or repeated {key}")
    return values[0]


def kernel_observation(text, profile):
    exit_code = int(tag_value(text, "KERNEL_EXIT"))
    need(0 <= exit_code <= 255, "invalid kernel exit status")
    lines = text.splitlines()
    examples = [line for line in lines if line.startswith("FRONT_FAIL ")]
    if exit_code == 0:
        need(not examples, "a successful kernel check reported failures")
        result = check_kernel(text, profile, PAYLOAD)
        return dict(status="PASS", exit_code=exit_code, result=result, examples=examples)

    header = f"FRONT_UPDATE_PROVIDER {PAYLOAD}/{profile}/{COMPANION}"
    summaries = events(text, "FRONT_CHECK ")
    if exit_code == 1 and header in lines and len(summaries) == 1:
        result = summaries[0]
        need(result["vlenb"] == 32 and result["rounding_modes"] == 5 and result["failures"] > 0
             and tuple(result[key] for key in KERNEL_FIELDS) == KERNEL_COUNTS[profile],
             f"{profile}: inconsistent failed kernel summary")
        return dict(status="FAIL", exit_code=exit_code, result=result, examples=examples)
    return dict(status="INCOMPLETE", exit_code=exit_code, result=None, examples=examples)


def parse_slot(text, profile, gate, file_hashes, *, console_loglevel=None):
    text = SCHEDULER_CONSOLE_LINE.sub("", text.replace("\r", ""))
    if console_loglevel is not None:
        need(tag_value(text, "GUEST_CONSOLE_LOGLEVEL") == str(console_loglevel), "unexpected guest console log level")
    need(tag_value(text, "CROSSLAYER_DONE") == tag_value(text, "SLOT_EXIT") == "0", "guest slot failed")
    need(tag_value(text, "GUEST_PROFILE") == profile and tag_value(text, "GUEST_CPUS") == "2", "wrong guest profile or CPUs")
    selected = profile + "-count" if gate and profile in ("m4", "wide") else profile
    blas, runtime, _, companion = PROFILES[selected]
    expect = {"GUEST_OMP_SHA": f"payload/{runtime}/libomp.so", "GUEST_BLAS_SHA": f"payload/{blas}/{BLAS}"}
    if companion:
        expect["GUEST_COMPANION_SHA"] = f"payload/{companion}/{COMPANION}"
    for key, path in expect.items():
        need(tag_value(text, key) == file_hashes[path], f"guest file mismatch: {path}")

    extras = {}
    if gate:
        capability = one(text, "S01_CAPABILITY ")
        need(capability["machine"] == "riscv64" and capability["vlenb"] == 32, "guest RVV capability mismatch")
        extras["capability"] = capability
        if companion:
            extras["kernel"] = kernel_observation(segment(text, "KERNEL_BEGIN", "KERNEL_END"), profile)

    measured = segment(text, "SLOT_BEGIN", "SLOT_END")
    timer = events(measured, "TIMER_ROUND ")
    expected_rounds = [-1] if gate else [-1, 0, 1, 2]
    need([entry["round"] for entry in timer] == expected_rounds and "TIMER_EXIT=0" in measured.splitlines(), "wrong round coverage")
    rounds = []
    probe_field = None
    for entry in timer:
        index = entry["round"]
        cpu = entry["user_cpu_ns"] + entry["system_cpu_ns"]
        need(entry["reaped"] and entry["exit_code"] == 0 and entry["wall_ns"] > 0 and cpu > 0, "child timer or lifecycle failed")
        child = segment(measured, f"WORKFLOW_BEGIN_{index}", f"WORKFLOW_END_{index}")
        metrics, fields = check_workflow(child, PAYLOAD, selected)
        rounds.append({**entry, **metrics, "child_cpu_ns": cpu})
        if gate:
            probe_field = fields
            if companion:
                extras["census"] = check_census(child, selected)
    return rounds, extras, probe_field


def slot_value(rounds, host, gate):
    need(set(host) == set(HOST_METRICS) and all(math.isfinite(value) and value > 0 for value in host.values()), "host measurements missing")
    values = rounds if gate else [row for row in rounds if row["round"] >= 0]
    need(len(values) == (1 if gate else 3), "incomplete formal rounds")
    need(host["host_region_wall_ns"] >= max(row["wall_ns"] for row in rounds), "whole host slot is shorter than one guest workflow")
    return {**{key: median(row[key] for row in values) for key in GUEST_METRICS}, **host}


def host_value(marks):
    return dict(host_boot_wall_ns=int((marks["begin_wall"] - marks["start_wall"]) * 1e9),
                host_boot_cpu_ns=marks["begin_cpu"],
                host_region_wall_ns=int((marks["end_wall"] - marks["begin_wall"]) * 1e9),
                host_region_cpu_ns=marks["end_cpu"] - marks["begin_cpu"],
                host_slot_cpu_ns=marks["reaped_cpu"], host_rss_peak_kb=marks["rss_peak_kb"])


def parse_auxiliary(text, kind, *, console_loglevel=None):
    text = text.replace("\r", "")
    if f"AUX_KIND={kind}" not in text.splitlines():
        return dict(status="INCOMPLETE", commands={}, reason="guest did not start diagnostics")
    if console_loglevel is not None:
        need(tag_value(text, "GUEST_CONSOLE_LOGLEVEL") == str(console_loglevel), "unexpected guest console log level")
    need(tag_value(text, "AUX_CPUS") == "0", "diagnostic guest CPU affinity changed")
    replay = {slot["id"]: slot for slot in local_slots()} if kind == "replay" else {}
    names = list(replay) or [*(f"asum-{label}" for label in ASUM_CASES), "asum-cblas-S", "asum-cblas-D"]
    records = {}
    for name in names:
        if f"AUX_END_{name}" not in text.splitlines():
            records[name] = dict(status="INCOMPLETE")
            continue
        log = segment(text, f"AUX_BEGIN_{name}", f"AUX_END_{name}")
        rc = int(tag_value(log, "AUX_EXIT"))
        try:
            need(rc == 0, f"diagnostic exited {rc}")
            if kind == "replay":
                result = check_replay(log, replay[name], PAYLOAD)
            elif name.startswith("asum-cblas-"):
                result = check_cblat(log, name[-1])
            else:
                result = check_asum(log, name[len("asum-"):])
            records[name] = dict(status="PASS", exit_code=rc, result=result)
        except (ValueError, KeyError) as exc:
            records[name] = dict(status="FAIL", exit_code=rc, reason=str(exc))
    statuses = {row["status"] for row in records.values()}
    if "INCOMPLETE" in statuses or "CROSSLAYER_DONE=0" not in text.splitlines():
        return dict(status="INCOMPLETE", commands=records)
    if "FAIL" in statuses:
        return dict(status="FAIL", commands=records)
    result = dict(status="PASS", commands=records)
    if kind == "replay":
        try:
            result["comparisons"] = native_summarize([], [row for record in records.values() for row in record["result"]])["local"]
        except ValueError as exc:
            result.update(status="FAIL", reason=str(exc))
    return result


def effects_for(values, positions, base, changed):
    a, b = values[base], values[changed]
    bm, bmad = medmad(a)
    cm, cmad = medmad(b)
    effects = [100 * (1 - cand / orig) for orig, cand in zip(a, b)]
    orientations = {"baseline_first": [], "candidate_first": []}
    for block, effect in enumerate(effects):
        order = "baseline_first" if positions[base][block] < positions[changed][block] else "candidate_first"
        orientations[order].append(effect)
    need(all(len(values) == 4 for values in orientations.values()), "pair order is not balanced")
    lower, upper = bootstrap_median(effects)
    directions = {name: median(group) for name, group in orientations.items()}
    return dict(baseline_median=bm, baseline_mad=bmad, candidate_median=cm, candidate_mad=cmad,
                median_reduction_percent=100 * (1 - cm / bm), paired_median_reduction_percent=median(effects),
                paired_bootstrap_95_percent=[lower, upper], order_reduction_percent=directions,
                paired_blocks=8, formal_per_arm=24, block_reduction_percent=effects,
                gains_admitted=min(lower, *directions.values()) > 0,
                slowdown_supported=max(upper, *directions.values()) < 0)


def interaction(values, arms):
    a, b, c, d = (values[key] for key in arms)

    def estimate(samples):
        aa, bb, cc, dd = [median(column[idx] for idx in samples) for column in (a, b, c, d)]
        return (dd * aa) / (cc * bb)

    blocks = list(range(8))
    rng = random.Random(SEED)
    sampled = sorted(estimate(rng.choices(blocks, k=8)) for _ in range(10000))
    low, high = sampled[249], sampled[9749]
    verdict = "CROSSES_ONE"
    if high < 1 - 1e-9:
        verdict = "MORE_THAN_MULTIPLICATIVE_GAIN"
    elif low > 1 + 1e-9:
        verdict = "LESS_THAN_MULTIPLICATIVE_GAIN"
    return dict(arms=list(arms), ratio=estimate(blocks), paired_bootstrap_95_percent=[low, high],
                per_block=[d[i] * a[i] / (c[i] * b[i]) for i in blocks], verdict=verdict)


def summarize(cells, gates, calibrations, auxiliary):
    expected = list(slots())[len(ARMS):]
    need([r["slot"] for r in cells] == expected, "incomplete or reordered matched slots")
    checks = {row["slot"]["arm"]: row["gate_details"]["kernel"] for row in gates if "kernel" in row["gate_details"]}
    need(set(checks) == {"E", "F", "G", "H"}, "missing fusion kernel observations")
    outcomes = {record["status"] for record in checks.values()}
    kernel_status = "PASS"
    if "FAIL" in outcomes:
        kernel_status = "FAIL"
    elif "INCOMPLETE" in outcomes:
        kernel_status = "INCOMPLETE"
    correctness = dict(thermal="PASS", fusion_kernel=kernel_status, kernel_by_arm=checks)
    by_arm = {arm: [r for r in cells if r["slot"]["arm"] == arm] for arm in ARMS}
    positions = {arm: [r["slot"]["position"] for r in arm_cells] for arm, arm_cells in by_arm.items()}
    comparisons = {f"{a}->{b}": {"purpose": title, "metrics": {}} for a,b,title in COMPARISONS}
    interactions = {key: {} for key in INTERACTIONS}
    arm_results = {}
    for metric in ALL_METRICS:
        values = {arm: [row["value"][metric] for row in arm_cells] for arm, arm_cells in by_arm.items()}
        arm_results[metric] = {key: dict(median=medmad(items)[0], mad=medmad(items)[1], slot_values=items)
                               for key,items in values.items()}
        for a,b,_ in COMPARISONS:
            comparisons[f"{a}->{b}"]["metrics"][metric] = effects_for(values, positions, a, b)
        for key, arms in INTERACTIONS.items():
            interactions[key][metric] = interaction(values, arms)
    need([row["slot"] for row in calibrations] == list(calibration_slots()), "incomplete P4 calibrations")
    calibration_results = {}
    for arm in ("B", "D"):
        matched = [dict(row, **slot["slot"], profile=slot["slot"]["calibration_role"])
                   for slot in calibrations if slot["slot"]["arm"] == arm for row in slot["rounds"]]
        calibration_results[arm] = {metric: paired(matched, "A", "B", metric, 4) for metric in GUEST_METRICS}
    rounds = [result for slot in gates + cells + calibrations for result in slot["rounds"]]
    coverage = dict(workflows=len(rounds), steps=100 * len(rounds),
                    final_field_points=sum(row["field_points"] for row in rounds),
                    max_error=max(row["max_error"] for row in rounds), max_residual=max(row["max_residual"] for row in rounds))
    return dict(correctness=correctness, coverage=coverage, arm_results=arm_results, comparisons=comparisons,
                interactions=interactions, same_p4=calibration_results, auxiliary=auxiliary)


def gates_summary(gates, fields):
    ref = fields["A"]
    return {entry["slot"]["arm"]: {
                **entry["gate_details"],
                "field_points": len(fields[entry["slot"]["arm"]]),
                "exact_printed_fields_to_A": fields[entry["slot"]["arm"]] == ref,
                "max_final_difference_to_A": max(abs(float(value) - float(ref[key]))
                                                for key, value in fields[entry["slot"]["arm"]].items()),
            } for entry in gates}


def comparison_table(analysis, metrics, headers):
    lines = ["| 对照 | " + " | ".join(headers) + " |", "|---|" + "---:|" * len(metrics)]
    for pair, record in analysis["comparisons"].items():
        columns = []
        for metric in metrics:
            result = record["metrics"][metric]
            low, high = result["paired_bootstrap_95_percent"]
            columns.append(f"{result['median_reduction_percent']:.2f}% / {result['paired_median_reduction_percent']:.2f}% [{low:.2f}, {high:.2f}]")
        lines.append(f"| {pair.replace('->', ' → ')} {record['purpose']} | " + " | ".join(columns) + " |")
    return lines


def render_report(analysis):
    correctness = analysis["correctness"]
    coverage = analysis["coverage"]
    lines = ["# Jupiter 上的 QEMU 八组综合结果", "",
             "## 正确性", "",
             f"通过热传导数值与生命周期检查的流程有 {coverage['workflows']} 个，"
             f"覆盖 {coverage['steps']} 步与 {coverage['final_field_points']} 个最终场点。"
             f"最大离散误差为 {coverage['max_error']:.3g}，最大残差为 {coverage['max_residual']:.3g}。"
             f"融合内核五种舍入检查 {correctness['fusion_kernel']}。", "",
             "| 组 | 内核检查 | 完成用例 | 失败数 | 退出码 |", "|---|---|---:|---:|---:|"]
    for arm, check in correctness["kernel_by_arm"].items():
        result = check["result"]
        cases = result["accepted"] + result["declined"] + result["invalid_controls"] if result else "—"
        failures = result["failures"] if result else "—"
        lines.append(f"| {arm} | {check['status']} | {cases} | {failures} | {check['exit_code']} |")
    if correctness["fusion_kernel"] != "PASS":
        lines.extend(["", "下表的性能结果仅适用于本批次通过数值检查的热传导负载。"
                      "内核检查的失败样例和控制台见 `gates.json` 与 `slots/`。"])
    lines.extend(["", "## 业务指标", "",
                  "两张表均给出组中位数比值降幅及配对中位降幅。方括号是配对 95% 重抽样区间。", ""])
    lines.extend(comparison_table(analysis, GUEST_METRICS, ("完整墙钟", "KSP", "99 次复用", "子进程 CPU")))
    lines.extend(["", "## 宿主计量", ""])
    lines.extend(comparison_table(analysis, HOST_METRICS, ("启动墙钟", "启动 CPU", "执行区间墙钟", "执行区间 CPU", "QEMU 全进程 CPU", "峰值 RSS")))
    lines.extend(["", "## 与原生补测对齐的子项", "",
                  "| QEMU 客体内对照 | 状态或配对墙钟降幅 |", "|---|---:|"])
    for arm, metrics in analysis["same_p4"].items():
        lines.append(f"| {arm} 组 P4 同库校准（4 对） | {paired_display(metrics['wall_ns'])} |")
    for tag, summary in analysis["auxiliary"].items():
        lines.append(f"| {tag} | {summary['status']} |")
        if "comparisons" in summary:
            comparisons = summary["comparisons"]
            for key, label in (("m4_vs_p4_public", "P4 公共接口到 m4"), ("m4_vs_p4_direct", "P4 直接双内核到 m4"),
                               ("wide_vs_m4", "m4 到宽块"), ("wide_same_m4", "m4 同库校准")):
                metric = comparisons[key]
                lines.append(f"| {tag} · {label} | {paired_display(metric.get('wall_ns', metric))} |")
        if tag.endswith("-asum") and summary["status"] == "PASS":
            named = summary["commands"]
            cases = sum(named[f"asum-{label}"]["result"]["calls"] for label in ASUM_CASES)
            passes = sum(len(named[f"asum-cblas-{p}"]["result"]) for p in ("S", "D"))
            lines.append(f"| {tag} · 预期缺陷与修复验证 | {cases} 次接口调用，{passes} 个 CBLAS 子程序通过 |")
    lines.extend(["", "逐槽原值、五组交互比、形状分层与 ASUM 各角色计数见 `analysis.json`。"])
    return "\n".join(lines) + "\n"


def paired_display(metric):
    low, high = metric["paired_bootstrap_95_percent"]
    return f"{metric['paired_median_reduction_percent']:.2f}% [{low:.2f}, {high:.2f}]"


def check_qemu_record(folder, manifest, recorded, variant):
    expected = manifest["files"][f"qemu/{variant}/qemu-system-riscv64"]
    need(recorded["qemu_sha256"] == expected, "wrong QEMU executable digest")
    command = read_log(folder / "qemu-command.txt").strip()
    need(command == " ".join(recorded["argv"]) and f"/qemu/{variant}/qemu-system-riscv64" in command,
         "QEMU command changed")


def audit(directory, expected_payload):
    manifest = read_json(directory / "manifest.json")
    need(sha(directory / "manifest.json") == expected_payload, "returned run uses a different kit manifest")
    plan = read_json(directory / "protocol.json")
    need(sha(directory / "protocol.json") == manifest["files"]["protocol.json"], "result protocol differs from sealed input")
    need(plan == protocol(plan, local_slots()), "unexpected slot plan")
    status = read_json(directory / "status.json")
    need(status["mode"] == "jupiter-rv64-qemu-host", "wrong execution mode")
    if status["status"] != "COMPLETE":
        return status
    gates, cells, calibrations, fields = [], [], [], {}
    for slot in (*slots(), *calibration_slots()):
        folder = directory / "slots" / slot["tag"]
        recorded = read_json(folder / "slot.json")
        arm = ARMS[slot["arm"]]
        need(recorded["slot"] == slot and recorded["variant"] == arm["qemu"], "slot identity mismatch")
        check_qemu_record(folder, manifest, recorded, arm["qemu"])
        rounds, extras, field = parse_slot(read_log(folder / "console.log"), arm["profile"], slot["gate"],
                                           manifest["guest_files"], console_loglevel=plan["guest_console_loglevel"])
        need(rounds == recorded["rounds"] and extras == recorded["gate_details"], "console and slot results differ")
        need(slot_value(rounds, host_value(recorded["host_markers"]), slot["gate"]) == recorded["value"], "slot estimate differs")
        if slot["gate"]:
            gates.append(recorded)
            fields[slot["arm"]] = field
        elif "calibration_role" in slot:
            calibrations.append(recorded)
        else:
            cells.append(recorded)
    need(status["gates_done"] == len(gates) == 8 and status["slots_done"] == len(cells) == 64, "returned coverage differs")
    need(read_json(directory / "gates.json") == gates_summary(gates, fields), "functional gates do not replay")
    need(status["calibrations_done"] == len(calibrations) == 16, "returned P4 calibration coverage differs")
    auxiliary = {}
    for slot in auxiliary_slots():
        folder = directory / "auxiliary" / slot["tag"]
        recorded = read_json(folder / "instance.json")
        need(recorded["slot"] == slot, "diagnostic slot identity mismatch")
        check_qemu_record(folder, manifest, recorded, slot["variant"])
        observation = parse_auxiliary(read_log(folder / "console.log"), slot["kind"],
                                      console_loglevel=plan["guest_console_loglevel"])
        need(observation == recorded["observation"], "diagnostic console and saved observations differ")
        auxiliary[slot["tag"]] = observation
    need(status["auxiliary_done"] == len(auxiliary) == 4
         and status["auxiliary"] == {tag: result["status"] for tag, result in auxiliary.items()},
         "diagnostic verdicts do not replay")
    analyses = summarize(cells, gates, calibrations, auxiliary)
    need(status["fusion_kernel"] == analyses["correctness"]["fusion_kernel"], "kernel status does not replay")
    need(all(status[key] == value for key, value in analyses["coverage"].items()), "coverage does not replay")
    need(read_json(directory / "analysis.json") == analyses
         and read_log(directory / "report.md") == render_report(analyses), "paired analysis does not replay")
    return status
