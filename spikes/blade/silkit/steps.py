"""SIL Kit kept in step, timed: what a step costs and whether steps overlap.

Starts a registry, N participants of `silkit_bench sync` and SIL Kit's
system controller, lets them run, and reads each participant's log of
when its steps began and ended on the wall. Prints one line of JSON a
run: the wall time a step took, and how much of the time the slowest
participant spent in its step the others spent in theirs at once (1.0 is
side by side, 1/N is one after another).

    uv run python spikes/blade/silkit/steps.py --bench BENCH --silkit DIR \
        --participants 2 3 5 --work 0 100 1000 [--config yaml] [--pin] \
        [--async]

DIR is a SIL Kit install (bin/sil-kit-registry, lib/libSilKit.so).
"""

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

#: The step's length in simulated time, which costs nothing on the wall.
STEP_US = 100


def run(
    bench: Path,
    silkit: Path,
    participants: int,
    work_us: int,
    steps: int,
    environment: dict[str, str],
    pin: list[int] | None,
    port: int,
) -> dict:
    """One run: `participants` in step for `steps` steps of `work_us`."""
    uri = f"silkit://localhost:{port}"
    with tempfile.TemporaryDirectory() as scratch:
        logs = [Path(scratch) / f"P{i}.log" for i in range(participants)]
        registry = subprocess.Popen(
            [silkit / "bin/sil-kit-registry", "--listen-uri", uri],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(0.5)
        others = []
        for i in range(1, participants):
            others.append(
                subprocess.Popen(
                    [
                        *_pinned(pin, i),
                        *[bench, "sync", f"P{i}", uri, str(steps)],
                        *[str(STEP_US), str(work_us), str(logs[i])],
                    ],
                    env=environment,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            )
        controller = subprocess.Popen(
            [
                silkit / "bin/sil-kit-system-controller",
                "--connect-uri",
                uri,
                *[f"P{i}" for i in range(participants)],
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        first = subprocess.run(
            [
                *_pinned(pin, 0),
                *[bench, "sync", "P0", uri, str(steps)],
                *[str(STEP_US), str(work_us), str(logs[0])],
            ],
            env=environment,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        for each in others:
            try:
                each.wait(timeout=20)
            except subprocess.TimeoutExpired:
                each.kill()
        controller.kill()
        registry.kill()
        controller.wait()
        registry.wait()
        spans = [_read(log) for log in logs]
    per_step = float(first.stdout.strip() or "nan")
    return {
        "participants": participants,
        "work_us": work_us,
        "steps": steps,
        "wall_us_a_step": per_step,
        **_overlap(spans, steps // 10),
    }


def _pinned(pin: list[int] | None, index: int) -> list[str]:
    """`taskset` onto a core of its own, if asked."""
    if pin is None:
        return []
    return ["taskset", "-c", str(pin[index % len(pin)])]


def _read(log: Path) -> list[tuple[int, int]]:
    if not log.exists():
        return []
    return [
        (int(began), int(ended))
        for began, ended in (
            line.split() for line in log.read_text().splitlines()
        )
    ]


def _overlap(spans: list[list[tuple[int, int]]], skip: int) -> dict:
    """How the participants' steps of one moment sat on the wall.

    For each step, after `skip` to warm up: the busiest participant's
    time in the step, and how long all were in it at once. And the gap
    from the last to leave a step to the first to begin the next.
    """
    count = min((len(each) for each in spans), default=0)
    if count <= skip + 1:
        return {"together": None, "gap_us": None}
    together = []
    gaps = []
    for step in range(skip, count - 1):
        moment = [each[step] for each in spans]
        latest_start = max(began for began, _ in moment)
        earliest_end = min(ended for _, ended in moment)
        longest = max(ended - began for began, ended in moment)
        if longest > 0:
            together.append(max(0, earliest_end - latest_start) / longest)
        last_out = max(ended for _, ended in moment)
        first_in = min(each[step + 1][0] for each in spans)
        gaps.append((first_in - last_out) / 1000)
    return {
        "together": round(statistics.mean(together), 3) if together else None,
        "gap_us": round(statistics.median(gaps), 1),
        "gap_p90_us": round(sorted(gaps)[len(gaps) * 9 // 10], 1),
    }


def main() -> int:
    """Runs the participants and prints one JSON line a configuration."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bench", type=Path, required=True)
    parser.add_argument("--silkit", type=Path, required=True)
    parser.add_argument("--participants", type=int, nargs="+", default=[2])
    parser.add_argument("--work", type=int, nargs="+", default=[0])
    parser.add_argument("--config", default="", help="participant YAML")
    parser.add_argument("--label", default="default")
    parser.add_argument("--pin", type=int, nargs="*", help="cores to pin to")
    parser.add_argument("--async", dest="asynchronous", action="store_true")
    parser.add_argument("--port", type=int, default=8511)
    arguments = parser.parse_args()

    environment = dict(os.environ)
    environment["LD_LIBRARY_PATH"] = str(arguments.silkit / "lib")
    environment["SILKIT_BENCH_CONFIG"] = arguments.config
    environment["SILKIT_BENCH_ASYNC"] = "1" if arguments.asynchronous else "0"
    for participants in arguments.participants:
        for work_us in arguments.work:
            steps = 20000 if work_us < 300 else 3000
            result = run(
                arguments.bench,
                arguments.silkit,
                participants,
                work_us,
                steps,
                environment,
                arguments.pin,
                arguments.port,
            )
            result |= {
                "label": arguments.label,
                "async": arguments.asynchronous,
                "pinned": arguments.pin is not None,
            }
            print(json.dumps(result), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
