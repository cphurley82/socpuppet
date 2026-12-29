"""🧦 Several programs on one host share one accelerator card.

🎓 An accelerator card costs a lot and is often idle, so several programs
use one at a time, and none need know of the others. For that a card has
channels. A channel is a way to ask the card for things and to be answered,
with an interrupt of its own to say that an answer is there. This card has
three: its control channel, which every card has, and two data channels, one
for each of two users. The users here are called spam and eggs.

One thing to turn, `--scenario`:

- `two users`: spam and eggs each have a program on the card, and run them
  at once. Then spam tries to run eggs's.
- `a user leaves`: eggs goes in the middle of a run, and what it held is free
  again. Then ham comes, and has its channel.
- `no room`: eggs is refused, twice, for two different reasons.
- `reset`: the card is reset while both have a run on it.

🎭 The host is a Python script, and so is the card's firmware, the program
its CPU runs. docs/labs/channels.md walks through this file, and
docs/models/accelerator-card.md#several-users-of-one-card has the whole
story.

Run it:                    python examples/card_users.py
"""

import argparse
import struct
import sys
import textwrap

import numpy as np

import socpuppet as sp
from socpuppet import tensor_operations as ops
from socpuppet.accelerator_host import status_name
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    scripted_firmware,
)
from socpuppet.boards.scripted_host import MSI_BASE

# A user to a data channel.
DATA_CHANNELS = 2
# Every program here takes 32-bit floats: one, or what waits, four.
FLOAT = 4
HALF = struct.pack("<f", 0.5)


def two_users(card, interrupts):
    """Have spam and eggs each run a program of their own, at once."""
    spam = yield from card.open_channel()
    eggs = yield from card.open_channel()
    for name, user in (("the host", card), ("spam", spam), ("eggs", eggs)):
        yield from say_which_interrupt(name, user, interrupts)

    adds_one = yield from spam.load(adding(1))
    adds_ten = yield from eggs.load(adding(10))
    # Both runs are under way before either is waited for.
    spams = yield from spam.execute(adds_one, HALF, FLOAT)
    eggss = yield from eggs.execute(adds_ten, HALF, FLOAT)
    say_the_answer("eggs", (yield from eggs.wait(eggss)), 10.5)
    say_the_answer("spam", (yield from spam.wait(spams)), 1.5)

    print("spam tries to run eggs's program:")
    yield from be_refused(spam.run(adds_ten, HALF, FLOAT), ValueError)


def a_user_leaves(card, interrupts):
    """Have eggs go in the middle of a run, and ham have its channel."""
    spam = yield from card.open_channel()
    adds_one = yield from spam.load(adding(1))
    at_first = yield from say_what_is_held(card, "spam has a program")

    eggs = yield from card.open_channel()
    yield from say_which_interrupt("eggs", eggs, interrupts)
    waits = yield from eggs.load(waiting_for_nobody())
    yield from say_what_is_held(card, "and eggs has one")

    print("ham wants a channel too:")
    yield from be_refused(card.open_channel(), sp.NoChannel)

    yield from eggs.execute(waits, bytes(16), 16)
    # The card takes a moment to start it, and spam's could slip in before.
    yield sp.wait(sp.ms(1))
    spams = yield from spam.execute(adds_one, HALF, FLOAT)
    print("eggs has a run that never ends, with spam's behind it. eggs goes.")
    yield from eggs.close()

    say_the_answer("spam", (yield from spam.wait(spams)), 1.5)
    after = yield from say_what_is_held(card, "eggs has gone")
    assert after == at_first, "Something of eggs's is still on the card."

    ham = yield from card.open_channel()
    yield from say_which_interrupt("ham", ham, interrupts)


def no_room(card, interrupts):
    """Have eggs refused for what spam has, and then for its size."""
    spam = yield from card.open_channel()
    eggs = yield from card.open_channel()
    spams = yield from spam.load(waiting_for_nobody())

    # What matters of it here is that it exports memory. It is never run.
    print("spam's program lets other cards in, and eggs loads one that does:")
    yield from be_refused(eggs.load(waiting_for_nobody()), sp.AcceleratorError)
    yield from spam.unload(spams)
    yield from eggs.load(waiting_for_nobody())
    print("spam unloads its own, and now eggs's is loaded.")

    everything = (yield from card.identify()).memory_size
    print("eggs loads a program as big as the card's whole memory:")
    yield from be_refused(eggs.load(taking(everything)), sp.AcceleratorError)


