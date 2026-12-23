"""🧦 A grid of accelerator chips answers a prompt, sharing one small model.

🎓 A model too big or too slow for one accelerator is split across several,
and they add their parts of its work up many times for every token. On a
grid each chip has a link to every other chip of its row and of its column
and to no others (examples/grid_show.py), so the chips add up along each
row first and then down each column, and none has to pass on what is for
another. This show splits a small transformer (a toy language model)
across every chip, has them answer a prompt with eight letters, and says
what crossed the links.

Four things to turn:

- `--rows` and `--columns`: how big the grid is: 2, 4, 8, 16, 32 or 64
  chips in all, so that they can share the model out evenly.
- `--every-to-every`: every chip sends its part straight to every other,
  as on a blade with a switch. The answer is the same, and the links carry
  more, much of it only passing through a chip on the way.
- `--cache`: the chips keep a key-value cache, the keys and values of the
  tokens they have seen, so a run is one token's and not the whole
  context's. The answer is the same, and each part sent is a
  thirty-second the size.
- `--cores`: how many of this machine's cores the chips and their head
  node are shared out among. It never changes the answer.

🎭 The head node, the CPU that manages the chips, is a Python script, and
each chip's firmware is one too. docs/grid.md has the whole story.

Run it:                    python examples/grid_answers.py
"""

import argparse

import socpuppet as sp
from socpuppet import transformer
from socpuppet.boards.grid_model import grid_model


def the_head_node_is_done(transcript):
    """Whether the head node has said its last line."""
    return any(line.text == "done" for line in transcript.lines)


def show(rows, columns, cores, every_to_every, cache=False):
    """Run the grid, and return what its head node said, a line each."""
    run = sp.run_on_cores(
        grid_model,
        cores=cores,
        until=the_head_node_is_done,
        rows=rows,
        columns=columns,
        every_to_every=every_to_every,
        cache=cache,
    )
    return [line.text for line in run.transcript.lines]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rows", type=int, default=2)
    parser.add_argument("--columns", type=int, default=4)
    parser.add_argument("--every-to-every", action="store_true")
    parser.add_argument("--cache", action="store_true")
    parser.add_argument("--cores", type=int, default=1)
    arguments = parser.parse_args()

    lines = show(
        arguments.rows,
        arguments.columns,
        arguments.cores,
        arguments.every_to_every,
        arguments.cache,
    )
    print(f"The prompt: {transformer.PROMPT}")
    print("What the head node said, and of the links the first chip's alone:")
    for line in lines:
        if not line.startswith("sent ") or line.startswith("sent card to "):
            print(f"  {line}")

    # However many chips share the model, they answer as plain numpy does.
    alone = transformer.Transformer().generate(
        transformer.encode(transformer.PROMPT), transformer.TOKENS
    )
    assert f"tokens {transformer.decode(alone)}" in lines
