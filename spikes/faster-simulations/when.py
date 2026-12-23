"""When each line of a run was said: by the wall, and by its own clock.

    uv run python spikes/faster-simulations/when.py zephyr-grid:4x4:1

The head node's lines, each with the wall's seconds since the run began
and the simulated time its process had reached: where a run's time goes,
between one line and the next.
"""

import os
import sys
import time

import measure

import socpuppet as sp
from socpuppet.boards.blade import blade
from socpuppet.boards.grid_model import grid_model

if __name__ == "__main__":
    layout = measure.parse(sys.argv[1], "tensor parallel")
    image = None
    if layout["zephyr"]:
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

    if layout["board"] == "grid":
        run = sp.run_on_cores(
            grid_model,
            cores=layout["cores"],
            until=done,
            rows=layout["rows"],
            columns=layout["columns"],
            card_image=image,
        )
    else:
        run = sp.run_on_cores(
            blade,
            cores=layout["cores"],
            until=done,
            split="tensor parallel",
            card_image=image,
        )
    shown = 0
    for wall, line in zip(seen, run.transcript.lines, strict=False):
        if line.text.startswith("sent ") and shown > 3:
            continue
        shown += line.text.startswith("sent ")
        print(
            f"{wall:8.3f} s  {line.time / 1e9:10.3f} ms  "
            f"{line.who:8} {line.text[:70]}"
        )
