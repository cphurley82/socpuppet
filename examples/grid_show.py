"""🧦 A grid of accelerator chips, each two links at most from every other.

🎓 A blade's accelerators meet at a switch (examples/blade_show.py). A
grid has none: the chips are in rows and columns, and each has a link of
its own to every other chip of its row and of its column. A chip in
another row and another column is reached through one between, which
forwards what is not for it, in hardware. This show has every chip read a
word of every other's memory and write one there, and then asks the chips
what crossed each link.

Three things to turn:

- `--rows` and `--columns`: how big the grid is. It need not be square.
- `--cores`: how many of this machine's cores the chips and their head
  node are shared out among. It changes the speed, never the counts.

🎭 The head node, the CPU that manages the chips, is a Python script, and
each chip's firmware is one too. docs/grid.md has the whole story.

Run it:                    python examples/grid_show.py
"""

import argparse

import socpuppet as sp
from socpuppet.boards.accelerator_card import card_name
from socpuppet.boards.grid import grid


def the_head_node_is_done(transcript):
    """Whether the head node has said its last line."""
    return any(line.text == "done" for line in transcript.lines)


def show(rows, columns, cores):
    """Run the grid, and return what its head node said, a line each."""
    run = sp.run_on_cores(
        grid,
        cores=cores,
        until=the_head_node_is_done,
        rows=rows,
        columns=columns,
    )
    return [line.text for line in run.transcript.lines]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rows", type=int, default=2)
    parser.add_argument("--columns", type=int, default=3)
    parser.add_argument("--cores", type=int, default=1)
    arguments = parser.parse_args()
    rows, columns = arguments.rows, arguments.columns

    print("The chips, each joined to all of its row and all of its column:")
    for row in range(rows):
        names = [card_name(row * columns + each) for each in range(columns)]
        print("  " + " ".join(f"{name:8}" for name in names))

    lines = show(rows, columns, arguments.cores)
    print("What the head node said, and of the links the first chip's alone:")
    for line in lines:
        if not line.startswith("sent ") or line.startswith("sent card to "):
            print(f"  {line}")

    pairs = rows * columns * (rows * columns - 1)
    assert f"reached {pairs} of {pairs} pairs" in lines
