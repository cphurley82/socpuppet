"""Prints the tables of the blade spike's second round (milestone M40).

Reads what `run-compare.sh` appended to spikes/blade/results/compare-*.jsonl
and prints each table of the report's sections "SIL Kit, the whole
comparison" and "Placement: a budget of cores" in Markdown, one cell a
median of the repeats. A time is the slowest process's, from its start to
its own work's end (`work_s`).

    uv run python spikes/blade/compare.py [--results DIR]

A cell marked ⚠️ had repeats more than 10 per cent apart. In step, a run
repeats when every process's work ends at the same simulated moment in
every repeat and, where the processes printed one, the digest of its
crossings is the same; the count of steps is shown but not judged, since
it may differ by one after the work, while the processes stop.
"""

import argparse
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVERY = [0, 1000, 10000, 100000]


def load(path: Path) -> dict[tuple, list[dict]]:
    """Each scene's records, by label, SoCs and work between crossings."""
    scenes: dict[tuple, list[dict]] = defaultdict(list)
    if not path.exists():
        return scenes
    for line in path.read_text().splitlines():
        record = json.loads(line)
        scenes[(record["label"], record["socs"], record["every"])].append(
            record
        )
    return scenes


def median(records: list[dict], value) -> tuple[float, bool] | None:
    """The median of `value` over the repeats, and whether they spread."""
    values = [value(each) for each in records if each["ok"]]
    values = [each for each in values if each is not None]
    if not values:
        return None
    middle = statistics.median(values)
    spread = middle > 0 and (max(values) - min(values)) / middle > 0.10
    return middle, spread


def seconds(records: list[dict] | None) -> str:
    """A time cell: the median of the slowest process's work."""
    found = median(records or [], lambda each: each["work_s"])
    if found is None:
        return "-"
    value, spread = found
    if value < 0.01:
        text = f"{value * 1e3:.1f} ms"
    elif value < 1:
        text = f"{value * 1e3:.0f} ms"
    else:
        text = f"{value:.2f} s"
    return text + (" ⚠️" if spread else "")


def repeats(records: list[dict]) -> bool:
    """Whether every repeat crossed alike and ended its work alike."""
    runs = {
        tuple(
            (round(p["work_simulated_s"], 9), p.get("digest"))
            for p in each["processes"]
        )
        for each in records
    }
    return len(runs) == 1


def pays(scenes: dict) -> None:
    """Does it pay, by wire."""
    columns = [
        ("one", "One kernel"),
        ("socket", "Socket, 3 threads"),
        ("socket-one-thread", "Socket, 1 thread"),
        ("silkit", "SIL Kit"),
        ("silkit-tcp", "SIL Kit, TCP"),
        ("socket-step", "Socket in step"),
        ("silkit-step", "SIL Kit in step"),
    ]
    print("| `every` | Alone | SoCs | " + " | ".join(n for _, n in columns))
    print("|---" * (len(columns) + 3) + "|")
    for every in EVERY:
        for socs in (2, 4, 8):
            alone = (
                seconds(scenes.get(("alone", 1, every))) if socs == 2 else ""
            )
            cells = [
                seconds(scenes.get((key, socs, every))) for key, _ in columns
            ]
            shown = f"{every:,}" if socs == 2 else ""
            print(f"| {shown} | {alone} | {socs} | " + " | ".join(cells) + " |")
    print()
    print("Steps and simulated time in step (each process, every repeat):")
    for every in EVERY:
        for socs in (2, 4, 8):
            for key in ("socket-step", "silkit-step"):
                records = scenes.get((key, socs, every), [])
                steps = sorted(
                    {p["steps"] for each in records for p in each["processes"]}
                )
                late = sum(
                    p.get("late_marks", 0)
                    for each in records
                    for p in each["processes"]
                )
                print(
                    f"  {key} socs={socs} every={every}: "
                    f"{'✅' if repeats(records) else '❌'} steps {steps} "
                    f"late marks {late}"
                )
    print()


