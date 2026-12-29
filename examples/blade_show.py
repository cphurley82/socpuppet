"""🧦 The whole blade answers a prompt, on as many cores as you give it.

🎓 A blade is one server of an AI rack: a host CPU, accelerator cards on
PCIe beneath it, and a switch that joins the cards' own fast link, the
scale-up link. This one has a host, four cards and the switch, six SoCs
in all (`socpuppet.boards.blade`), and a small transformer (a toy
language model) split across the four cards. The host brings the fabric
up, has the cards answer a prompt eight letters long, and says on its
console what happened: the answer, and what each card sent across the
link.

Four things to turn:

- `--split`: how the model is shared out. Tensor parallel gives every
  card a quarter of every layer, so the cards talk at every layer;
  pipeline parallel gives each card whole layers, so each talks once.
- `--cores`: how many of this machine's cores the six SoCs are shared
  out among. SystemC runs on one thread, so each core is a process of
  its own, and the links between them cross a socket.
- `--scenario`: something to go wrong, which the host's software mends:
  one of "link down", "card reset", "card reset mid-job",
  "route to nobody" and "late card".
- `--two-users`: each card has two data channels, one for each of two
  users of it. One asks the model split across the cards, and the other,
  at the same time, the whole model on card 2 alone. A scenario has one
  user, so it is one or the other.

🎭 The host is a Python script, each card's firmware is a Python script,
and the switch is a stand-in that passes every access straight on.
docs/blade.md has the whole story, and docs/labs/blade.md walks through
this file.

Run it:                    python examples/blade_show.py
"""

import argparse

import socpuppet as sp
from socpuppet.blade_scenarios import SCENARIOS
from socpuppet.boards.blade import SPLITS, blade


def the_host_is_done(transcript):
    """Whether the host has said its last line."""
    return any(line.text == "done" for line in transcript.lines)


def show(split, cores, scenario=None, two_users=False):
    """Run the blade, and return where it was placed and what the host said.

    The placement is a line for each process, naming the SoCs it held; what
    the host said is a line each.
    """
    run = sp.run_on_cores(
        blade,
        cores=cores,
        until=the_host_is_done,
        split=split,
        scenario=scenario,
        channels=2 if two_users else 0,
    )
    placement = [
        f"process {number}: {', '.join(socs)}"
        for number, socs in enumerate(run.placement)
    ]
    return placement, [line.text for line in run.transcript.lines]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--split", choices=SPLITS, default="tensor parallel")
    parser.add_argument("--cores", type=int, default=2)
    turns = parser.add_mutually_exclusive_group()
    turns.add_argument("--scenario", choices=SCENARIOS, default=None)
    turns.add_argument("--two-users", action="store_true")
    arguments = parser.parse_args()

    placement, lines = show(
        arguments.split,
        arguments.cores,
        arguments.scenario,
        arguments.two_users,
    )
    for line in placement + lines:
        print(line)

    # However it was split, placed, troubled and shared, the cards answer
    # the same eight letters: a second user's line ends with its own.
    answers = [line for line in lines if line.startswith("tokens ")]
    besides = [line for line in lines if line.startswith("beside ")]
    assert answers, "The host said no answer."
    assert len(besides) == arguments.two_users, lines
    assert len({line.split()[-1] for line in answers + besides}) == 1, lines
