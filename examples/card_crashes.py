"""🧦 One workload on an accelerator card crashes, and its neighbour carries on.

🎓 An engine is the part of an accelerator card that does the arithmetic. It is
a processor of its own, and like any other it can crash, or go round in circles
for ever. The card here has two engines and two users, called spam and eggs,
with one each. What goes wrong is spam's, and nothing of eggs's is touched.

Two things to turn:

- `--scenario`: how it goes wrong.
  - `hang`: a step of spam's program hangs its engine, once. The card notices
    that the engine shows no sign of life, resets it alone, and saves what
    explains it, a crash dump, which is printed whole.
  - `trap`: spam's program crashes at one unlucky number, thirteen. spam is
    told, is refused until it restarts its workload, and then has its answers.
  - `dump`: the same crash, from the side of whoever looks after the card:
    which number was it? The dump is taken apart to find out.
  - `past mending`: the engine itself is broken, and no reset brings it back.
    The card does without it.
- `--real`: the card has a RISC-V CPU, which runs the real ROM, loader and
  Zephyr firmware. 🎭 Without it a Python script stands in for all three.

Nothing restarts a workload by itself, because only its user knows what the
crash cost it.

🎭 The host is a Python script, and so is the arithmetic of the engines, both
simplified models. That is how an engine can be told to crash: the operation is
a Python function.

docs/labs/card-crashes.md walks through this file, and
docs/models/card-crashes.md has the whole story.

Run it:                    python examples/card_crashes.py

`--real` finds the programs as examples/card_errors.py does.
"""

import argparse
import itertools
import struct
import sys
import textwrap
from typing import NamedTuple

from card_boot import the_real_programs
from card_errors import fail

import socpuppet as sp
from socpuppet import tensor_operations as ops
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    scripted_firmware,
)
from socpuppet.boards.boot import from_host
from socpuppet.regs import accelerator_dump, tensor_engine

# Every program here takes one 32-bit float and answers with one.
FLOAT = 4
# The numbers of two operations that only the engines here have.
CURSED = 0x100
UNLUCKY = 0x101


class Rig(NamedTuple):
    """What a scenario has to work with."""

    #: The card as its host sees it: 🧵 the runtime's.
    card: sp.Card
    #: The card as whoever built it sees it, from inside.
    inside: object
    platform: sp.Platform


def cursed_once():
    """An operation that hangs its engine the first time, and then copies."""
    times = itertools.count()

    def operation(operands, _parameters):
        if next(times) == 0:
            return sp.EngineFailure.HUNG
        return bytes(operands[0])

    return operation


def unlucky(operands, _parameters):
    """An operation that copies any number but thirteen, at which it traps."""
    if bytes(operands[0]) == a_float(13):
        return sp.EngineFailure.TRAPPED
    return bytes(operands[0])


def hang(rig):
    """Spam's engine hangs, the card notices, and spam goes on."""
    spam, eggs, spams, eggss = yield from two_users(rig.card, CURSED)

    print("1. spam's run hangs, and eggs's do not")
    began = rig.platform.time
    spams_run = yield from spam.execute(spams, a_float(21), FLOAT)
    for number in (1, 2, 3):
        yield from say_it_doubles("   eggs", eggs, eggss, number)

    print("2. The card notices")
    try:
        yield from spam.wait(spams_run)
    except sp.WorkloadCrashed as crash:
        waited = (rig.platform.time - began) / sp.ms(1)
        print(
            f"   {waited:.0f} ms later spam is told that its workload crashed,"
        )
        print(f"   at step {crash.step}.")
    else:
        sys.exit("❌ spam has an answer, and its engine should have hung.")

    print("3. What the card says to whoever looks after it")
    yield from say_the_errors(rig.card, indent="   ")
    for dump in rig.card.crash_dumps:
        print(textwrap.indent(str(sp.CrashDump.from_bytes(dump)), "   "))

    print("4. spam restarts its workload")
    yield from spam.restart(spams)
    yield from say_it_doubles("   spam", spam, spams, 21)
    print("   eggs never noticed:")
    yield from say_it_doubles("   eggs", eggs, eggss, 4)


def trap(rig):
    """Spam's engine traps, and spam is refused until it restarts."""
    spam, eggs, spams, eggss = yield from two_users(rig.card, UNLUCKY)

    spams_run = yield from spam.execute(spams, a_float(13), FLOAT)
    for number in (1, 2, 3):
        yield from say_it_doubles("eggs", eggs, eggss, number)
    print("spam waits for its answer to 13:")
    yield from fail(spam.wait(spams_run), sp.WorkloadCrashed)
    print("spam goes on to 21, as if nothing had happened:")
    yield from fail(spam.run(spams, a_float(21), FLOAT), sp.WorkloadCrashed)

    yield from spam.restart(spams)
    print("spam restarts its workload.")
    yield from say_it_doubles("spam", spam, spams, 21)
    yield from say_it_doubles("eggs", eggs, eggss, 4)


