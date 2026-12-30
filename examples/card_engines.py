"""🧦 Two workloads run on one accelerator card at once, an engine to each.

🎓 An engine is the part of an accelerator card that does the arithmetic, and
a real card has several. A user of the card loads a program and then
activates it: the card sets an idle engine aside for it, and until the
program is deactivated no other work gets in its way. The card here has two
engines and three users, called spam, eggs and ham:

1. spam and eggs each activate a program and have an engine. ham asks for
   one too, and is told that there is none.
2. spam's run starts first, and waits for a word from another card. eggs's
   three runs start after it and are over before it is.
3. The word comes, and spam's run is over too. eggs deactivates its program,
   and now ham has an engine.

🎭 Three things here are stand-ins, simplified models. The host is a Python
script, and so is each card's firmware. And the engines do their arithmetic in
no simulated time: only a step that waits for another card takes any, which
is why spam's program has one. docs/models/card-engines.md has the whole
story.

Run it:                    python examples/card_engines.py
"""

import struct
import sys
import textwrap

import numpy as np

import socpuppet as sp
from socpuppet import tensor_operations as ops
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_cards,
    bring_up_the_switch,
    scripted_firmware,
)

# The users' card, and the one whose word spam's program waits for: what each
# is called on the link between them.
THE_CARD, THE_OTHER = 0x0A, 0x2B
# Every program here takes one 32-bit float and answers with one.
FLOAT = 4


def script():
    """What the host does. Each step hands over with `yield from`."""
    card, other = yield from bring_up_the_cards()
    fabric = sp.FabricManager((yield from bring_up_the_switch()), [card, other])
    yield from fabric.bring_up((THE_CARD, THE_OTHER))
    spam = yield from card.open_channel()
    eggs = yield from card.open_channel()
    ham = yield from card.open_channel()

    print("1. Who has an engine")
    yield from say_which_are_idle(card)
    spams = yield from spam.activate(
        (yield from spam.load(adding(1, waits=True)))
    )
    print(f"   spam's program has engine {spams.engines[0]}.")
    eggss = yield from eggs.activate((yield from eggs.load(adding(10))))
    print(f"   eggs's program has engine {eggss.engines[0]}.")
    yield from say_which_are_idle(card)
    hams = yield from ham.load(adding(100))
    try:
        yield from ham.activate(hams)
    except sp.NoEngine as refusal:
        print("   ham asks for one, and is told NoEngine:")
        print(textwrap.indent(textwrap.fill(str(refusal), 70), "     "))
    else:
        sys.exit("❌ ham has an engine, and there should be none left.")

    print("2. Two runs at once")
    began = now()
    spams_run = yield from spam.execute(spams, a_float(0.5), FLOAT)
    say_when(began, "spam's run is sent. It waits for the other card.")
    for number in (0.5, 1.5, 2.5):
        # eggs has something to ask every 10 µs.
        yield sp.wait(sp.us(10))
        answer = yield from eggs.run(eggss, a_float(number), FLOAT)
        say_when(began, f"eggs has {number} + 10 = {value_of(answer)}.")
    if (yield from spam.finished(spams_run)):
        sys.exit("❌ spam's run is over, and nobody has sent it its word.")
    say_when(began, "spam's run is still under way.")

    print("3. The word comes")
    sends = yield from other.load(sending_the_word())
    yield from other.run(sends, bytes(FLOAT), FLOAT)
    say_when(began, "The other card has sent it.")
    answer = yield from spam.wait(spams_run)
    say_when(began, f"spam has 0.5 + 1 = {value_of(answer)}.")
    yield from eggs.deactivate(eggss)
    hams = yield from ham.activate(hams)
    print(
        f"   eggs deactivates its program. ham's has engine {hams.engines[0]}."
    )

    yield from card.close()
    done.append(True)


def adding(number, *, waits=False):
    """A program that adds `number` to the float it is given.

    One that `waits` first waits until another card has added to a word that
    it exports, that is, lets other cards reach.
    """
    program = sp.Program()
    x = program.input(FLOAT)
    if waits:
        word = program.export(4)
        program.wait_for(word, at_least=1, seen=program.scratch(4))
    more = program.constant(np.array([number], dtype="<f4"))
    y = program.scratch(FLOAT)
    program.step(ops.ADD, [x, more], y, parameters=(1, 1))
    program.output(y)
    return program.image()


def sending_the_word():
    """A program for the other card: it adds 1 to the word spam waits for."""
    program = sp.Program()
    x = program.input(FLOAT)
    word = program.peer(THE_CARD, 0, 4)
    program.atomic_add(word, 1, old=program.scratch(4))
    program.output(x)
    return program.image()


def say_which_are_idle(card):
    """Say how many of the card's engines are idle, as it says itself."""
    identity = yield from card.identify()
    count, idle = identity.engines, identity.idle_engines
    print(f"   The card has {count} engines, and {idle} of them are idle.")


def say_when(began, what):
    """Say `what`, and how long after `began` it is, in simulated time."""
    print(f"   {(now() - began) / sp.us(1):5.1f} µs  {what}")


def now():
    """The simulated time."""
    return board.platform.time


def a_float(number):
    """`number` as the card takes it."""
    return struct.pack("<f", number)


def value_of(output):
    """The number in a program's output."""
    return struct.unpack("<f", output)[0]


done = []

# Describe the board. Nothing is simulated yet.
board = accelerator(
    host=script,
    cards=2,
    channels=3,
    engines=2,
    scale_up=True,
    firmware=[scripted_firmware().script for _ in range(2)],
)

if __name__ == "__main__":
    board.platform.build()
    # A card never stops by itself, so run until the host has.
    board.platform.run_until(lambda: done, timeout=sp.s(1))
    if not done:
        sys.exit("❌ The host did not get to the end of its script.")
