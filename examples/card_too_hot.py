"""🧦 An accelerator card overheats, and there is no smell of burning.

🎓 An accelerator card does arithmetic for a host, the computer it is plugged
into, and all of that becomes heat. So it has sensors, small chips that measure
how hot it is, and its firmware, the program that runs on the card itself, looks
at them ten times a second. Here Python says how hot the card is, a few degrees
more each time, and the host gives it a small job each time and sees what
becomes of it.

There are two limits:

* The warning limit is the host's to set. Past it the card works as ever, and
  says so once.
* The critical limit is the card's own. Past it the card does no work, until it
  is 5 degrees cooler than that. Nothing it holds is lost meanwhile.

Two things to turn:

- `--scenario`: what becomes of the card.
  - `overheats`: it warms up, is too hot to work, and cools again.
  - `warning`: it passes a warning limit, a degree at a time, while spam, a
    user of the card, goes on with its runs.
  - `too hot`: it passes its critical limit with a run under way.
  - `silent`: one of its sensors answers no more, and later does again.
  - `limits`: its host asks for warning limits that make no sense.
  - `stuck bus`: one broken sensor keeps all the others from being heard.
- `--real`: the card has a RISC-V CPU, which runs the real ROM, loader and
  Zephyr firmware. 🎭 Without it a Python script stands in for all three.

🎭 Some things here are stand-ins, simplified models: the host is a Python
script, and so are the card's sensors and, without `--real`, its firmware. Work
does not warm this card, and a rest does not cool it: it is as hot as it is told
to be.

docs/labs/card-telemetry.md walks through this file, and
docs/models/card-telemetry.md has the whole story.

Run it:                    python examples/card_too_hot.py

`--real` finds the programs as examples/card_errors.py does.
"""

import argparse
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

# The program takes one 32-bit float and answers with one.
FLOAT = 4
# How hot the card's engines are, one after the other.
DEGREES = (45.0, 82.0, 100.0, 96.0, 95.0)


class Rig(NamedTuple):
    """What a scenario has to work with."""

    #: The card as its host sees it: 🧵 the runtime's.
    card: sp.Card
    #: 🎭 What the card measures itself with.
    sensors: object
    platform: sp.Platform


def overheats(rig):
    """The card warms up, a good many degrees at a time, and cools."""
    card = rig.card
    limit = yield from card.set_warning("engines", 80.0)
    print(f"The host would like to hear of it at {limit} °C.")
    handle = yield from card.load(doubling())

    for degrees in DEGREES:
        rig.sensors.engines.celsius = degrees
        now = yield from after_a_look(card)
        print(f"{now.engines.celsius:5} °C: {how_it_is(now.engines)}.")
        try:
            answer = yield from card.run(handle, a_float(21), FLOAT)
        except sp.CardTooHot:
            print("          2 x 21 is refused.")
        else:
            print(f"          2 x 21 = {value_of(answer):g}.")

    print("What the card said of it meanwhile:")
    for record in (yield from card.errors()).records:
        print(f"  {record}")


def warning(rig):
    """The card passes its warning limit twice, and spam never notices."""
    limit = yield from rig.card.set_warning("engines", 80.0)
    print(f"The card is to warn at {limit} °C.")
    spam = yield from spam_on(rig.card)
    said = CardsErrors(rig.card)

    up, down = (78, 79, 80, 81), (80, 79, 78, 77, 76, 75)
    for number, degrees in enumerate([*up, *down, 79, 80], start=1):
        rig.sensors.engines.celsius = degrees
        now = yield from after_a_look(rig.card)
        answer = yield from spam.says_it_doubles(number)
        print(f"{degrees} °C: {how_it_is(now.engines)}. {answer}")
        yield from said.say_what_is_new()


