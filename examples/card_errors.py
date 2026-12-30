"""🧦 Things go wrong inside an accelerator card, and its host finds out.

🎓 A card is a computer of its own, and parts of it fail: a bit of its memory
flips, a cable is pulled out, its firmware has a bug. A card made for a
datacentre counts what goes wrong, sorts it by who has to stop for it, and
tells its host. Real errors never come while anyone is watching, so here 🧵
Python has them happen, and prints what the host's software made of each.

Two things to turn:

- `--scenario`: what goes wrong. Two users, spam and eggs, share the card.
  - `corrected`: a flipped bit that the memory flips back.
  - `contained`: spam's program goes bad, and eggs's does not.
  - `storm`: a thousand corrected errors at once.
  - `death`: an error the card cannot go on from.
  - `keeps dying`: the same, again and again.
  - `hang`: the firmware is stuck, and says nothing. It needs `--real`.
  - `link`: the link to another card goes down under spam's run.
- `--real`: the card has a RISC-V CPU, which runs the real ROM, loader and
  Zephyr firmware. 🎭 Without it a Python script stands in for all three.

docs/labs/card-errors.md walks through this file, and
docs/models/card-errors.md has the whole story.

Run it:                    python examples/card_errors.py

`--real` finds the programs as `socpuppet.images` finds any: in
SOCPUPPET_FIRMWARE_DIR, in build/firmware in a checkout, or else fetched
into your cache the first time. With none to be had the example says so and
counts as not run, unless SOCPUPPET_REQUIRE_FIRMWARE is set, as it is in CI,
where that is a failure.
"""

import argparse
import struct
import sys
import textwrap
from typing import NamedTuple

import numpy as np
from card_boot import the_real_programs

import socpuppet as sp
from socpuppet import tensor_operations as ops
from socpuppet.accelerator_boot import name_of
from socpuppet.boards.accelerator import (
    ENGINE_BASE,
    MEMORY_BASE,
    accelerator,
    bring_up_the_card,
    bring_up_the_cards,
    bring_up_the_switch,
    card_registers,
    scripted_firmware,
    scripted_images,
)
from socpuppet.boards.boot import from_host
from socpuppet.boards.cpu_kit import SRAM_BASE
from socpuppet.regs import accelerator_rings, tensor_engine

# A user to a data channel.
DATA_CHANNELS = 2
# Every program here takes 32-bit floats: one, or what waits, four.
FLOAT = 4
HALF = struct.pack("<f", 0.5)

# Two addresses in the card's memory, from its start: the firmware keeps its
# own notes at the bottom, and nobody has anything half way up.
THE_FIRMWARES = 0x10
NOBODYS = 0x80_0000
STORM = 1000

# What hangs a CPU: the RISC-V instruction, two bytes of it, that jumps to
# itself. The firmware is about 20 KB, at the start of the CPU's own memory.
JUMP_TO_ITSELF = bytes.fromhex("01a0")
MOST_OF_THE_FIRMWARE = 16 * 1024


class Rig(NamedTuple):
    """What a scenario has to work with."""

    #: The card as its host sees it: 🧵 the runtime's.
    card: sp.Card
    #: The card as whoever built it sees it, from inside.
    inside: object
    platform: sp.Platform


def corrected(rig):
    """The memory puts one bit right, in the middle of spam's work."""
    spam = yield from rig.card.open_channel()
    adds_one = yield from spam.load(adding(1))

    rig.inside.memory_errors.inject(NOBODYS, corrected=True)
    say_the_answer("spam", (yield from spam.run(adds_one, HALF, FLOAT)), 1.5)
    yield from say_the_errors(rig.card)


def contained(rig):
    """Spam's program goes bad beside eggs's, and is loaded again."""
    spam = yield from rig.card.open_channel()
    eggs = yield from rig.card.open_channel()
    adds_ten = yield from eggs.load(adding(10))
    adds_one = yield from spam.load(adding(1))
    say_the_answer("spam", (yield from spam.run(adds_one, HALF, FLOAT)), 1.5)

    address = where_the_last_run_was(rig)
    rig.inside.memory_errors.inject(address, corrected=False)
    print(f"Two bits flip in spam's program, at {address:#x}.")
    print("spam runs it again:")
    yield from fail(spam.run(adds_one, HALF, FLOAT), sp.CardMemoryError)
    say_the_answer("eggs", (yield from eggs.run(adds_ten, HALF, FLOAT)), 10.5)

    yield from spam.unload(adds_one)
    adds_one = yield from spam.load(adding(1))
    print("spam loads it again.")
    say_the_answer("spam", (yield from spam.run(adds_one, HALF, FLOAT)), 1.5)
    yield from say_the_errors(rig.card)


