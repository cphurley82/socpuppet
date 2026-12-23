"""🧦 Something goes wrong on a grid of chips, and its head node mends it.

🎓 A grid's chips are joined in rows and columns with no switch between
them (examples/grid_show.py), and each chip has a table that says which
of its links leads to each other chip. When a link goes down or a chip is
reset, the fabric manager on the head node writes new tables, so that
everything goes another way round, a detour, and puts the tables back
once what went is there again. This show plays one such story from start
to finish, and prints what the head node saw and did.

Three things to turn:

- `--scenario`: what goes wrong. In `link down`, `chip reset` and
  `late chip` every chip reads and writes a word of every other's memory
  at each step. In `link down mid-job`, `chip reset mid-job`,
  `chip reset between jobs` and `chip late for a job` the chips share a
  small transformer (a toy language model) and answer a prompt.
- `--rows` and `--columns`: how big the grid is. A scenario with a job
  needs 2, 4, 8, 16, 32 or 64 chips in all.

🎭 The head node, the CPU that manages the chips, is a Python script, and
each chip's firmware is one too. docs/labs/grid.md walks through this
file, and docs/grid.md#when-things-go-wrong has the whole story.

Run it:                    python examples/grid_mend.py
"""

import argparse

import socpuppet as sp
from socpuppet import transformer
from socpuppet.boards.accelerator import card_registers
from socpuppet.boards.grid import grid
from socpuppet.boards.scripted_host import WINDOWS_FOR_EVERY_BUS, say
from socpuppet.grid_fabric_manager import forwarder_of
from socpuppet.grid_scenarios import SCENARIOS, GridFaults, play


def grid_that_goes_wrong(board, *, scenario, **arguments):
    """A grid whose head node plays `scenario`.

    💡 `sp.run_on_cores` hands a board only what JSON can carry, and a
    script is not that. So the script is made here, inside a board of this
    file's own, and the scenario comes as its name.
    """

    def on_the_head_node(cards, fabric, ids):
        """What the head node does, once it has found the chips."""
        # Where the head node placed each chip's registers, and in each
        # chip's registers, where its forwarder is.
        registers = [
            card_registers(number, window=WINDOWS_FOR_EVERY_BUS.memory)
            for number in range(len(cards))
        ]
        forwarders = []
        for each in registers:
            forwarders.append((yield from forwarder_of(each)))
        # The faults are done through those registers, behind the fabric
        # manager's back: it is told nothing, and has to find out.
        faults = GridFaults(registers, forwarders)
        yield from play(scenario, cards, fabric, ids, faults=faults, say=say)

    grid(board, script=on_the_head_node, **arguments)


def the_head_node_is_done(transcript):
    """Whether the head node has said its last line."""
    return any(line.text == "done" for line in transcript.lines)


def show(scenario, rows, columns):
    """Play the scenario, and return what the head node said, a line each.

    On one core, where a fault "mid-job" comes at the same moment every
    time.
    """
    # 💡 A board is called by its name, "module:function", and the program
    # being run has no name another process could import it by. So this
    # file imports itself by its own name, and hands over that board.
    import grid_mend

    run = sp.run_on_cores(
        grid_mend.grid_that_goes_wrong,
        cores=1,
        until=the_head_node_is_done,
        timeout=sp.ms(60_000),
        scenario=scenario,
        rows=rows,
        columns=columns,
    )
    return [line.text for line in run.transcript.lines]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scenario", choices=SCENARIOS, default="link down")
    parser.add_argument("--rows", type=int, default=3)
    parser.add_argument("--columns", type=int, default=3)
    arguments = parser.parse_args()
    rows, columns = arguments.rows, arguments.columns

    lines = show(arguments.scenario, rows, columns)
    print(f"A grid of {rows} by {columns} chips, and the scenario:")
    print(f"  {arguments.scenario}")
    print("What the head node said, but for what crossed each link:")
    for line in lines:
        if not line.startswith("sent "):
            print(f"  {line}")

    if "job" in arguments.scenario:
        # The chips answer as plain numpy does, after whatever went wrong.
        alone = transformer.Transformer().generate(
            transformer.encode(transformer.PROMPT), transformer.TOKENS
        )
        assert f"tokens {transformer.decode(alone)}" in lines
    else:
        # At every step, each chip that was there reached every other.
        tried = [line for line in lines if ": reached " in line]
        assert tried
        for line in tried:
            reached, _, pairs, *_ = line.split(": reached ")[1].split()
            assert reached == pairs, line
