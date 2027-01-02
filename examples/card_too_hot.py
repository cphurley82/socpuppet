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

🎭 Three things here are stand-ins, simplified models: the host is a Python
script, and so are the card's firmware and its sensors. Work does not warm this
card, and a rest does not cool it: it is as hot as it is told to be.

docs/models/card-telemetry.md has the whole story.

Run it:                    python examples/card_too_hot.py
"""

import struct
import sys

import socpuppet as sp
from socpuppet import tensor_operations as ops
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_card,
    scripted_firmware,
)

# The program takes one 32-bit float and answers with one.
FLOAT = 4
# How hot the card's engines are, one after the other.
DEGREES = (45.0, 82.0, 100.0, 96.0, 95.0)


def warm_up(card, sensors):
    """What the host does, as Python warms the card up and cools it."""
    limit = yield from card.set_warning("engines", 80.0)
    print(f"The host would like to hear of it at {limit} °C.")
    handle = yield from card.load(doubling())

    for degrees in DEGREES:
        sensors.engines.celsius = degrees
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


def after_a_look(card):
    """What the card says of itself, once it has looked at every sensor."""
    # A look may be under way, so it is the one after that which counts.
    looks = (yield from card.telemetry()).looks + 2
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
        yield from warm_up(card, board.card.sensors)
        yield from card.close()
        done.append(True)

    board = accelerator(
        host=host,
        # A card with sensors says what goes wrong with them as well.
        errors=True,
        telemetry=True,
        firmware=scripted_firmware().script,
    )
    board.platform.build()
    # A card never stops by itself, so run until the host has.
    board.platform.run_until(lambda: done, timeout=sp.s(5))
    if not done:
        sys.exit("❌ The host did not get to the end of its script.")


if __name__ == "__main__":
    show()
