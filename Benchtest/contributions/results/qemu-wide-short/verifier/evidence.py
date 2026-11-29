"""Reconstruct the short replay's evidence from the unedited guest console."""

from pathlib import Path, PurePosixPath
from statistics import median

from native_evidence import events, lines_checksum, need, one, read_json, sha, write_json


MODE = "jupiter-rv64-qemu-wide-short"
SCHEMA = "competition-qemu-wide-short-v1"
TIMES = ("wall_ns", "original_ns", "m8_ns", "two_m8_ns", "fallback_ns")


def check_slot(text, slot, protocol):
    root = PurePosixPath("/mnt/cost")
    expected_blas = root / protocol["blas"]
    expected_companion = root / slot["companion"]
    lines = text.splitlines()
    need([line for line in lines if line.startswith("REPLAY_EXIT=")] == ["REPLAY_EXIT=0"], "guest replay exited early")
    need([line for line in lines if line.startswith("FRONT_PILOT_P4 ")]
         == [f"FRONT_PILOT_P4 {expected_blas} {expected_blas}"], "unexpected P4 BLAS provider")
    need([line for line in lines if line.startswith("FRONT_UPDATE_PROVIDER ")]
         == [f"FRONT_UPDATE_PROVIDER {expected_companion}"], "unexpected fusion provider")
    rows = events(text, "FRONT_PILOT ")
    need([row["round"] for row in rows] == protocol["rounds"], "incomplete replay rounds")
    for row in rows:
        need(row["role"] == slot["role"] and row["calls"] == protocol["calls_per_round"]
             and row["hits"] == protocol["hits_per_round"][slot["variant"]]
             and row["checksum"] == protocol["output_checksum"], "unexpected replay role, calls, hits or checksum")
        need(all(type(row[key]) is int and row[key] > 0 for key in TIMES)
             and row["wall_ns"] == sum(row[key] for key in TIMES[1:]), "invalid replay timers")
    return rows


def observe(text, protocol, manifest):
    lines = text.replace("\r", "").splitlines()
    result = dict(capability=None, guards_passed=False, slots=[], status="PARTIAL")
    current = None
    try:
        need(lines.count("SLOT_BEGIN") == 1, "guest did not reach replay start")
        header = "\n".join(lines[:lines.index("SLOT_BEGIN")])
        need("GUEST_CONSOLE_LOGLEVEL=1" in header.splitlines(), "unexpected guest console log level")
        need("AUX_CPUS=0" in header.splitlines(), "unexpected replay CPU affinity")
        expected_hashes = {name: manifest["guest_files"][name] for name in protocol["guest_inputs"]}
        need(one(header, "REPLAY_HASHES ") == expected_hashes, "unexpected guest input bytes")
        capability = one(header, "S01_CAPABILITY ")
        need(capability["machine"] == "riscv64" and capability["vlenb"] == protocol["vlenb"],
             "unexpected guest RVV capability")
        result.update(capability=capability, guards_passed=True)

        markers = [(index, line) for index, line in enumerate(lines) if line.startswith(("REPLAY_BEGIN ", "REPLAY_END "))]
        last_index = lines.index("SLOT_BEGIN")
        for index, slot in enumerate(protocol["slots"]):
            current = slot["id"]
            pair = markers[2 * index:2 * index + 2]
            need([line for _, line in pair] == [f"REPLAY_BEGIN {current}", f"REPLAY_END {current}"],
                 "missing slot markers or unexpected order")
            begin, end = (offset for offset, _ in pair)
            need(last_index < begin < end, "slot not within replay")
            rounds = check_slot("\n".join(lines[begin + 1:end]), slot, protocol)
            result["slots"].append(dict(slot=slot, rounds=rounds))
            last_index = end
        current = None
        need(len(markers) == 2 * len(protocol["slots"]) and lines.count("SLOT_END") == 1
             and lines.count("CROSSLAYER_DONE=0") == 1
             and last_index < lines.index("SLOT_END") < lines.index("CROSSLAYER_DONE=0"), "missing clean replay exit")
        result["status"] = "COMPLETE"
    except (ValueError, KeyError, TypeError) as exc:
        result.update(reason=f"{current}: {exc}" if current else str(exc), failed_slot=current)
    return result


