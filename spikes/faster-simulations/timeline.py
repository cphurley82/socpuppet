"""Where a crossing's time goes, stage by stage, across the two processes.

    export SOCPUPPET_TIMELINE=/tmp/tl
    uv run python spikes/faster-simulations/measure.py --runs 1 up:8x8:8
    uv run python spikes/faster-simulations/timeline.py /tmp/tl

It needs `counters-and-knobs.patch` built: each process then writes what
its bridges did and when, by the system's one monotonic clock, to
`$SOCPUPPET_TIMELINE.<pid>`. This reads every process's file and follows
the head node's simple crossings (one request, taken by one far process,
nothing else of the head's in flight) through both: sent, taken at the far
end, answered, the reply sent, the reply seen. It says each stage's mean,
median and ninth decile in microseconds.

A line of a file is a tag and four numbers of nanoseconds: `C` a crossing
(sent from, sent by, reply seen, flags), `T` a message taken, `A` an answer
(begun, the transaction made, the reply sent), `W` a sleep (from, to).
"""

import bisect
import glob
import pathlib
import statistics
import sys

STAGES = (
    "send",
    "to taken",
    "woke (asleep)",
    "wake to taken",
    "taken to answer",
    "transport",
    "reply",
    "reply to seen",
    "whole",
)


def events(path: str) -> dict[str, list[tuple[int, ...]]]:
    """A process's events by tag, each in time order."""
    by_tag: dict[str, list[tuple[int, ...]]] = {}
    for line in pathlib.Path(path).read_text().splitlines():
        tag, *numbers = line.split()
        by_tag.setdefault(tag, []).append(tuple(int(n) for n in numbers))
    return {tag: sorted(each) for tag, each in by_tag.items()}


def stages(
    head: dict[str, list[tuple[int, ...]]],
    others: list[dict[str, list[tuple[int, ...]]]],
) -> tuple[dict[str, list[int]], int]:
    """Each stage's nanoseconds for the head's simple crossings.

    And how many crossings were not simple, and so were left out.
    """
    taken = sorted(
        (event[0], which)
        for which, process in enumerate(others)
        for event in process.get("T", [])
    )
    taken_at = [at for at, _ in taken]
    parts: dict[str, list[int]] = {stage: [] for stage in STAGES}
    skipped = 0
    for sent_from, sent_by, seen, flags in head.get("C", []):
        low = bisect.bisect_left(taken_at, sent_from)
        high = bisect.bisect_right(taken_at, seen)
        if high - low != 1 or flags:
            skipped += 1
            continue
        was_taken, which = taken[low]
        answers = others[which].get("A", [])
        place = bisect.bisect_left(answers, (was_taken, 0, 0, 0))
        if place >= len(answers) or answers[place][2] > seen:
            skipped += 1
            continue
        begun, transported, replied, _ = answers[place]
        sleeps = others[which].get("W", [])
        asleep = bisect.bisect_right(sleeps, (sent_by, 1 << 62, 0, 0)) - 1
        if (
            asleep >= 0
            and sleeps[asleep][0] < sent_by <= sleeps[asleep][1] <= was_taken
        ):
            parts["woke (asleep)"].append(sleeps[asleep][1] - sent_by)
            parts["wake to taken"].append(was_taken - sleeps[asleep][1])
        parts["send"].append(sent_by - sent_from)
        parts["to taken"].append(was_taken - sent_by)
        parts["taken to answer"].append(begun - was_taken)
        parts["transport"].append(transported - begun)
        parts["reply"].append(replied - transported)
        parts["reply to seen"].append(seen - replied)
        parts["whole"].append(seen - sent_from)
    return parts, skipped


if __name__ == "__main__":
    processes = [events(path) for path in sorted(glob.glob(sys.argv[1] + ".*"))]
    head = max(processes, key=lambda process: len(process.get("C", [])))
    parts, skipped = stages(
        head, [each for each in processes if each is not head]
    )
    print(
        f"{len(processes)} processes; the head node made "
        f"{len(head.get('C', []))} crossings, {len(parts['whole'])} of them "
        f"simple and {skipped} not"
    )
    for stage, took in parts.items():
        if not took:
            continue
        took.sort()
        print(
            f"  {stage:16} mean {statistics.fmean(took) / 1000:6.2f}"
            f"  median {took[len(took) // 2] / 1000:6.2f}"
            f"  ninth decile {took[len(took) * 9 // 10] / 1000:6.2f} µs"
            f"  ({len(took)})"
        )
