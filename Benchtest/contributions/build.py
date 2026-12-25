#!/usr/bin/env python3
"""Build the RVV contribution checks and, optionally, stage the STRUMPACK caller."""

import argparse
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import subprocess


BENCH = Path(__file__).resolve().parent
SOURCE = BENCH.parents[1] / "源码与构建脚本"
FRONT = SOURCE / "contributions/front"
SONAME = "libopenblas-front-update.so.1"


def build(out, clang, gcc, cross):
    target = (["--target=riscv64-linux-gnu", "--gcc-toolchain=/usr", "--sysroot=/",
               "-isystem", "/usr/riscv64-linux-gnu/include"] if cross else [])
    common = ["-O2", "-std=gnu11", "-Wall", "-Wextra", "-Werror"]
    target += ["-march=rv64gcv_zvl256b", "-mabi=lp64d"]
    for name, sources, flags in (
            ("m4", ["front-update.c"], []),
            ("wide", ["front-refined.c"], []),
            ("small", ["front-refined.c", "backward-small.c"], ["-DSTORE_INTERMEDIATE"]),
            ("expanded", ["front-refined.c", "backward.c"], ["-DKEEP_SMALL"]),
            ("small-vector", ["front-refined.c", "backward.c"], ["-DSMALL_ONLY"]),
            ("both", ["front-refined.c", "backward.c"], [])):
        target_dir = out / name
        target_dir.mkdir()
        subprocess.run([*clang, *target, *common, *flags,
                        "-fPIC", "-shared", "-fvisibility=hidden", "-Wl,-z,defs",
                        f"-Wl,-soname,{SONAME}", *(str(FRONT / src) for src in sources), "-ldl",
                        "-o", str(target_dir / SONAME)], check=True)
    tests = BENCH / "tests"
    shapes = json.loads((tests / "shapes.json").read_text(encoding="utf-8"))["seen"]
    with (out / "shapes.h").open("w", encoding="ascii") as header:
        for row in shapes:
            header.write("{%d,%d,%d},\n" % (row["n"], row["m"], row["calls"]))
    subprocess.run([*clang, *target, *common, "-fno-vectorize", "-fno-slp-vectorize",
                    "-I", str(out), str(tests / "check-backward.c"), "-ldl", "-lm",
                    "-o", str(out / "check-backward")], check=True)
    for src, exe, flags in (("replay-short.c", "replay-short", []),
                            ("check-wide.c", "check-wide", []),
                            ("check-asum.c", "check-asum", []),
                            ("check-index-stride.c", "check-index-stride", []),
                            ("check-nrm2-stride.c", "check-snrm2-stride", []),
                            ("check-nrm2-stride.c", "check-dnrm2-stride", ["-DDOUBLE"])):
        subprocess.run([*gcc, *common, *flags, str(tests / src), "-ldl", "-lm",
                        "-o", str(out / exe)], check=True)


def stage_caller(out, variant):
    staged = out / "strumpack-source"
    patches = SOURCE / "patches/contributions/performance"
    shutil.copytree(SOURCE / "vendor/strumpack", staged, symlinks=True)
    series = ["01-front-caller.patch"]
    if variant == "both":
        series.append("03-backward-caller.patch")
    for name in series:
        subprocess.run(["patch", "--batch", "--fuzz=0", "-p1", "-i", str(patches / name)],
                       cwd=staged, check=True)
    shutil.copy2(FRONT / "front-update.h", staged / "src/sparse/fronts/front-update.h")
    companion = "$" + "{RVV_FRONT_COMPANION}"
    with (staged / "CMakeLists.txt").open("a", encoding="utf-8") as stream:
        stream.write(
            '\nset(RVV_FRONT_COMPANION "" CACHE FILEPATH "RVV front update companion")\n'
            f'if(NOT EXISTS "{companion}")\n'
            '  message(FATAL_ERROR "Set RVV_FRONT_COMPANION to the built RVV companion")\n'
            'endif()\n'
            f'target_link_libraries(strumpack PRIVATE "{companion}")\n'
        )
    print(f"STRUMPACK_SOURCE={staged}")
    print(f"CMAKE_OPTION=-DRVV_FRONT_COMPANION={out / variant / SONAME}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--target", choices=("native", "riscv-cross"), default="native")
    parser.add_argument("--clang", default=os.environ.get("CC", "clang"))
    parser.add_argument("--gcc")
    parser.add_argument("--stage-caller", choices=("m4", "wide", "both"))
    args = parser.parse_args()
    cross = args.target == "riscv-cross"
    if not cross and (platform.system() != "Linux" or platform.machine() != "riscv64"):
        parser.error("native requires riscv64 Linux; use --target riscv-cross for cross compilation")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    gcc = args.gcc or ("riscv64-linux-gnu-gcc" if cross else "gcc")
    build(out, shlex.split(args.clang), shlex.split(gcc), cross)
    if args.stage_caller:
        stage_caller(out, args.stage_caller)
    print(f"BENCHMARK_BINARIES={out}")


if __name__ == "__main__":
    main()
