"""Real container request shapes from the Alibaba cluster-trace-v2018.

Source: https://github.com/alibaba/clusterdata/tree/master/cluster-trace-v2018
File:   container_meta.tar.gz (container_meta.csv), downloaded from
        http://aliopentrace.oss-cn-beijing.aliyuncs.com/v2018Traces/container_meta.tar.gz

container_meta.csv columns (per the trace's schema):
    container_id, machine_id, time_stamp, app_du, status, cpu_request, cpu_limit, mem_size
cpu_request is in units of 1/100 core (400 = 4 cores); mem_size is normalized to the machine's
memory (0-100). Machines have 96 cores (machine_meta.csv).

This module reduces the 370,540 rows to the distinct (cpu_request, mem_size) shapes of the 71,476
containers (first record of each container), with counts and example container ids, and writes
data/alibaba_v2018_shapes.json. Only that small file is committed; the raw download is not.

Scaling to our emulator: a container keeps its share of an Alibaba machine, mapped onto our largest
node (8 cores, 16384 MiB):  cores = cpu_request / 100 / 96 * 8,  MiB = mem_size / 100 * 16384
(rounded to 0.001 core and to 64 MiB). Example: the most common container (4 cores, 1.56% memory)
becomes 0.333 cores / 256 MiB.

Usage:
    python data/alibaba_v2018.py            # download (if needed), extract, write the shapes file
"""

from __future__ import annotations

import csv
import hashlib
import json
import sys
import tarfile
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent
RAW_DIR = DATA_DIR / "raw" / "alibaba_v2018"
SHAPES_FILE = DATA_DIR / "alibaba_v2018_shapes.json"
URL = "http://aliopentrace.oss-cn-beijing.aliyuncs.com/v2018Traces/container_meta.tar.gz"

ALIBABA_MACHINE_CORES = 96
NODE_REF_CORES = 8.0       # our largest node
NODE_REF_MEM_MIB = 16384.0
EXAMPLE_IDS_PER_SHAPE = 25


def scale_shape(cpu_request: int, mem_size: float) -> tuple[float, float]:
    """Alibaba (cpu_request in 1/100 core, mem_size in % of machine) -> (cores, MiB) on our cluster."""
    cores = round(cpu_request / 100.0 / ALIBABA_MACHINE_CORES * NODE_REF_CORES, 3)
    mib = max(64.0, round(mem_size / 100.0 * NODE_REF_MEM_MIB / 64.0) * 64.0)
    return cores, mib


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_shapes(raw_dir: Path = RAW_DIR) -> dict[str, Any]:
    tgz = raw_dir / "container_meta.tar.gz"
    if not tgz.exists():
        raw_dir.mkdir(parents=True, exist_ok=True)
        print(f"Downloading {URL} ...")
        urllib.request.urlretrieve(URL, tgz)
    csv_path = raw_dir / "container_meta.csv"
    if not csv_path.exists():
        with tarfile.open(tgz) as tf:
            member = tf.getmember("container_meta.csv")  # only this file is extracted
            tf.extract(member, raw_dir)

    first: dict[str, tuple[int, float]] = {}
    rows = 0
    with open(csv_path, newline="") as f:
        for r in csv.reader(f):
            rows += 1
            if r[0] not in first:
                first[r[0]] = (int(r[5]), float(r[7]))

    counts: Counter[tuple[int, float]] = Counter(first.values())
    examples: dict[tuple[int, float], list[str]] = defaultdict(list)
    for cid in sorted(first, key=lambda c: int(c.split("_")[1])):
        shape = first[cid]
        if len(examples[shape]) < EXAMPLE_IDS_PER_SHAPE:
            examples[shape].append(cid)

    shapes = []
    for (cpu_request, mem_size), n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        cores, mib = scale_shape(cpu_request, mem_size)
        shapes.append({"cpu_request": cpu_request, "mem_size": mem_size, "count": n,
                       "cores": cores, "mem_mib": mib, "example_container_ids": examples[(cpu_request, mem_size)]})
    return {
        "source": "Alibaba cluster-trace-v2018, container_meta.csv (first record of each container)",
        "url": URL,
        "sha256_container_meta_tar_gz": _sha256(tgz),
        "rows": rows,
        "containers": len(first),
        "scaling": (f"cores = cpu_request/100/{ALIBABA_MACHINE_CORES}*{NODE_REF_CORES:g}; "
                    f"MiB = mem_size/100*{NODE_REF_MEM_MIB:g}, rounded to 64 MiB"),
        "shapes": shapes,
    }


def load_shapes() -> list[dict[str, Any]]:
    return json.loads(SHAPES_FILE.read_text(encoding="utf-8"))["shapes"]


if __name__ == "__main__":
    raw = Path(sys.argv[1]) if len(sys.argv) > 1 else RAW_DIR
    out = extract_shapes(raw)
    SHAPES_FILE.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(f"{out['containers']} containers, {len(out['shapes'])} shapes -> {SHAPES_FILE}")
    for s in out["shapes"][:8]:
        print(f"  {s['cpu_request']:>5} / {s['mem_size']:>5}%  x{s['count']:>6}  ->  {s['cores']} cores, {s['mem_mib']:.0f} MiB")
