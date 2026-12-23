"""How long M45's model takes on a blade or a grid, layout by layout.

Each run is a process of its own (a process builds one platform), and the
layouts take turns, so that whatever else the machine does falls on each.
For each layout it prints the middle run's seconds on the wall, with the
quickest and the slowest, and the processor time the run and the processes
it started took (user and system), which says how much was work and how
much was waiting.

    uv run python spikes/faster-simulations/measure.py --runs 5 \
        grid:4x4:1 grid:4x4:4 grid:4x4:17 zephyr-grid:4x4:1 blade:1 blade:6

A layout is `board:size:cores`: `grid` or `zephyr-grid` with `ROWSxCOLUMNS`,
which answers the prompt; `up` or `zephyr-up` with `ROWSxCOLUMNS`, which
brings the grid up and tries every pair; or `blade` or `zephyr-blade` with
no size. The model is split tensor parallel unless `--split` says
otherwise.

`--trees before=PATH after=PATH` runs each layout in each of those
checkouts in turn, each with its own build and `.venv`: a change measured
against what it changed, in one sitting. `--knobs off= on=NAME=VALUE` runs
each layout in turn with each of those settings of the environment (several
as `NAME=VALUE,NAME=VALUE`): one build, with a change turned on and off.
"""

import argparse
import json
import os
import statistics
import subprocess
import sys

_ONE = r"""
import json, os, resource, sys, time
import socpuppet as sp
from socpuppet.boards.blade import blade
from socpuppet.boards.grid import grid
from socpuppet.boards.grid_model import grid_model

layout = json.loads(sys.argv[1])
image = None
if layout["zephyr"]:
    image = os.path.join(os.environ["SOCPUPPET_FIRMWARE_DIR"],
                         "accelerator_socpuppet_accelerator.elf")
done = lambda transcript: any(l.text == "done" for l in transcript.lines)
started = time.perf_counter()
if layout["board"] == "up":
    run = sp.run_on_cores(grid, cores=layout["cores"], until=done,
                          rows=layout["rows"], columns=layout["columns"],
                          card_image=image)
elif layout["board"] == "grid":
    run = sp.run_on_cores(grid_model, cores=layout["cores"], until=done,
                          rows=layout["rows"], columns=layout["columns"],
                          split=layout["split"], card_image=image)
else:
    run = sp.run_on_cores(blade, cores=layout["cores"], until=done,
                          split=layout["split"], card_image=image)
wall = time.perf_counter() - started
tokens = [l.text for l in run.transcript.lines if l.text.startswith("tokens")]
mine = resource.getrusage(resource.RUSAGE_SELF)
far = resource.getrusage(resource.RUSAGE_CHILDREN)
print(json.dumps({"wall": wall, "tokens": tokens,
                  "user": mine.ru_utime + far.ru_utime,
                  "system": mine.ru_stime + far.ru_stime,
                  "switches": mine.ru_nvcsw + far.ru_nvcsw,
                  "preempted": mine.ru_nivcsw + far.ru_nivcsw}))
"""


def parse(name: str, split: str) -> dict:
    """A layout, from `board:size:cores`."""
    parts = name.split(":")
    board = parts[0]
    layout = {
        "name": name,
        "zephyr": board.startswith("zephyr-"),
        "board": board.removeprefix("zephyr-"),
        "cores": int(parts[-1]),
        "split": split,
    }
    if layout["board"] in ("grid", "up"):
        rows, columns = parts[1].split("x")
        layout |= {"rows": int(rows), "columns": int(columns)}
    return layout


def one(layout: dict, tree: str | None = None, knobs: str = "") -> dict:
    """One run of `layout`, in a process of its own: what it printed.

    In the checkout `tree`, with its Python and its package, if given, and
    with `knobs` in its environment, as `NAME=VALUE,NAME=VALUE`.
    """
    python = sys.executable
    environment = dict(os.environ)
    environment |= dict(knob.split("=", 1) for knob in knobs.split(",") if knob)
    if tree is not None:
        python = os.path.join(tree, ".venv", "bin", "python")
        environment["PYTHONPATH"] = os.path.join(tree, "python")
    out = subprocess.run(
        [python, "-c", _ONE, json.dumps(layout)],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
    ).stdout
    return json.loads(out.strip().splitlines()[-1])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("layouts", nargs="+")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--split", default="tensor parallel")
    parser.add_argument("--trees", nargs="*", default=[])
    parser.add_argument("--knobs", nargs="*", default=[])
    arguments = parser.parse_args()
    layouts = [parse(name, arguments.split) for name in arguments.layouts]
    trees: dict[str, str | None] = dict(
        tree.split("=", 1) for tree in arguments.trees
    ) or {"": None}
    settings: dict[str, str] = dict(
        knobs.split("=", 1) for knobs in arguments.knobs
    ) or {"": ""}
    results: dict[str, list[dict]] = {
        f"{layout['name']} {tree} {setting}".strip(): []
        for layout in layouts
        for tree in trees
        for setting in settings
    }
    for _ in range(arguments.runs):
        for layout in layouts:
            for tree, path in trees.items():
                for setting, knobs in settings.items():
                    results[
                        f"{layout['name']} {tree} {setting}".strip()
                    ].append(one(layout, path, knobs))
    load = os.getloadavg()[0]
    print(f"{arguments.runs} runs each, in turn; load average {load:.1f}")
    print(
        f"{'layout':36} {'wall s (low to high)':>26} {'cpu s':>7} "
        f"{'switches':>9} {'preempted':>9}"
    )
    for name, runs in results.items():
        walls = sorted(run["wall"] for run in runs)
        cpu = statistics.median(run["user"] + run["system"] for run in runs)
        switches = statistics.median(run["switches"] for run in runs)
        preempted = statistics.median(run["preempted"] for run in runs)
        assert len({tuple(run["tokens"]) for run in runs}) == 1
        print(
            f"{name:36} {statistics.median(walls):8.3f} "
            f"({walls[0]:.3f} to {walls[-1]:.3f}) {cpu:7.2f} {switches:9.0f} "
            f"{preempted:9.0f}"
        )
