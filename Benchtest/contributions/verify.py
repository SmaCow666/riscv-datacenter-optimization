#!/usr/bin/env python3
"""Recompute the Jupiter timings and check the archived numerical results."""

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parent / "results"


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def unpack(archive, destination):
    seen = set()
    with tarfile.open(archive, "r:gz") as packed:
        for entry in packed:
            relative = PurePosixPath(entry.name)
            if relative.parts[:1] != ("results",) or ".." in relative.parts or relative in seen:
                raise ValueError(f"unexpected archive entry {entry.name}")
            seen.add(relative)
            path = destination.joinpath(*relative.parts)
            if entry.isdir():
                path.mkdir(parents=True, exist_ok=True)
                continue
            if not entry.isfile():
                raise ValueError(f"unexpected archive entry type {entry.name}")
            path.parent.mkdir(parents=True, exist_ok=True)
            with packed.extractfile(entry) as incoming, path.open("xb") as output:
                shutil.copyfileobj(incoming, output)
    return destination / "results"


def verify(case):
    folder = ROOT / case["id"]
    archive = folder / case["archive"]
    if sha(archive) != case["archive_sha256"]:
        raise ValueError(f"SHA-256 differs for {archive.name}")
    with TemporaryDirectory(prefix="jupiter-evidence-") as work:
        data = unpack(archive, Path(work))
        names = sorted(path.relative_to(data).as_posix() for path in data.rglob("*")
                       if path.is_file() and path != data / "SHA256SUMS")
        expected = (data / "SHA256SUMS").read_text(encoding="utf-8")
        if "".join(f"{sha(data / name)}  {name}\n" for name in names) != expected:
            raise ValueError(f"SHA256SUMS differs for {case['id']}")
        subprocess.run(
            [sys.executable, "-B", "-c",
             "from pathlib import Path; import json, sys; from evidence import audit\n"
             "print(json.dumps(audit(Path(sys.argv[1]), sys.argv[2]), ensure_ascii=False))",
             str(data), case["manifest_sha256"]], cwd=folder / "verifier", check=True,
        )
        print(f"Verified {case['id']}: {len(names)} evidence files", flush=True)


def main():
    cases = json.loads((ROOT / "index.json").read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=("all", "native-stack", *(case["id"] for case in cases)), default="all")
    args = parser.parse_args()
    if args.case in ("all", "native-stack"):
        import native_stack
        native_stack.verify()
    for case in cases:
        if args.case in ("all", case["id"]):
            verify(case)


if __name__ == "__main__":
    main()
