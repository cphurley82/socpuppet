"""Where a grid's run goes, part by part: the wall's time, and the clock's.

    uv run python spikes/faster-simulations/phases.py 4x4 1
    uv run python spikes/faster-simulations/phases.py 8x8 8 zephyr

A grid of that size on that many cores brings its fabric up, loads M45's
model split across every chip, answers eight tokens (the context is not
grown, so each token is the same work) and unloads. For each part, the
seconds it took by the wall and the milliseconds by the head node's clock.
"""

import os
import pathlib
import sys
import time

import socpuppet as sp

sys.path.insert(0, str(pathlib.Path(__file__).parent))
os.environ["PYTHONPATH"] = os.pathsep.join(
    [str(pathlib.Path(__file__).parent), os.environ.get("PYTHONPATH", "")]
)
from phases_board import grid_in_phases

if __name__ == "__main__":
    rows, columns = (int(word) for word in sys.argv[1].split("x"))
    image = None
    if sys.argv[3:] == ["zephyr"]:
        image = os.path.join(
            os.environ["SOCPUPPET_FIRMWARE_DIR"],
            "accelerator_socpuppet_accelerator.elf",
        )
    seen: list[float] = []
    started = time.perf_counter()

    def done(transcript):
        """Whether the head node is done; notes when each line was seen."""
        while len(seen) < len(transcript.lines):
            seen.append(time.perf_counter() - started)
        return any(line.text == "done" for line in transcript.lines)

    run = sp.run_on_cores(
        grid_in_phases,
        cores=int(sys.argv[2]),
        until=done,
        rows=rows,
        columns=columns,
        card_image=image,
    )
    wall_before, clock_before = 0.0, 0
    print(f"{'wall s':>8} {'clock ms':>10}")
    for wall, line in zip(seen, run.transcript.lines, strict=False):
        if line.who != "head" or line.text.startswith(("sent ", "done")):
            continue
        print(
            f"{wall - wall_before:8.3f} "
            f"{(line.time - clock_before) / 1e9:10.3f}  {line.text}"
        )
        wall_before, clock_before = wall, line.time
