"""🧦 Four accelerator cards join a scale-up link and add a tensor together.

🎓 A blade is one server of an AI rack: a host CPU, a few accelerator
cards on PCIe beneath it, and a switch that joins the cards' own fast
link, the scale-up link, so that they can share one model between them
without the host in the way. This is the smallest show of that link at
work, in four acts:

1. A program that uses the link is refused: the fabric is not up yet.
2. 🧵 The host's fabric manager brings the fabric up: it finds which card
   is on which of the switch's ports, gives each card an accelerator ID,
   and writes the switch's routes.
3. The four cards add a tensor up between them (an all-reduce), each
   sending its part to the other three across the link.
4. The switch says what each card sent.

Three things here are stand-ins. 🎭 The host is a Python script. 🎭 Each
card's firmware is a Python script too, where a real card runs Zephyr.
🎭 The switch passes every access straight on, with no latency and no
flow control. docs/scale-up.md has the whole picture, and
docs/labs/blade.md walks through this file.

Run it:                    python examples/blade_fabric.py
"""

import numpy as np

import socpuppet as sp
from socpuppet.accelerator_program import Program
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_cards,
    bring_up_the_switch,
    scripted_firmware,
)
from socpuppet.collectives import (
    Communicator,
    load_together,
    run_together,
)
from socpuppet.errors import FabricNotReady

CARDS = 4
# The accelerator ID the fabric manager gives each card, by its number.
# Any four different IDs do: an ID is the card's address on the link.
IDS = (0x0A, 0x2B, 0x3C, 0x4D)
# What each card brings to the sum: four 32-bit floats.
PARTS = [
    np.array([1, 2, 3, 4], dtype=np.float32),
    np.array([10, 20, 30, 40], dtype=np.float32),
    np.array([100, 200, 300, 400], dtype=np.float32),
    np.array([1000, 2000, 3000, 4000], dtype=np.float32),
]

# What the script learns along the way, for printing at the end.
found = {}


def summing(rank):
    """Card `rank`'s program: its input, summed over all four cards.

    A rank is a card's place in the group, from 0. The `Communicator`
    writes the steps that cross the link into the program.
    """
    program = Program()
    part = program.input(PARTS[rank].nbytes)
    program.output(Communicator(program, rank=rank, ids=IDS).all_reduce(part))
    return program


def script():
    """What the host does. Each step hands over with `yield from`."""
    # The host finds the cards and the switch on its PCIe bus, as it
    # would find any device. Nothing has crossed the scale-up link yet.
    cards = yield from bring_up_the_cards()
    switch = yield from bring_up_the_switch()
    fabric = sp.FabricManager(switch, cards)
    programs = [summing(rank) for rank in range(CARDS)]

    # 1. Too early: the runtime will not load a program that uses the
    #    link until the fabric manager has marked the fabric ready.
    try:
        yield from cards[0].load(programs[0].image())
    except FabricNotReady as refusal:
        found["refusal"] = refusal

    # 2. Bring the fabric up, and ask each card who it is now.
    yield from fabric.bring_up(IDS)
    found["cards"] = []
    for card in cards:
        found["cards"].append((yield from card.identify()))
    found["ready"] = yield from fabric.ready()

    # 3. Load each card's program, and run the four together: every card
    #    is sent its program before any is waited for, so they load at the
    #    same time, and every run is started before any is waited for,
    #    since each waits for the others' parts.
    handles = yield from load_together(
        cards, [program.image() for program in programs]
    )
    found["sums"] = yield from run_together(
        cards,
        handles,
        [part.tobytes() for part in PARTS],
        [program.output_length for program in programs],
    )

    # 4. What the switch counted.
    found["traffic"] = yield from fabric.traffic()


# Describe the board. Nothing is simulated yet.
board = accelerator(
    host=script,
    cards=CARDS,
    scale_up=True,
    firmware=[scripted_firmware().script for _ in range(CARDS)],
)

if __name__ == "__main__":
    board.platform.build()
    board.platform.run_until(lambda: "traffic" in found, timeout=sp.ms(1000))

    print("1. Before the fabric is up, the runtime refuses the program:")
    print(f"   {found['refusal']}")
    print("2. The fabric manager brought the fabric up:")
    for number, card in enumerate(found["cards"]):
        print(
            f"   card {number}: serial number {card.serial_number}, on the "
            f"switch's port {card.switch_port}, accelerator ID "
            f"{card.accelerator_id:#04x}"
        )
    print(f"   The switch says the fabric is ready: {found['ready']}.")
    print("3. Each card's sum of the four parts:")
    for number, output in enumerate(found["sums"]):
        print(f"   card {number}: {np.frombuffer(output, dtype=np.float32)}")
    print("4. What each card sent across the link, as the switch counted:")
    for number, sent in enumerate(found["traffic"]):
        print(
            f"   card {number}: {sent.writes} writes, {sent.atomics} "
            f"atomics, {sent.reads} reads, {sent.bytes} bytes"
        )

    expected = sum(PARTS).tobytes()
    assert all(output == expected for output in found["sums"])