def too_hot(rig):
    """A run is under way as the card gets too hot, and others come after."""
    spam = yield from spam_on(rig.card)
    eggs = yield from rig.card.open_channel()
    waits = yield from eggs.load(waiting_for_nobody())
    said = CardsErrors(rig.card)
    eggss_run = yield from eggs.execute(waits, a_float(0), FLOAT)
    print("eggs has a run under way, which waits for another card.")

    for number, degrees in enumerate((98, 99, 100), start=1):
        rig.sensors.engines.celsius = degrees
        now = yield from after_a_look(rig.card)
        print(f"{degrees} °C: {how_it_is(now.engines)}.")
        yield from said.say_what_is_new()
        if not now.engines.past_critical:
            print(f"  {(yield from spam.says_it_doubles(number))}")
    print("eggs waits for its answer:")
    yield from fail(eggs.wait(eggss_run), sp.CardTooHot)
    print("spam asks for 2 x 3:")
    yield from fail(spam.doubles(3), sp.CardTooHot)

    for degrees in (99, 98, 97, 96, 95):
        rig.sensors.engines.celsius = degrees
        now = yield from after_a_look(rig.card)
        try:
            said_by_spam = yield from spam.says_it_doubles(3)
        except sp.CardTooHot:
            said_by_spam = "spam is refused."
        print(f"{degrees} °C: {how_it_is(now.engines)}. {said_by_spam}")
    yield from said.say_what_is_new()


def silent(rig):
    """The memory's sensor answers no more, and then it does."""
    spam = yield from spam_on(rig.card)
    said = CardsErrors(rig.card)
    rig.sensors.memory.celsius = 50
    looks = (yield from after_a_look(rig.card)).looks

    print("The memory is at 50 °C, and its sensor answers no more.")
    # A look has only just ended, so the next is the first to hear nothing.
    rig.sensors.memory.answers = False
    for look in (1, 2, 3, 4):
        now = yield from once_it_has_looked(rig.card, looks + look)
        answer = yield from spam.says_it_doubles(look)
        print(f"Look {look}: {reading_of(now.memory)}. {answer}")
        yield from said.say_what_is_new()

    print("It answers again, and the memory is at 55 °C.")
    rig.sensors.memory.celsius = 55
    rig.sensors.memory.answers = True
    now = yield from after_a_look(rig.card)
    print(f"The next look: {reading_of(now.memory)}.")
    yield from said.say_what_is_new()


def limits(rig):
    """The host asks for limits that make no sense, and then a good one."""
    said = CardsErrors(rig.card)
    now = yield from after_a_look(rig.card)
    print(
        f"The engines are at {now.engines.celsius} °C. They warn at "
        f"{now.engines.warning} °C, and stop at {now.engines.critical} °C."
    )
    for sensor, asked, unit in (
        ("engines", 200, "°C"),
        ("power", 250, "W"),
        ("engines", 0, "°C"),
        ("engines", 80, "°C"),
    ):
        limit = yield from rig.card.set_warning(sensor, asked)
        print(f"{sensor}: {asked} {unit} asked for, {limit} {unit} in force.")
        yield from after_a_look(rig.card)
        yield from said.say_what_is_new()


def stuck_bus(rig):
    """One sensor keeps the bus to itself, so that no other can be heard."""
    spam = yield from spam_on(rig.card)
    said = CardsErrors(rig.card)
    looks = (yield from after_a_look(rig.card)).looks

    print("The bus is well, for three looks.")
    yield from spam.keeps_running(rig, until=lambda now: now.looks >= looks + 3)
    print("The board's sensor holds on to the bus.")
    rig.sensors.board.holds_the_clock = True
    yield from spam.keeps_running(rig, until=lambda now: now.engines.silent)
    yield from said.say_what_is_new()

    print("It lets go.")
    rig.sensors.board.holds_the_clock = False
    now = yield from after_a_look(rig.card)
    print(f"The engines' sensor: {reading_of(now.engines)}.")
    yield from said.say_what_is_new()


SCENARIOS = {
    "overheats": overheats,
    "warning": warning,
    "too hot": too_hot,
    "silent": silent,
    "limits": limits,
    "stuck bus": stuck_bus,
}