def silkit(scenes: dict, pays_scenes: dict) -> None:
    """The pair, bulk, in step and cores."""
    print("| Pair | Wall | A crossing | Threads | Preempted |")
    print("|---|---|---|---|---|")
    for label in (
        "pair-socket",
        "pair-socket-one-thread",
        "pair-silkit",
        "pair-silkit-tcp",
        "pair-silkit-one-core",
        "pair-silkit-two-cores",
    ):
        records = scenes.get((label, 2, 0), [])
        crossing = median(
            records,
            lambda each: each["work_s"] / (2 * each["rounds"]) * 1e6,
        )
        threads = {
            p.get("threads") for each in records for p in each["processes"]
        }
        preempted = median(
            records,
            lambda each: max(p["preempted"] for p in each["processes"]),
        )
        print(
            f"| {label} | {seconds(records)} | "
            f"{crossing[0]:.1f} µs | {sorted(threads)} | "
            f"{preempted[0]:.0f} |"
            if crossing and preempted
            else f"| {label} | - | - | - | - |"
        )
    print()
    print("| 1 MiB there and back | Median |")
    print("|---|---|")
    for label in (
        "bulk-socket",
        "bulk-socket-one-thread",
        "bulk-silkit",
        "bulk-silkit-tcp",
    ):
        records = scenes.get((label, 2, 0), [])
        found = median(
            records,
            lambda each: next(
                (
                    p["bulk_median_us"]
                    for p in each["processes"]
                    if "bulk_median_us" in p
                ),
                None,
            ),
        )
        cell = (
            f"{found[0] / 1e3:.2f} ms" + (" ⚠️" if found[1] else "")
            if found
            else "-"
        )
        print(f"| {label} | {cell} |")
    print()
    print(
        "| Step | Socket: wall, steps, simulated "
        "| SIL Kit: wall, steps, simulated | Repeats? |"
    )
    print("|---|---|---|---|")
    for length in (100, 1000, 10000):
        cells = []
        same = True
        for key in ("socket", "silkit"):
            records = scenes.get((f"step-{key}-{length}", 2, 0), [])
            same = same and repeats(records)
            steps = sorted(
                {p["steps"] for each in records for p in each["processes"]}
            )
            simulated = sorted(
                {
                    round(p["work_simulated_s"], 4)
                    for each in records
                    for p in each["processes"]
                }
            )
            cells.append(f"{seconds(records)}, {steps}, {simulated} s")
        print(
            f"| {length} µs | {cells[0]} | {cells[1]} "
            f"| {'✅' if same else '❌'} |"
        )
    print()
    print("| Ring of 8, SIL Kit | One core a process | Two cores a process |")
    print("|---|---|---|")
    for every in (1000, 10000):
        print(
            f"| `every` {every:,} | "
            f"{seconds(scenes.get(('ring-silkit-one-core', 8, every)))} | "
            f"{seconds(pays_scenes.get(('silkit', 8, every)))} |"
        )
    print()


def placement(scenes: dict, pays_scenes: dict) -> None:
    """Eight SoCs on a budget of cores."""
    print(
        "| `every` | Alone | One kernel | 2 cores: 8 shared / grouped "
        "| 4 cores: 8 shared / grouped | 8 cores: 8 shared / grouped |"
    )
    print("|---|---|---|---|---|---|")
    for every in EVERY:
        cells = [
            seconds(pays_scenes.get(("alone", 1, every))),
            seconds(pays_scenes.get(("one", 8, every))),
        ]
        for budget in (2, 4, 8):
            shared = seconds(scenes.get((f"shared-{budget}", 8, every)))
            grouped = seconds(scenes.get((f"grouped-{budget}", 8, every)))
            cells.append(f"{shared} / {grouped}")
        print(f"| {every:,} | " + " | ".join(cells) + " |")
    print()


def two_machines(scenes: dict) -> None:
    """Across two machines, beside the same scenes on one."""
    print("| Pair across | Wall | A crossing |")
    print("|---|---|---|")
    for label in ("pair-across", "pair-across-step"):
        records = scenes.get((label, 2, 0), [])
        crossing = median(
            records, lambda each: each["work_s"] / (2 * each["rounds"]) * 1e6
        )
        cell = f"{crossing[0]:.0f} µs" if crossing else "-"
        print(f"| {label} | {seconds(records)} | {cell} |")
    bulk = median(
        scenes.get(("bulk-across", 2, 0), []),
        lambda each: next(
            (
                p["bulk_median_us"]
                for p in each["processes"]
                if "bulk_median_us" in p
            ),
            None,
        ),
    )
    print(f"| 1 MiB there and back | {bulk[0] / 1e3:.2f} ms |" if bulk else "")
    print()
    print(
        "| `every` | 8 processes: across / here | 4 processes: across / here "
        "| 2 processes: across / here |"
    )
    print("|---|---|---|---|")
    for every in EVERY:
        cells = []
        for processes in (8, 4, 2):
            here = "silkit-here" if processes == 8 else f"ring-here-{processes}"
            cells.append(
                f"{seconds(scenes.get((f'ring-across-{processes}', 8, every)))}"
                f" / {seconds(scenes.get((here, 8, every)))}"
            )
        print(f"| {every:,} | " + " | ".join(cells) + " |")
    print()
    print("| In step, 1 ms | Across | Here | Same crossings as here? |")
    print("|---|---|---|---|")
    for processes in (8, 4, 2):
        across = scenes.get((f"step-across-{processes}", 8, 10000), [])
        here = scenes.get((f"step-here-{processes}", 8, 10000), [])
        same = repeats(across + here) if across and here else False
        print(
            f"| {processes} processes | {seconds(across)} | {seconds(here)} "
            f"| {'✅' if same else '❌'} |"
        )
    print()


def main() -> int:
    """Prints every table, then the machine's condition."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--results", type=Path, default=HERE / "results")
    arguments = parser.parse_args()
    pays_scenes = load(arguments.results / "compare-pays.jsonl")
    print("## Does it pay, by wire\n")
    pays(pays_scenes)
    print("## SIL Kit: the pair, bulk, in step, cores\n")
    silkit(load(arguments.results / "compare-silkit.jsonl"), pays_scenes)
    print("## Placement\n")
    placement(load(arguments.results / "compare-placement.jsonl"), pays_scenes)
    two = load(arguments.results / "compare-two-machines.jsonl")
    for every in EVERY:
        if ("silkit", 8, every) in pays_scenes:
            two[("silkit-here", 8, every)] = pays_scenes[("silkit", 8, every)]
    if any(label != "silkit-here" for label, _, _ in two):
        print("## Two machines\n")
        two_machines(two)
    conditions = arguments.results / "compare-conditions.jsonl"
    if conditions.exists():
        print("## The machine\n")
        print(conditions.read_text())
    return 0


if __name__ == "__main__":
    sys.exit(main())
