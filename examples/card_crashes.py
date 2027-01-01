"""🧦 One workload on an accelerator card crashes, and its neighbour carries on.

🎓 An engine is the part of an accelerator card that does the arithmetic. It is
a processor of its own, and like any other it can crash, or go round in circles
for ever. The card here has two engines and two users, called spam and eggs,
with one each. spam's program has a step that hangs its engine.

What happens then, in the order it is printed:

1. spam's run hangs. eggs's runs go on beside it, each answered at once.
2. The card notices that spam's engine shows no sign of life. It resets that
   engine alone, and spam is told that its workload crashed, and at which step.
3. Whoever looks after the card has more: a record of the error, and a crash
   dump, which is what the card saved of the engine just before the reset.
4. spam restarts its workload, and has its answer. The card does not do that by
   itself, because only spam knows what the crash cost it.

🎭 Three things here are stand-ins, simplified models: the host is a Python
script, and so are the card's firmware and the arithmetic of its engines. That
is how an engine can be told to hang: the operation is a Python function.

docs/models/card-crashes.md has the whole story.

Run it:                    python examples/card_crashes.py
"""

import itertools
import struct
import sys
import textwrap

import socpuppet as sp
from socpuppet import tensor_operations as ops
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    scripted_firmware,
)

# Both programs take one 32-bit float and answer with one.
FLOAT = 4
# The number of an operation that only the engines here have.
CURSED = 0x100


def cursed_once():
    """An operation that hangs its engine the first time, and then copies."""
    times = itertools.count()

    def operation(operands, _parameters):
        if next(times) == 0:
            return sp.EngineFailure.HUNG
        return bytes(operands[0])

    return operation


def the_users(card, now):
    """What spam and eggs do. `now()` is the simulated time."""
    spam = yield from card.open_channel()
    eggs = yield from card.open_channel()
    spams = yield from spam.activate((yield from spam.load(doubling(CURSED))))
    eggss = yield from eggs.activate((yield from eggs.load(doubling(ops.COPY))))
    print(f"spam has engine {spams.engines[0]}, and eggs {eggss.engines[0]}.")

    print("1. spam's run hangs, and eggs's do not")
    began = now()
    spams_run = yield from spam.execute(spams, a_float(21), FLOAT)
    for number in (1, 2, 3):
        answer = yield from eggs.run(eggss, a_float(number), FLOAT)
        print(f"   eggs has 2 x {number} = {value_of(answer):g}.")

    print("2. The card notices")
    try:
        yield from spam.wait(spams_run)
    except sp.WorkloadCrashed as crash:
        waited = (now() - began) / sp.ms(1)
        print(
            f"   {waited:.0f} ms later spam is told that its workload crashed,"
        )
        print(f"   at step {crash.step}.")
    else:
        sys.exit("❌ spam has an answer, and its engine should have hung.")

    print("3. What the card says to whoever looks after it")
    for record in (yield from card.errors()).records:
        print(textwrap.indent(textwrap.fill(str(record), 70), "   "))
    for dump in card.crash_dumps:
        print(textwrap.indent(str(sp.CrashDump.from_bytes(dump)), "   "))

    print("4. spam restarts its workload")
    yield from spam.restart(spams)
    answer = yield from spam.run(spams, a_float(21), FLOAT)
    print(f"   spam has 2 x 21 = {value_of(answer):g}.")
    answer = yield from eggs.run(eggss, a_float(4), FLOAT)
    print(f"   eggs never noticed: 2 x 4 = {value_of(answer):g}.")


def doubling(operation):
    """A program that doubles the float it is given.

    Its second step, step 1, is `operation`, which ought to be a copy.
    """
    program = sp.Program()
    x = program.input(FLOAT)
    copied = program.scratch(FLOAT)
    doubled = program.scratch(FLOAT)
    program.step(ops.RELU, [x], x)
    program.step(operation, [x], copied)
    program.step(ops.ADD, [x, copied], doubled, parameters=(1, 1))
    program.output(doubled)
    return program.image()


def a_float(number):
    """`number` as the card takes it."""
    return struct.pack("<f", number)


def value_of(output):
    """The number in a program's output."""
    return struct.unpack("<f", output)[0]


def show():
    """Put the card on a board, and play."""
    done = []

    def host():
        """What the host does. Each step hands over with `yield from`."""
        card = yield from bring_up_the_card()
        yield from the_users(card, lambda: board.platform.time)
        yield from card.close()
        done.append(True)

    board = accelerator(
        host=host,
        channels=2,
        engines=2,
        # The card says what goes wrong in it, and saves what explains it.
        errors=True,
        firmware=scripted_firmware().script,
        operations={**ops.OPERATIONS, CURSED: cursed_once()},
    )
    board.platform.build()
    # A card never stops by itself, so run until the host has.
    board.platform.run_until(lambda: done, timeout=sp.s(1))
    if not done:
        sys.exit("❌ The host did not get to the end of its script.")


if __name__ == "__main__":
    show()