class Spam:
    """A user of the card, a program that has it double numbers."""

    def __init__(self, channel, handle):
        """Spam's own way to the card, and what it has loaded there."""
        self._channel = channel
        self._handle = handle

    def doubles(self, number):
        """Have the card double `number`, and return what it makes of it."""
        answer = yield from self._channel.run(
            self._handle, a_float(number), FLOAT
        )
        assert value_of(answer) == 2 * number, "spam has a wrong answer."
        return value_of(answer)

    def says_it_doubles(self, number):
        """What spam says of its answer, once it has one."""
        return f"spam has 2 x {number} = {(yield from self.doubles(number)):g}."

    def keeps_running(self, rig, *, until):
        """Have a run every 10 ms until the card's telemetry is as asked.

        Say how long that was, and how long the slowest run took.
        """
        began = rig.platform.time
        took = []
        while not until((yield from rig.card.telemetry())):
            sent = rig.platform.time
            yield from self.doubles(len(took))
            took.append(rig.platform.time - sent)
            yield sp.wait(sp.ms(10))
        print(
            f"  In {(rig.platform.time - began) / sp.ms(1):.0f} ms spam had "
            f"{len(took)} runs, the slowest in {max(took) / sp.us(1):.0f} us."
        )


def spam_on(card):
    """Spam, with a channel of the card's, and its program loaded."""
    channel = yield from card.open_channel()
    handle = yield from channel.load(doubling())
    return Spam(channel, handle)


class CardsErrors:
    """What the card says of its errors, each once."""

    def __init__(self, card):
        """Nothing of `card`'s has been said yet."""
        self._card = card
        self._said = 0

    def say_what_is_new(self):
        """Print the record of each error since the last time."""
        records = (yield from self._card.errors()).records
        for record in records[self._said :]:
            print(textwrap.indent(textwrap.fill(str(record), 78), "  "))
        self._said = len(records)


def reading_of(sensor):
    """What a sensor of temperature says, in words."""
    return "no reading" if sensor.silent else f"{sensor.celsius} °C"


def after_a_look(card):
    """What the card says of itself, once it has looked at every sensor."""
    # A look may be under way, so it is the one after that which counts.
    looks = (yield from card.telemetry()).looks + 2
    return (yield from once_it_has_looked(card, looks))


def once_it_has_looked(card, looks):
    """What the card says of itself, once it has had so many `looks`."""
    while (now := (yield from card.telemetry())).looks < looks:
        yield sp.wait(sp.ms(10))
    return now


def how_it_is(engines):
    """What the card makes of its engines' temperature, in words."""
    if engines.past_critical:
        return "too hot"
    return "warm" if engines.past_warning else "well"


def doubling():
    """A program that doubles the float it is given."""
    program = sp.Program()
    x = program.input(FLOAT)
    doubled = program.scratch(FLOAT)
    program.step(ops.ADD, [x, x], doubled, parameters=(1, 1))
    program.output(doubled)
    return program.image()


def waiting_for_nobody():
    """A program that waits for a word from another card, which never comes."""
    program = sp.Program()
    x = program.input(FLOAT)
    mailbox = program.export(FLOAT)
    program.wait_for(mailbox, at_least=1, seen=program.scratch(FLOAT))
    program.output(x)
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
        yield from scenario(Rig(card, board.card.sensors, board.platform))
        yield from card.close()
        done.append(True)

    board = accelerator(
        host=host,
        channels=2,
        # One for eggs's run that waits, and one for spam's.
        engines=2,
        # A card with sensors says what goes wrong with them as well.
        errors=True,
        telemetry=True,
        firmware=scripted_firmware().script if rom is None else None,
        boot=None if rom is None else from_host,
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
    parser.add_argument("--scenario", choices=SCENARIOS, default="overheats")
    parser.add_argument("--real", action="store_true")
    arguments = parser.parse_args()
    show(
        SCENARIOS[arguments.scenario],
        **(the_real_programs() if arguments.real else {}),
    )