def summarize(observation, protocol):
    need(observation["status"] == "COMPLETE", "four complete pairs are required")
    total = observation["slots"]
    metrics = {}
    for key in TIMES:
        pairs = []
        for offset in range(0, len(total), 2):
            first, second = total[offset:offset + 2]
            arms = {}
            for entry in (first, second):
                arms[entry["slot"]["variant"]] = median(row[key] for row in entry["rounds"] if row["round"] >= 0)
            pairs.append(dict(pair=first["slot"]["pair"], first=first["slot"]["variant"],
                              m4_ns=arms["m4"], wide_ns=arms["wide"],
                              reduction_percent=100 * (1 - arms["wide"] / arms["m4"])))
        reductions = [pair["reduction_percent"] for pair in pairs]
        orders = {variant: median(pair["reduction_percent"] for pair in pairs if pair["first"] == variant)
                  for variant in ("m4", "wide")}
        metrics[key] = dict(pairs=pairs, paired_median_reduction_percent=median(reductions),
                            range_reduction_percent=[min(reductions), max(reductions)],
                            median_reduction_percent_by_first=orders,
                            improving_pairs=sum(value > 0 for value in reductions))
    return dict(schema=SCHEMA, scope=MODE, calls_per_round=protocol["calls_per_round"],
                shapes_by_window=protocol["shapes_by_window"], calls_by_window=protocol["calls_by_window"],
                hits_per_round=protocol["hits_per_round"], output_checksum=protocol["output_checksum"],
                pairs=len(total) // 2, formal_per_variant=len(total) * (len(protocol["rounds"]) - 1) // 2,
                metrics=metrics)


def jupiter_host(info):
    return (info["uname"][0] == "Linux" and info["uname"][-1] == "riscv64"
            and "Jupiter" in (info["model"] or "") and "spacemit,x60" in (info["cpuinfo"] or ""))


def check_launch(folder, protocol, manifest):
    run = read_json(folder / "instance.json")
    argv = run["argv"]
    loader = Path(argv[0])
    kit = loader.parents[2]
    qemu = kit / "qemu/composite/qemu-system-riscv64"
    need(run["qemu_sha256"] == manifest["files"]["qemu/composite/qemu-system-riscv64"], "unexpected QEMU executable identity")
    config = protocol["boot"]
    need(argv[:4] == [str(kit / "qemu/lib/ld-linux-riscv64-lp64d.so.1"), "--library-path", str(kit / "qemu/lib"), str(qemu)],
         "unexpected QEMU launch prefix")
    need(argv[4:] == [
        "-machine", config["machine"], "-accel", config["accel"], "-cpu", config["cpu"],
        "-smp", str(config["smp"]), "-m", protocol["memory"],
        "-bios", str(kit / "boot/fw_dynamic.bin"), "-kernel", str(kit / "boot/Image"),
        "-drive", f"file={run['rootfs']},format=raw,if=none,id=hd0,snapshot=on",
        "-device", "virtio-blk-device,drive=hd0",
        "-drive", f"file={kit / 'image/payload.ext4'},format=raw,if=none,id=payload,readonly=on",
        "-device", "virtio-blk-device,drive=payload", "-append", config["append"], "-nic", "none", "-nographic",
    ], "unexpected QEMU command")
    need((folder / "qemu-command.txt").read_text() == " ".join(argv) + "\n", "QEMU command log differs")


def audit(directory, expected_payload):
    manifest_path = directory / "manifest.json"
    need(sha(manifest_path) == expected_payload, "unexpected short replay payload")
    manifest = read_json(manifest_path)
    need(sha(directory / "protocol.json") == manifest["files"]["protocol.json"], "unexpected short replay protocol")
    protocol = read_json(directory / "protocol.json")
    status = read_json(directory / "status.json")
    need(protocol["schema"] == SCHEMA and status["mode"] == MODE and status["status"] in {"COMPLETE", "PARTIAL"},
         "unexpected result mode or state")
    guest = directory / "guest"
    console = guest / "console.log"
    instance = guest / "instance.json"
    if console.is_file():
        found = observe(console.read_text(encoding="utf-8", errors="replace"), protocol, manifest)
        need(found == read_json(directory / "observation.json"), "saved replay observations differ from the console")
        need(status["gates_done"] == int(found["guards_passed"]) and status["slots_done"] == len(found["slots"]),
             "saved replay coverage differs from the console")
        if instance.is_file():
            check_launch(guest, protocol, manifest)
    else:
        need(status["gates_done"] == status["slots_done"] == 0, "missing replay console")
    if status["status"] == "COMPLETE":
        need(console.is_file() and instance.is_file() and found["status"] == "COMPLETE", "incomplete replay")
        need(jupiter_host(read_json(directory / "host-before.json"))
             and jupiter_host(read_json(directory / "host-after.json")), "host is not the Jupiter X60")
        need(read_json(directory / "analysis.json") == summarize(found, protocol), "analysis differs from the console")
    else:
        need(status.get("reason"), "missing partial-run diagnostics")
    return status