def dump(rig):
    """Find out from a crash's dump which number it was that did it."""
    spam, _eggs, spams, _eggss = yield from two_users(rig.card, UNLUCKY)
    for number in range(10, 20):
        try:
            yield from spam.run(spams, a_float(number), FLOAT)
        except sp.WorkloadCrashed:
            break
    else:
        sys.exit("❌ None of the numbers crashed spam's engine.")
    print("spam's workload crashed, at one of the numbers from 10 to 19.")

    print("What the card says of it:")
    yield from say_the_errors(rig.card)
    (saved,) = rig.card.crash_dumps
    print(f"It saved {len(saved)} bytes:")
    crash = sp.CrashDump.from_bytes(saved)
    fault = register(crash, tensor_engine.FAULT)
    assert crash.reason == accelerator_dump.REASON_TRAPPED
    assert fault == tensor_engine.FAULT_TRAPPED
    print(f"  whose     request {crash.request} of channel {crash.channel}")
    print(f"  where     engine {crash.engine}, step {crash.step}")
    print(f"  FAULT     {fault}, which is TRAPPED")
    print("  the steps")
    for step in crash.descriptors:
        mark = ">" if step.number == crash.step else " "
        print(f"  {mark} {step.number}  {step}")
    operand = crash.operands[0]
    print(f"  operand 0: {operand.data.hex(' ')}, at {operand.address:#x}")
    print(f"So the number was {value_of(operand.data):g}.")
    assert value_of(operand.data) == number


def past_mending(rig):
    """An engine breaks for good, and its card does without it."""
    spam, eggs, spams, eggss = yield from two_users(rig.card, ops.COPY)
    yield from say_the_engines(rig.card)

    number = spams.engines[0]
    rig.inside.engines[number].broken = True
    print(f"Engine {number} breaks for good. spam runs its program:")
    yield from fail(spam.run(spams, a_float(21), FLOAT), sp.WorkloadCrashed)
    print("spam restarts its workload:")
    yield from fail(spam.restart(spams), sp.NoEngine)
    yield from say_the_engines(rig.card)
    print("What the card says of it:")
    yield from say_the_errors(rig.card)

    yield from say_it_doubles("eggs", eggs, eggss, 4)
    yield from eggs.deactivate(eggss)
    print("eggs has done its work, and gives its engine back.")
    spams = yield from spam.restart(spams)
    print(f"spam restarts its workload, and has engine {spams.engines[0]}.")
    yield from say_it_doubles("spam", spam, spams, 21)


SCENARIOS = {
    "hang": hang,
    "trap": trap,
    "dump": dump,
    "past mending": past_mending,
}


def two_users(card, operation):
    """Spam and eggs, each with a program activated that doubles a number.

    Spam's second step is `operation`, and eggs's is the copy it should be.
    """
    spam = yield from card.open_channel()
    eggs = yield from card.open_channel()
    handle = yield from spam.load(doubling(operation))
    spams = yield from spam.activate(handle)
    handle = yield from eggs.load(doubling(ops.COPY))
    eggss = yield from eggs.activate(handle)
    print(f"spam has engine {spams.engines[0]}, and eggs {eggss.engines[0]}.")
    return spam, eggs, spams, eggss


def say_it_doubles(name, user, workload, number):
    """Have `user` run its `workload` on `number`, and say what it has."""
    answer = yield from user.run(workload, a_float(number), FLOAT)
    print(f"{name} has 2 x {number} = {value_of(answer):g}.")
    assert value_of(answer) == 2 * number, f"{name} has a wrong answer."


def say_the_engines(card):
    """Say how many engines the card has, and what has become of them."""
    identity = yield from card.identify()
    print(
        f"The card has {identity.engines} engines: {identity.idle_engines} "
        f"idle, {identity.retired_engines} retired."
    )


def say_the_errors(card, *, indent="  "):
    """Say what the card has written down of its errors, a record for each."""
    for record in (yield from card.errors()).records:
        print(textwrap.indent(textwrap.fill(str(record), 70), indent))


def register(crash, offset):
    """What a register of the engine's had in it, `offset` being which."""
    return int.from_bytes(crash.registers.data[offset:][:4], "little")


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


def show(scenario, *, good=None, rom=None):
    """Put the card on a board, and play the scenario.

    With `rom`, the real ROM's program, its CPU runs that, and then the `good`
    images that the host hands it. 🎭 Without, a script stands in for it all.
    """
    done = []

    def host():
        """What the host does. Each step hands over with `yield from`."""
        card = yield from bring_up_the_card(images=good)
        yield from scenario(Rig(card, board.card, board.platform))
        yield from card.close()
        done.append(True)

    board = accelerator(
        host=host,
        channels=2,
        engines=2,
        # The card says what goes wrong in it, and saves what explains it.
        errors=True,
        firmware=scripted_firmware().script if rom is None else None,
        boot=None if rom is None else from_host,
        operations={
            **ops.OPERATIONS,
            CURSED: cursed_once(),
            UNLUCKY: unlucky,
        },
    )
    board.platform.build()
    if rom is not None:
        board.platform.load_elf(rom, via=board.card.cpu.socket)
    # A card never stops by itself, so run until the host has.
    board.platform.run_until(lambda: done, timeout=sp.s(5))
    if not done:
        sys.exit("❌ The host did not get to the end of its script.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scenario", choices=SCENARIOS, default="hang")
    parser.add_argument("--real", action="store_true")
    arguments = parser.parse_args()
    show(
        SCENARIOS[arguments.scenario],
        **(the_real_programs() if arguments.real else {}),
    )