def reset(card, interrupts):
    """The card is reset under both, and both begin again."""
    users = {"spam": 1, "eggs": 10}
    channels, runs = {}, {}
    for name, number in users.items():
        channels[name] = yield from card.open_channel()
        handle = yield from channels[name].load(adding(number))
        runs[name] = yield from channels[name].execute(handle, HALF, FLOAT)

    yield from card.reset()
    print("Reset, before either has fetched its answer.")
    for name, channel in channels.items():
        print(f"{name} waits for its run:")
        yield from be_refused(channel.wait(runs[name]), sp.ChannelLost)

    print("Each opens a channel again, and loads its program again.")
    for name, number in users.items():
        channel = yield from card.open_channel()
        handle = yield from channel.load(adding(number))
        answer = yield from channel.run(handle, HALF, FLOAT)
        say_the_answer(name, answer, 0.5 + number)


SCENARIOS = {
    "two users": two_users,
    "a user leaves": a_user_leaves,
    "no room": no_room,
    "reset": reset,
}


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

    So it exports some: other cards may reach that part. There is no other
    card here, so a run of it ends only if it is stopped.
    """
    program = sp.Program()
    x = program.input(16)
    mailbox = program.export(16)
    program.wait_for(
        program.part(mailbox, 0, 4), at_least=1, seen=program.scratch(4)
    )
    program.output(x)
    return program.image()


def taking(memory):
    """A program that wants `memory` bytes of the card's to work in."""
    program = sp.Program()
    x = program.input(FLOAT)
    program.step(ops.RELU, [x], x)
    program.output(x)
    program.scratch(memory)
    return program.image()


def say_which_interrupt(name, user, interrupts):
    """Have `user` ask the card who it is, and say which interrupt came."""
    before = len(interrupts())
    yield from user.identify()
    came = sorted(set(interrupts()[before:]))
    print(f"{name} asks the card who it is, and interrupt {came} comes.")


def say_what_is_held(card, when):
    """Say how many programs the card holds, and return that and its memory."""
    identity = yield from card.identify()
    held = identity.memory_size - identity.memory_free
    print(f"{when}: {identity.programs} on the card, in {held} bytes of it.")
    return identity.programs, held


def say_the_answer(name, output, expected):
    """Say what `name` was answered, which has to be `expected`."""
    (answer,) = struct.unpack("<f", output)
    print(f"{name} is answered: {answer}")
    assert answer == expected, f"{name} should have had {expected}."


def be_refused(steps, kind):
    """Do `steps`, which have to raise an error of `kind`, and show it."""
    try:
        yield from steps
    except kind as error:
        what = type(error).__name__
        if isinstance(error, sp.AcceleratorError):
            what += f", status {status_name(error.status)}"
        print(f"  {what}:")
        print(textwrap.indent(textwrap.fill(str(error), 72), "    "))
    else:
        sys.exit("❌ It was done, and should have been refused.")


def show(scenario):
    """Play the scenario on a card of its own."""
    done = []

    def host():
        card = yield from bring_up_the_card()
        yield from scenario(card, interrupts)
        done.append(scenario)

    # With `trace`, the board writes down all that the card sends its host.
    board = accelerator(
        host=host,
        firmware=scripted_firmware().script,
        channels=DATA_CHANNELS,
        trace=True,
    )

    def interrupts():
        """The number of each interrupt so far.

        🎓 On PCIe an interrupt is a write, of its number, to an address the
        host listens at.
        """
        return [
            int.from_bytes(record.data, "little")
            for record in board.platform.trace
            if record.command == "write" and record.address == MSI_BASE
        ]

    board.platform.build()
    # The card never stops by itself, so run until the host has.
    board.platform.run_until(lambda: done, timeout=sp.s(20))
    if not done:
        sys.exit("❌ The host did not get to the end of its script.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scenario", choices=SCENARIOS, default="two users")
    show(SCENARIOS[parser.parse_args().scenario])
