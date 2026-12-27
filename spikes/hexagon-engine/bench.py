#!/usr/bin/env python3
"""🧪 The Hexagon engine's kernels, timed, and held to numpy's answers.

Usage:
  uv run --group spike spikes/hexagon-engine/bench.py [--runs 3] [NAME ...]

Each run is a process of its own: a platform with the engine in it, the
operands put in the card's memory, and the time on the wall from the host's
ring of the doorbell to the interrupt. numpy does the same arithmetic on one
thread, as the card's 🎭 stand-in engine has it do. A line of JSON for each
kernel, with what else the machine was doing.

NAMEs pick from the kernels; without any, all are run. `--host qbox_cpu`
has a RISC-V CPU ring the bell and poll, in place of a script.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np

REPOSITORY = Path(__file__).resolve().parents[2]
TREE = REPOSITORY / "build" / "qbox-dev" / "spikes" / "hexagon-engine"
#: Each kernel: its operation (operations.h), the kind of its numbers, its
#: shape (m, k, n), and whether its second operand is transposed (LINEAR).
KERNELS: dict[str, tuple[int, str, tuple[int, int, int], bool]] = {
    "int8-scalar": (0x5001, "int8", (256, 256, 256), False),
    "int8-hvx": (0x5002, "int8", (256, 256, 256), False),
    "float-scalar": (0x5003, "float", (256, 256, 256), False),
    "float-hvx-ieee": (0x5004, "float", (256, 256, 256), False),
    "float-hvx-qf32": (0x5005, "float", (256, 256, 256), False),
    # The multiplies of one token of smol_llama-220M: a feed-forward
    # block's, and the output's over the vocabulary.
    "token-ffn-scalar": (0x5006, "float", (1, 1024, 4096), True),
    "token-ffn-hvx-ieee": (0x5007, "float", (1, 1024, 4096), True),
    "token-ffn-hvx-qf32": (0x5008, "float", (1, 1024, 4096), True),
    "token-output-scalar": (0x5006, "float", (1, 1024, 32128), True),
    "token-output-hvx-ieee": (0x5007, "float", (1, 1024, 32128), True),
    "token-output-hvx-qf32": (0x5008, "float", (1, 1024, 32128), True),
}


def main() -> int:
    """Time the kernels asked for. Returns the exit status."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("names", nargs="*", metavar="NAME")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--threads", type=int, default=1)
    parser.add_argument("--host-threads", type=int, default=0)
    parser.add_argument("--revision", default="v73")
    parser.add_argument("--shift", type=int, default=0)
    parser.add_argument("--host", default="script")
    parser.add_argument("--quantum-us", type=int, default=100)
    args = parser.parse_args()
    for name in args.names or KERNELS:
        print(json.dumps(timed(name, args)), flush=True)
    return 0


def timed(name: str, args: argparse.Namespace) -> dict[str, Any]:
    """The kernel's runs, numpy's, and how close the two answers are."""
    operation, kind, (m, k, n), transposed = KERNELS[name]
    a, b = operands(kind, m, k, n, transposed)
    said = []
    before = os.getloadavg()[0]
    with tempfile.TemporaryDirectory() as directory:
        files = {each: Path(directory) / each for each in ("a", "b", "out")}
        a.tofile(files["a"])
        b.tofile(files["b"])
        for _ in range(args.runs):
            run = subprocess.run(
                [
                    str(TREE / "hexagon_engine_bench"),
                    *("--program", str(TREE / "engine.bin")),
                    *("--operation", hex(operation)),
                    *("--m", str(m), "--k", str(k), "--n", str(n)),
                    *("--a", str(files["a"]), "--b", str(files["b"])),
                    *("--out", str(files["out"])),
                    *("--result-bytes", str(m * n * 4)),
                    *("--threads", str(args.threads)),
                    *("--host-threads", str(args.host_threads)),
                    *("--revision", args.revision),
                    *("--shift", str(args.shift)),
                    *("--rounds", str(args.rounds)),
                    *("--host", args.host),
                    *("--quantum-us", str(args.quantum_us)),
                ],
                capture_output=True,
                text=True,
                timeout=900,
            )
            if run.returncode:
                sys.exit(f"{name}: {run.stdout}{run.stderr}")
            said.append(json.loads(run.stdout.splitlines()[-1]))
        got = np.fromfile(
            files["out"], dtype="<f4" if kind == "float" else "<i4"
        )
    expected, numpy_ms = by_numpy(kind, a, b, transposed, args.runs)
    return {
        "kernel": name,
        "shape": [m, k, n],
        "macs": m * k * n,
        "threads": args.threads,
        "host_threads": bool(args.host_threads),
        "revision": args.revision,
        "wall_ms": [[round(ms, 2) for ms in run["wall_ms"]] for run in said],
        "simulated_ms": [run["simulated_ms"] for run in said],
        "polls": [run["polls"] for run in said],
        "numpy_ms": numpy_ms,
        **closeness(kind, got.reshape(m, n), expected, a, b, transposed),
        "load_before": round(before, 2),
        "load_after": round(os.getloadavg()[0], 2),
    }


def operands(
    kind: str, m: int, k: int, n: int, transposed: bool
) -> tuple[np.ndarray, np.ndarray]:
    """Two matrices of numbers from a seed."""
    random = np.random.default_rng(1975)
    shape = (n, k) if transposed else (k, n)
    if kind == "int8":
        return (
            random.integers(-128, 128, (m, k), dtype=np.int8),
            random.integers(-128, 128, shape, dtype=np.int8),
        )
    return (
        random.standard_normal((m, k), dtype=np.float32),
        random.standard_normal(shape, dtype=np.float32),
    )


def by_numpy(
    kind: str, a: np.ndarray, b: np.ndarray, transposed: bool, runs: int
) -> tuple[np.ndarray, list[float]]:
    """Numpy's answer, and how long each of `runs` took it, in ms."""
    took = []
    for _ in range(runs):
        started = time.perf_counter()
        if kind == "int8":
            answer = a.astype(np.int32) @ b.astype(np.int32)
        else:
            answer = a @ (b.T if transposed else b)
        took.append(round((time.perf_counter() - started) * 1e3, 2))
    return answer, took


def closeness(
    kind: str,
    got: np.ndarray,
    expected: np.ndarray,
    a: np.ndarray,
    b: np.ndarray,
    transposed: bool,
) -> dict[str, Any]:
    """How the engine's numbers compare with numpy's, and with the exact.

    The exact is the same sum in 64-bit floats, so an error is each one's
    own and not the difference of the two.
    """
    same = float(np.mean(got == expected))
    if kind == "int8":
        return {"same_as_numpy": same}
    exact = a.astype(np.float64) @ (b.T if transposed else b).astype(np.float64)
    return {
        "same_as_numpy": round(same, 4),
        "largest_difference_from_numpy": float(np.max(np.abs(got - expected))),
        "largest_error": float(np.max(np.abs(got - exact))),
        "numpys_largest_error": float(np.max(np.abs(expected - exact))),
    }


if __name__ == "__main__":
    sys.exit(main())
