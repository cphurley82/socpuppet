"""🧦 A scale-up link goes down, twice, and the host mends the fabric.

Four accelerator cards are on a scale-up link, the fast link the cards
share a model across (examples/blade_fabric.py is the first show). Here
it goes wrong in two ways, and the host's software puts it right:

1. The fabric comes up, and the four cards add a tensor up between them.
2. ⚠️ A fault: card 2's link goes down behind the fabric manager's back,
   as a cable knocked loose would take it. 🧵 The manager's `mend()` looks
   at the switch, takes the card out of the fabric, resets the port,
   brings the card back in, and says what it saw and did.
3. On purpose: the manager itself holds card 2's port down, as an
   operator taking a card out for service does. Now `mend()` leaves the
   port alone, and the fabric is ready again without the card. When the
   four try to add up all the same, every run ends saying why.
4. The port is let up. The manager watches for a link to change, mends,
   and the cards add up again.

🎭 The host and each card's firmware are Python scripts, and the switch
is a stand-in that passes every access straight on.
docs/models/scale-up-link.md says what `mend()` does, step by step, and
docs/labs/blade.md walks through this file.

Run it:                    python examples/blade_mend.py
"""

import numpy as np

import socpuppet as sp
from socpuppet.accelerator_program import Program
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_cards,
    bring_up_the_switch,
    scripted_firmware,
    wait_for_an_interrupt,
)
from socpuppet.collectives import (
    Communicator,
    load_together,
    run_together,
)
from socpuppet.errors import CollectiveError
from socpuppet.fabric_manager import hold_port_down

CARDS = 4
# The accelerator ID the fabric manager gives each card, by its number.
IDS = (0x0A, 0x2B, 0x3C, 0x4D)
# The card whose link goes down, which is on the switch's port of the
# same number.
UNLUCKY = 2
# What every card brings to the sum: four 32-bit floats.
PART = np.array([1, 2, 3, 4], dtype=np.float32)

# What the script learns along the way, for printing at the end.
found = {}


def summing(rank):
    """Card `rank`'s program: its input, summed over all four cards."""
    program = Program()
    part = program.input(PART.nbytes)
    program.output(Communicator(program, rank=rank, ids=IDS).all_reduce(part))
    return program


def add_up(cards):
    """The host's steps to load the four programs and run them together."""
    programs = [summing(rank) for rank in range(CARDS)]
    handles = yield from load_together(
        cards, [program.image() for program in programs]
    )
    try:
        return (
            yield from run_together(
                cards,
                handles,
                [PART.tobytes()] * CARDS,
                [program.output_length for program in programs],
            )
        )
    finally:
        # Unloaded, so that the next sum starts from clean cards.
        for card, handle in zip(cards, handles, strict=True):
            yield from card.unload(handle)


def script():
    """What the host does. Each step hands over with `yield from`."""
    cards = yield from bring_up_the_cards()
    switch = yield from bring_up_the_switch()
    fabric = sp.FabricManager(switch, cards, interrupt=wait_for_an_interrupt)

    # 1. All is well.
    yield from fabric.bring_up(IDS)
    found["before"] = yield from add_up(cards)

    # 2. The fault, done behind the fabric manager's back: the script
    #    writes the switch's register itself, as a person at the console
    #    would. Then the manager looks, and says what it saw and did.
    yield from hold_port_down(switch, UNLUCKY)
    found["mend a fault"] = yield from fabric.mend()
    found["after a fault"] = yield from add_up(cards)

    # 3. On purpose: the manager remembers a port it holds down itself,
    #    and leaves it down. A short wait is plenty, since this link is
    #    not coming back until step 4.
    yield from fabric.hold_down(UNLUCKY)
    found["mend a held port"] = yield from fabric.mend(timeout=sp.ms(1))
    found["links"] = yield from fabric.links()
    found["ready"] = yield from fabric.ready()
    try:
        yield from add_up(cards)
    except CollectiveError as failure:
        found["failure"] = failure

    # 4. The port is let up, and its link trains again. The manager
    #    waits for the switch's interrupt, which is its cue to mend.
    yield from fabric.let_up(UNLUCKY)
    found["changed"] = yield from fabric.watch()
    found["mend a link let up"] = yield from fabric.mend()
    found["after"] = yield from add_up(cards)
    found["done"] = True


# Describe the board. Nothing is simulated yet.
board = accelerator(
    host=script,
    cards=CARDS,
    scale_up=True,
    firmware=[scripted_firmware().script for _ in range(CARDS)],
)


def as_floats(outputs):
    """Each card's output as the 32-bit floats it is."""
    return [np.frombuffer(output, dtype=np.float32) for output in outputs]


if __name__ == "__main__":
    board.platform.build()
    board.platform.run_until(lambda: "done" in found, timeout=sp.ms(1000))

    total = as_floats(found["before"])[0]
    print(f"1. The fabric is up, and every card's sum is {total}.")
    print(f"2. Card {UNLUCKY}'s link goes down, behind the manager's back.")
    print("   The fabric manager mends, and says:")
    for event in found["mend a fault"]:
        print(f"     {event}")
    print("   The cards add up again.")
    print(f"3. The manager holds card {UNLUCKY}'s port down, and mends:")
    for event in found["mend a held port"]:
        print(f"     {event}")
    print(f"   The links, by port: {found['links']}. Ready: {found['ready']}.")
    print("   The cards try to add up, and the host's software says:")
    print(f"     {found['failure']}")
    print(f"4. The port is let up. A link changed: {found['changed']}.")
    print("   The fabric manager mends, and says:")
    for event in found["mend a link let up"]:
        print(f"     {event}")
    print(f"   Every card's sum is {as_floats(found['after'])[0]} again.")

    expected = (PART * CARDS).tobytes()
    for when in ("before", "after a fault", "after"):
        assert all(output == expected for output in found[when]), when