def storm(rig):
    """Far more errors than there is room for records of."""
    for _ in range(STORM):
        rig.inside.memory_errors.inject(NOBODYS, corrected=True)
    yield sp.wait(sp.ms(100))
    errors = yield from rig.card.errors()
    print(f"{STORM} corrected errors at once, and the card has counted:")
    print(f"  corrected, in the memory: {errors.counts.memory.corrected}")
    print(f"  with a record: {len(errors.records)}")
    print(f"  with none: {errors.events_lost}")

    rig.inside.memory_errors.inject(NOBODYS, corrected=True)
    yield sp.wait(sp.ms(1))
    errors = yield from rig.card.errors()
    print("One more, now that the host has read the records:")
    print(f"  {errors.records[-1]}")


def death(rig):
    """The card dies under both of its users, and they begin again."""
    spam = yield from rig.card.open_channel()
    eggs = yield from rig.card.open_channel()
    yield from eggs.load(adding(10))
    waits = yield from spam.load(waiting_for_nobody())
    job = yield from spam.execute(waits, bytes(16), 16)

    rig.inside.memory_errors.inject(THE_FIRMWARES, corrected=False)
    print("Two bits flip where the firmware keeps its own notes.")
    yield sp.wait(sp.ms(1))
    yield from say_what_the_card_says(rig)
    print("spam waits for its run:")
    yield from fail(spam.wait(job), sp.ChannelLost)
    print("eggs, which had none, asks the card who it is:")
    yield from fail(eggs.identify(), sp.ChannelLost)

    yield from begin_again(rig.card)
    yield from say_the_errors(rig.card)


def keeps_dying(rig):
    """The card dies as often as its host brings it back."""
    while True:
        rig.inside.memory_errors.inject(THE_FIRMWARES, corrected=False)
        yield sp.wait(sp.ms(1))
        try:
            yield from rig.card.recover()
        except sp.CardKeepsDying as error:
            show_the_error(error)
            break
        print("The card died, and is up again.")

    # The memory is let be, as if somebody had seen to it.
    yield from rig.card.reset()
    print("Somebody resets it, and this time it lives.")
    yield from begin_again(rig.card)
    yield from say_the_errors(rig.card)


