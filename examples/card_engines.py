"""🧦 Two workloads run on one accelerator card at once, an engine to each.

🎓 An engine is the part of an accelerator card that does the arithmetic, and
a real card has several. A user of the card loads a program and then
activates it: the card sets an idle engine aside for it, and until the
program is deactivated no other work gets in its way. The card here has two
engines and three users, called spam, eggs and ham.

One thing to turn, `--scenario`:

- `an engine each`: spam and eggs each activate a program and have an engine,
  and ham is told that there is none. spam's run starts first, and waits for
  a word from another card. eggs's three runs start after it and are over
  before it is. Then eggs deactivates its program, and ham has an engine.
- `an engine fails`: eggs's program has a step that no engine can do. The card
  says which engine it was, and spam's run on the other never notices.

🎭 Three things here are stand-ins, simplified models. The host is a Python
script, and so is each card's firmware. And the engines do their arithmetic in
no simulated time: only a step that waits for another card takes any, which
is why spam's program has one.

docs/labs/card-engines.md walks through this file, and
docs/models/card-engines.md has the whole story.

Run it:                    python examples/card_engines.py
"""

import argparse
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
# A number that is no operation of the engine's.
NO_SUCH_OPERATION = 0xFF


def an_engine_each(card, other, now):
    """Two users have an engine each, and a third asks for one.

    `now()` is the simulated time.
    """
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

    def say_when(what):
        """Say `what`, and how long after `began` it is."""
        print(f"   {(now() - began) / sp.us(1):5.1f} µs  {what}")

    spams_run = yield from spam.execute(spams, a_float(0.5), FLOAT)
    say_when("spam's run is sent. It waits for the other card.")
    for number in (0.5, 1.5, 2.5):
        # eggs has something to ask every 10 µs.
        yield sp.wait(sp.us(10))
        answer = yield from eggs.run(eggss, a_float(number), FLOAT)
        say_when(f"eggs has {number} + 10 = {value_of(answer)}.")
    if (yield from spam.finished(spams_run)):
        sys.exit("❌ spam's run is over, and nobody has sent it its word.")
    say_when("spam's run is still under way.")

    print("3. The word comes")
    yield from send_the_word(other)
    say_when("The other card has sent it.")
    answer = yield from spam.wait(spams_run)
    say_when(f"spam has 0.5 + 1 = {value_of(answer)}.")
    yield from eggs.deactivate(eggss)
    hams = yield from ham.activate(hams)
    print(
        f"   eggs deactivates its program. ham's has engine {hams.engines[0]}."
    )


def an_engine_fails(card, other, _now):
    """One user's engine is given a step it cannot do, beside another's run."""
    spam = yield from card.open_channel()
    eggs = yield from card.open_channel()
    spams = yield from spam.activate(
        (yield from spam.load(adding(1, waits=True)))
    )
    print(f"spam's program has engine {spams.engines[0]}.")
    eggss = yield from eggs.activate((yield from eggs.load(broken())))
    print(f"eggs's program has engine {eggss.engines[0]}.")

    spams_run = yield from spam.execute(spams, a_float(0.5), FLOAT)
    print("spam's run is sent. It waits for the other card.")
    print("eggs runs its program, and is told:")
    try:
        yield from eggs.run(eggss, a_float(0.5), FLOAT)
    except sp.AcceleratorError as error:
        print(textwrap.indent(textwrap.fill(str(error), 70), "  "))
    else:
        sys.exit("❌ The engine did a step that there is not.")
    print("The card has said:")
    for record in (yield from card.errors()).records:
        print(f"  {record}")

    yield from eggs.deactivate(eggss)
    eggss = yield from eggs.activate((yield from eggs.load(adding(10))))
    answer = yield from eggs.run(eggss, a_float(0.5), FLOAT)
    print(
        f"eggs loads a better one, which has engine {eggss.engines[0]}: "
        f"0.5 + 10 = {value_of(answer)}."
    )
    yield from send_the_word(other)
    answer = yield from spam.wait(spams_run)
    print(f"The word comes, and spam has 0.5 + 1 = {value_of(answer)}.")


SCENARIOS = {
    "an engine each": an_engine_each,
    "an engine fails": an_engine_fails,
}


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


def broken():
    """A program whose second step, step 1, no engine can do."""
    program = sp.Program()
    x = program.input(FLOAT)
    y = program.scratch(FLOAT)
    program.step(ops.RELU, [x], y)
    program.step(NO_SUCH_OPERATION, [y], x)
    program.output(x)
    return program.image()


def send_the_word(other):
    """Have the other card add 1 to the word that spam's program waits for."""
    program = sp.Program()
    x = program.input(FLOAT)
    word = program.peer(THE_CARD, 0, 4)
    program.atomic_add(word, 1, old=program.scratch(4))
    program.output(x)
    sends = yield from other.load(program.image())
    yield from other.run(sends, bytes(FLOAT), FLOAT)


def say_which_are_idle(card):
    """Say how many of the card's engines are idle, as it says itself."""
    identity = yield from card.identify()
    count, idle = identity.engines, identity.idle_engines
    print(f"   The card has {count} engines, and {idle} of them are idle.")


def a_float(number):
    """`number` as the card takes it."""
    return struct.pack("<f", number)


def value_of(output):
    """The number in a program's output."""
    return struct.unpack("<f", output)[0]


def show(scenario):
    """Play the scenario on two cards of its own."""
    done = []

    def host():
        """What the host does. Each step hands over with `yield from`."""
        card, other = yield from bring_up_the_cards()
        switch = yield from bring_up_the_switch()
        fabric = sp.FabricManager(switch, [card, other])
        yield from fabric.bring_up((THE_CARD, THE_OTHER))
        yield from scenario(card, other, lambda: board.platform.time)
        yield from card.close()
        done.append(scenario)

    board = accelerator(
        host=host,
        cards=2,
        channels=3,
        engines=2,
        scale_up=True,
        # The cards say what goes wrong in them.
        errors=True,
        firmware=[scripted_firmware().script for _ in range(2)],
    )
    board.platform.build()
    # A card never stops by itself, so run until the host has.
    board.platform.run_until(lambda: done, timeout=sp.s(1))
    if not done:
        sys.exit("❌ The host did not get to the end of its script.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--scenario", choices=SCENARIOS, default="an engine each"
    )
    show(SCENARIOS[parser.parse_args().scenario])
