"""🧦 Four cards with no flash, booted by their host, and one that will not.

An accelerator card need not keep its firmware. These four have no flash,
the memory that remembers a program with the power off, so each starts in a
small program in its ROM and waits: the host hands it the rest, at the start
and again after every reset. In four acts:

1. The host boots the four cards, brings their fabric up (the scale-up link
   they share a model across), and they add a tensor up between them.
2. ⚠️ Card 2 is reset behind the host's back. 🧵 The fabric manager's
   `mend_until_whole()` finds it, boots it and brings it back in.
3. ⚠️ The host's copy of the firmware is damaged, and then card 2 is reset.
   The card refuses to run it. The manager mends the fabric for the other
   three and says which card is out and why, and the three add up.
4. The copy is mended. The next mend boots the card, and the four add up.

🎭 The host is a Python script, and so is what plays each card's ROM, its
loader and its firmware. docs/blade.md says what a card that will not boot
does to a blade, and docs/labs/blade.md walks through this file.

Run it:                    python examples/blade_boot.py
"""

import numpy as np

import socpuppet as sp
from socpuppet.accelerator_host import reset_through_its_register
from socpuppet.accelerator_program import Program
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_cards,
    bring_up_the_switch,
    card_registers,
    scripted_firmware,
    scripted_images,
    wait_for_an_interrupt,
)
from socpuppet.boards.boot import from_host
from socpuppet.collectives import (
    Communicator,
    load_together,
    run_together,
)

CARDS = 4
# The accelerator ID the fabric manager gives each card, by its number.
IDS = (0x0A, 0x2B, 0x3C, 0x4D)
# The card that is reset.
UNLUCKY = 2
# What every card brings to the sum: four 32-bit floats.
PART = np.array([1, 2, 3, 4], dtype=np.float32)

# What the host has to boot a card with, by now. A real host's are files.
on_the_host = {"images": scripted_images()}

# What the script learns along the way, for printing at the end.
found = {}


def damaged(images):
    """`images`, with one bit of the firmware's last byte turned over."""
    firmware = images.firmware[:-1] + bytes([images.firmware[-1] ^ 1])
    return images._replace(firmware=firmware)


def add_up(cards, ids):
    """The host's steps to have `cards`, whose IDs are `ids`, add up."""
    programs = []
    for rank in range(len(cards)):
        program = Program()
        part = program.input(PART.nbytes)
        together = Communicator(program, rank=rank, ids=ids)
        program.output(together.all_reduce(part))
        programs.append(program)
    handles = yield from load_together(
        cards, [program.image() for program in programs]
    )
    outputs = yield from run_together(
        cards,
        handles,
        [PART.tobytes()] * len(cards),
        [program.output_length for program in programs],
    )
    # Unloaded, so that the next sum starts from clean cards.
    for card, handle in zip(cards, handles, strict=True):
        yield from card.unload(handle)
    return [np.frombuffer(output, dtype=np.float32) for output in outputs]


def script():
    """What the host does. Each step hands over with `yield from`."""
    # 1. `images` is a function, so that it is asked again at each boot.
    cards = yield from bring_up_the_cards(images=lambda: on_the_host["images"])
    found["log"] = cards[0].boot_log
    switch = yield from bring_up_the_switch()
    fabric = sp.FabricManager(switch, cards, interrupt=wait_for_an_interrupt)
    yield from fabric.bring_up(IDS)
    found["at first"] = yield from add_up(cards, IDS)

    # 2. The fault, done behind the runtime's and the manager's backs.
    unlucky = card_registers(UNLUCKY)
    yield from reset_through_its_register(unlucky)
    found["mend"] = yield from fabric.mend_until_whole()
    found["after a reset"] = yield from add_up(cards, IDS)

    # 3. The same again, with a bad copy of the firmware on the host.
    good = on_the_host["images"]
    on_the_host["images"] = damaged(good)
    yield from reset_through_its_register(unlucky)
    try:
        yield from fabric.mend_until_whole()
    except sp.CardsDidNotBoot as failure:
        found["failure"] = failure
    others = [number for number in range(CARDS) if number != UNLUCKY]
    found["without it"] = yield from add_up(
        [cards[number] for number in others], [IDS[number] for number in others]
    )

    # 4. A good copy again. Every mend tries a card that did not boot.
    on_the_host["images"] = good
    found["mend again"] = yield from fabric.mend_until_whole()
    found["at last"] = yield from add_up(cards, IDS)
    found["done"] = True


# Describe the board. Nothing is simulated yet.
board = accelerator(
    host=script,
    cards=CARDS,
    scale_up=True,
    firmware=[scripted_firmware().script for _ in range(CARDS)],
    boot=from_host,
)


if __name__ == "__main__":
    board.platform.build()
    board.platform.run_until(lambda: "done" in found, timeout=sp.s(10))

    print("1. The host boots the four cards. What card 0 said as it booted:")
    print("  ", found["log"].strip().replace("\n", "\n   "))
    print(f"   {CARDS} cards add up: {found['at first'][0]}")

    print(f"2. Card {UNLUCKY} is reset. What the fabric manager saw and did:")
    for event in found["mend"]:
        print(f"   {event}")
    print(f"   {CARDS} cards add up: {found['after a reset'][0]}")

    print("3. The host's firmware is damaged, and the card is reset:")
    refusal = found["failure"].errors[UNLUCKY]
    print(f"   card {UNLUCKY} refused the {refusal.image}. It said:")
    print("  ", refusal.boot_log.strip().replace("\n", "\n   "))
    print(f"   {CARDS - 1} cards add up: {found['without it'][0]}")

    print("4. The firmware is mended, and the fabric after it:")
    for event in found["mend again"]:
        print(f"   {event}")
    print(f"   {CARDS} cards add up: {found['at last'][0]}")

    for name, cards in (
        ("at first", CARDS),
        ("after a reset", CARDS),
        ("without it", CARDS - 1),
        ("at last", CARDS),
    ):
        assert len(found[name]) == cards
        assert all((total == cards * PART).all() for total in found[name])