def hang(rig):
    """The firmware goes round and round, and the watchdog notices."""
    spam = yield from rig.card.open_channel()
    stuck = JUMP_TO_ITSELF * (MOST_OF_THE_FIRMWARE // len(JUMP_TO_ITSELF))
    rig.platform.poke(SRAM_BASE, stuck, via=rig.inside.cpu.socket)
    hung_at = rig.platform.time
    print("The firmware is stuck. spam asks the card who it is:")
    yield from fail(spam.identify(), sp.ChannelLost)
    waited = (rig.platform.time - hung_at) / sp.ms(1)
    print(f"That took {waited:.0f} ms of simulated time.")

    yield from begin_again(rig.card)
    yield from say_the_errors(rig.card)


def link(rig, switch, cards):
    """The card's link to another goes down in the middle of a run."""
    fabric = sp.FabricManager(switch, cards)
    yield from fabric.bring_up(IDS)
    spam = yield from rig.card.open_channel()
    waits = yield from spam.load(waiting_for_nobody())
    job = yield from spam.execute(waits, bytes(16), 16)
    yield sp.wait(sp.ms(1))

    print("spam's run waits for card 1, and card 0's cable is pulled out.")
    yield from fabric.hold_down(0)
    yield from fail(spam.wait(job), sp.AcceleratorError)
    for number, card in enumerate(cards):
        print(f"Card {number}:")
        yield from say_the_errors(card)


SCENARIOS = {
    "corrected": corrected,
    "contained": contained,
    "storm": storm,
    "death": death,
    "keeps dying": keeps_dying,
    "hang": hang,
    "link": link,
}
# The name each of the two linked cards has on the link.
IDS = (0x0A, 0x2B)


def adding(number):
    """A program that adds `number` to the float it is given."""
    program = sp.Program()
    x = program.input(FLOAT)
    more = program.constant(np.array([number], dtype="<f4"))
    y = program.scratch(FLOAT)
    program.step(ops.ADD, [x, more], y, parameters=(1, 1))
    program.output(y)
    return program.image()


def waiting_for_nobody():
    """A program that waits for another card to write in its memory.

    None does, so a run of it ends only if something goes wrong.
    """
    program = sp.Program()
    x = program.input(16)
    mailbox = program.export(16)
    program.wait_for(
        program.part(mailbox, 0, 4), at_least=1, seen=program.scratch(4)
    )
    program.output(x)
    return program.image()


def where_the_last_run_was(rig):
    """An address in the memory of the program that the card ran last.

    The engine's registers have where it was given that program's steps. The
    host cannot see those: this looks from inside, as a debugger does.
    """
    steps = ENGINE_BASE + tensor_engine.LIST_ADDRESS
    return rig.platform.peek32(steps, via=rig.inside.cpu.socket) - MEMORY_BASE


def begin_again(card):
    """Have a user open a channel, load a program and run it."""
    spam = yield from card.open_channel()
    adds_one = yield from spam.load(adding(1))
    print("spam opens a channel again, and loads a program.")
    say_the_answer("spam", (yield from spam.run(adds_one, HALF, FLOAT)), 1.5)


def say_the_answer(name, output, expected):
    """Say what `name` was answered, which has to be `expected`."""
    (answer,) = struct.unpack("<f", output)
    print(f"{name} is answered: {answer}")
    assert answer == expected, f"{name} should have had {expected}."


def say_the_errors(card):
    """Say what the host has of the card's errors: records, and counts."""
    errors = yield from card.errors()
    print("The card has said:")
    for record in errors.records:
        print(f"  {record}")
    if not errors.records:
        print("  nothing")
    print(f"  counted since its last reset: {errors.counts.total}")
    print(f"  counted in all: {errors.totals.total}")


def say_what_the_card_says(rig):
    """Say what is in the register that tells a dead card from a live one."""
    fatal = yield sp.read32(card_registers(0) + accelerator_rings.FATAL)
    print(f"The card's FATAL register says {name_of(fatal, 'FATAL_')}.")


def fail(steps, kind):
    """Do `steps`, which have to raise an error of `kind`, and show it."""
    try:
        yield from steps
    except kind as error:
        show_the_error(error)
    else:
        sys.exit("❌ It was done, and should have failed.")


def show_the_error(error):
    """What the host's software raised, and what it says."""
    print(f"  {type(error).__name__}:")
    for line in str(error).splitlines():
        print(textwrap.indent(textwrap.fill(line, 72), "    "))


def show(scenario, *, good, rom=None):
    """Play the scenario on a card of its own, with `good` images to hand.

    `rom` is the real ROM's program, or None for a card with the stand-in.
    """
    done = []
    cards = 2 if scenario is link else 1

    def host():
        if scenario is link:
            both = yield from bring_up_the_cards(images=good)
            switch = yield from bring_up_the_switch()
            rig = Rig(both[0], board.card, board.platform)
            yield from link(rig, switch, both)
        else:
            card = yield from bring_up_the_card(images=good)
            yield from scenario(Rig(card, board.card, board.platform))
        done.append(scenario)

    board = accelerator(
        host=host,
        cards=cards,
        scale_up=scenario is link,
        firmware=(
            [scripted_firmware().script for _ in range(cards)]
            if rom is None
            else None
        ),
        boot=from_host,
        channels=DATA_CHANNELS,
        errors=True,
    )
    board.platform.build()
    if rom is not None:
        for card in board.cards:
            board.platform.load_elf(rom, via=card.cpu.socket)

    # The card never stops by itself, so run until the host has.
    board.platform.run_until(lambda: done, timeout=sp.s(20))
    if not done:
        sys.exit("❌ The host did not get to the end of its script.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scenario", choices=SCENARIOS, default="corrected")
    parser.add_argument("--real", action="store_true")
    arguments = parser.parse_args()
    if arguments.scenario == "hang" and not arguments.real:
        parser.error(
            "a script cannot stand in for firmware that hangs, since there is "
            "no CPU for the watchdog to notice. Add --real."
        )

    programs = (
        the_real_programs() if arguments.real else {"good": scripted_images()}
    )
    show(SCENARIOS[arguments.scenario], **programs)
